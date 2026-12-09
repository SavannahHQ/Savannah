"""Find companies in a community that are probably the same organisation.

The make_suggestions command uses this to suggest company merges. Every rule is
deliberately conservative: a missed duplicate costs a manager one merge by hand,
while a wrong suggestion that gets accepted mixes two organisations' members
together and cannot be undone.

Two companies are suggested for a merge when any of these holds, checked in
this order (the first rule that pairs them gives the reason):

1. They share an email domain (CompanyDomains, compared case-insensitively,
   ignoring a leading "www."). Public email domains such as gmail.com
   (settings.PUBLIC_EMAIL_DOMAINS) never count.
2. Their websites are on the same host, ignoring "www.", with the same path,
   ignoring a trailing slash, the query and the fragment. So
   linkedin.com/company/acme and linkedin.com/company/initech are not the same
   website. Public email domains never count. On a platform that many
   organisations share (SHARED_PLATFORM_HOSTS, also under "www.", "m." or a
   country code), only a path naming an organisation counts: not the bare
   host, and not a fixed prefix such as linkedin.com/company on its own.
3. Their names normalise to the same key (see name_keys).
4. One company's name normalises to the stem of another company's domain or
   website host: "Acquia" and a company with the domain acquia.com. Stems are
   taken only from hosts of the form name.tld or name.co.tld, so a host such
   as acme.github.io gives no stem, and never from a shared platform's host.

Containment is never enough: "Acme" and "Acme Labs" are not suggested.
"""

import functools
import re
import unicodedata
from urllib.parse import urlsplit

from django.conf import settings

# Dropped from the end of names when they appear as whole words.
LEGAL_SUFFIXES = frozenset(
    (
        "inc",
        "ltd",
        "llc",
        "gmbh",
        "ag",
        "sa",
        "srl",
        "bv",
        "limited",
        "corp",
        "corporation",
        "plc",
        "sas",
        "sarl",
        "oy",
        "ab",
    )
)

# Words that say what a company does rather than who it is. They are only
# trimmed from the end of a name, and only while at least two words remain, so
# "Aivie Marketing Automation" also matches "aiviemarketing" but "Acme
# Marketing" never matches plain "Acme".
GENERIC_WORDS = frozenset(
    (
        "automation",
        "marketing",
        "software",
        "solutions",
        "technologies",
        "technology",
        "consulting",
        "services",
        "systems",
        "digital",
        "group",
        "agency",
        "international",
        "company",
    )
)

# Second-level labels that come before a country code, as in example.co.uk.
SECOND_LEVEL_LABELS = frozenset(("co", "com", "org", "net", "ac", "gov", "edu"))

# Hosts where many organisations have a page. Only a path on one of these says
# which organisation a website belongs to: the bare host is never a website
# match, and it gives no domain stem.
SHARED_PLATFORM_HOSTS = frozenset(
    (
        "angel.co",
        "bitbucket.org",
        "bsky.app",
        "crunchbase.com",
        "discord.com",
        "discord.gg",
        "facebook.com",
        "fb.com",
        "github.com",
        "gitlab.com",
        "google.com",
        "instagram.com",
        "linkedin.com",
        "linktr.ee",
        "medium.com",
        "meetup.com",
        "sites.google.com",
        "slack.com",
        "substack.com",
        "twitter.com",
        "wellfound.com",
        "wordpress.com",
        "x.com",
        "xing.com",
        "youtu.be",
        "youtube.com",
    )
)

# Path segments on a shared platform that come before the part naming an
# organisation, as "company" does in linkedin.com/company/acme.
SHARED_PLATFORM_PREFIXES = frozenset(
    ("company", "companies", "in", "school", "pages", "groups", "showcase", "orgs")
)

# A dotted name is read as a domain only when it starts with "www." or ends in
# one of these, or in one of these and a country code, as example.co.uk does.
# Otherwise its dots are dropped, so "Node.js" is "nodejs" and not "node", and
# "Socket.io" is "socketio".
NAME_TLDS = frozenset(("com", "org", "net", "co"))

# Keys shorter than this are never compared: short names collide too easily.
MIN_KEY_LENGTH = 4

_DOMAIN_LIKE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}$")
_WORD = re.compile(r"[^\W_]+")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")


def _fold(text):
    """Casefold and strip accents, so "Société" becomes "societe"."""
    decomposed = unicodedata.normalize("NFKD", text)
    return (
        "".join(c for c in decomposed if not unicodedata.combining(c))
        .casefold()
        .strip()
    )


@functools.lru_cache(maxsize=None)
def _public_domains():
    """settings.PUBLIC_EMAIL_DOMAINS, casefolded, read once."""
    return frozenset(domain.casefold() for domain in settings.PUBLIC_EMAIL_DOMAINS)


def _strip_www(host):
    return host[4:] if host.startswith("www.") else host


def _shared_platform(host):
    """The shared platform a host belongs to, or None.

    A platform's own host counts, and so does the platform under "www.", "m."
    or a two-letter country code (uk.linkedin.com), but not under any other
    subdomain: acme.medium.com is Acme's own website.
    """
    if host in SHARED_PLATFORM_HOSTS:
        return host
    first, _, rest = host.partition(".")
    if rest in SHARED_PLATFORM_HOSTS and (
        first in ("www", "m") or (len(first) == 2 and first.isalpha())
    ):
        return rest
    return None


def _is_domain_name(folded):
    if not _DOMAIN_LIKE.match(folded):
        return False
    if folded.startswith("www."):
        return True
    labels = folded.split(".")
    if labels[-1] in NAME_TLDS:
        return True
    return len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in NAME_TLDS


def _registered_labels(host):
    """The labels of a host before its top-level domain.

    www.example.co.uk gives ["example"].
    """
    labels = _strip_www(host).split(".")[:-1]
    if len(labels) > 1 and labels[-1] in SECOND_LEVEL_LABELS:
        labels = labels[:-1]
    return labels


def _key(words):
    key = "".join(words)
    return key if len(key) >= MIN_KEY_LENGTH else None


def name_words(name):
    """A company name's words, folded, without punctuation or trailing legal suffixes.

    A name that is a domain ("www.acquia.com", see _is_domain_name) loses its
    "www." and its top-level domain first.
    """
    folded = _fold(name or "")
    if _is_domain_name(folded):
        words = [
            word
            for label in _registered_labels(folded)
            for word in _WORD.findall(label)
        ]
    else:
        # Dots and apostrophes join letters ("S.A.", "O'Neil") rather than split words.
        words = _WORD.findall(re.sub(r"[.'’]", "", folded))
    # Only from the end, so "Limited Brands" keeps its first word.
    while words and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return words


def normalise_name(name):
    """The key two companies' names must share to count as the same name, or None."""
    return _key(name_words(name))


def name_keys(name):
    """Every key a name matches on: the normalised name, plus the name with
    generic words trimmed from its end while at least two words remain."""
    words = name_words(name)
    keys = {_key(words)}
    while len(words) > 2 and words[-1] in GENERIC_WORDS:
        words = words[:-1]
        keys.add(_key(words))
    keys.discard(None)
    return keys


def normalise_domain(domain):
    """An email domain as it is compared, or None for a blank or public one."""
    domain = _fold(domain or "").lstrip("@").strip(".")
    domain = _strip_www(domain)
    if not domain or domain in _public_domains():
        return None
    return domain


def website_key(website):
    """(key, host) for a website, or None. The key is the host without "www.",
    plus the path without a trailing slash; the query and fragment are ignored.
    A website without a scheme is read as https, and anything that isn't an
    http or https address with a domain name, such as "N/A", gives None."""
    website = _fold(website or "")
    if website and not _SCHEME.match(website):
        # "acme.com" or "www.acme.com/about", typed without a scheme.
        website = "https://" + website.lstrip("/")
    try:
        parts = urlsplit(website)
        host = parts.hostname
        has_user = parts.username is not None
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or has_user or not host:
        return None
    host = _strip_www(host.strip("."))
    if not _DOMAIN_LIKE.match(host) or host in _public_domains():
        return None
    path = parts.path.rstrip("/")
    platform = _shared_platform(host)
    if platform is not None:
        # Only a path beyond the platform's fixed prefixes names an organisation.
        segments = [segment for segment in path.split("/") if segment]
        while segments and segments[0] in SHARED_PLATFORM_PREFIXES:
            segments = segments[1:]
        if not segments:
            return None
        return platform + path, platform
    if not path:
        return host, host
    return host + path, host


def domain_stem(host):
    """The name part of a host, such as "acquia" for acquia.com, or None."""
    if _shared_platform(_strip_www(host)) is not None:
        return None
    labels = _registered_labels(host)
    if len(labels) != 1:
        return None
    return _key(_WORD.findall(labels[0]))


def _better(company, other):
    """The company that should survive a merge: a staff company, then a tagged
    one, then the one with more members, then more domains, then the older one."""

    def rank(c):
        return (c.is_staff, c.tag_id is not None, c.member_count, c.domain_count, -c.id)

    return company if rank(company) >= rank(other) else other


def find_company_merges(companies, existing_pairs=()):
    """Yield (source, destination, reason) for companies that look like duplicates.

    `companies` must carry `member_count` and `domain_count` annotations and
    have their domains prefetched. A pair in `existing_pairs` (two company ids,
    in either order) is never yielded, and neither is any pair twice.
    """
    companies = list(companies)
    seen = {frozenset(pair) for pair in existing_pairs}

    def pairs_in(groups, reason):
        for key, group in groups.items():
            unique = list({c.id: c for c in group}.values())
            if len(unique) < 2:
                continue
            destination = unique[0]
            for company in unique[1:]:
                destination = _better(destination, company)
            for source in unique:
                if source is destination:
                    continue
                pair = frozenset((source.id, destination.id))
                if pair in seen:
                    continue
                seen.add(pair)
                yield source, destination, reason.format(key=key, source=source)[:256]

    by_domain, by_website, by_name, by_stem = {}, {}, {}, {}
    for company in companies:
        hosts = set()
        for record in company.domains.all():
            domain = normalise_domain(record.domain)
            if domain:
                by_domain.setdefault(domain, []).append(company)
                hosts.add(domain)
        website = website_key(company.website)
        if website:
            key, host = website
            by_website.setdefault(key, []).append(company)
            # Whatever the path; a shared platform's host gives no stem anyway.
            hosts.add(host)
        for key in name_keys(company.name):
            by_name.setdefault(key, []).append(company)
        for host in hosts:
            stem = domain_stem(host)
            if stem:
                by_stem.setdefault(stem, []).append((company, host))

    yield from pairs_in(by_domain, "Domain match: {key}")
    yield from pairs_in(by_website, "Website match: {key}")
    yield from pairs_in(by_name, "Name match: {source.name}")

    # A company named after another company's domain.
    for name_key, named in by_name.items():
        for company in named:
            for owner, host in by_stem.get(name_key, ()):
                if owner.id == company.id:
                    continue
                pair = frozenset((company.id, owner.id))
                if pair in seen:
                    continue
                seen.add(pair)
                destination = _better(company, owner)
                source = owner if destination is company else company
                yield source, destination, f"Name match: {company.name} ({host})"[:256]
