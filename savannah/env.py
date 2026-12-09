"""Read settings from environment variables, for savannah/settings.py.

A variable that is not set, or is set to nothing, gives the default. That way a
deployment can list every variable in its environment file and leave the ones it
does not need empty. A value that cannot be understood stops Savannah from starting
instead of being guessed at.
"""

import os
from email.utils import getaddresses
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def env_str(name, default=None):
    """The variable's value with surrounding spaces removed, or default."""
    value = os.environ.get(name, "").strip()
    return value if value else default


def env_bool(name, default):
    """True for 1, true, yes or on and False for 0, false, no or off, in any case."""
    value = env_str(name)
    if value is None:
        return default
    if value.lower() in TRUE_VALUES:
        return True
    if value.lower() in FALSE_VALUES:
        return False
    raise ImproperlyConfigured(
        "The environment variable %s is %r. Set it to true or false."
        % (name, os.environ[name])
    )


def is_local_host(host):
    """Whether an ALLOWED_HOSTS entry names only this computer (or the test client)."""
    host = host.lower()
    return host in ("localhost", "127.0.0.1", "[::1]", "testserver") or host.endswith(
        ".localhost"
    )


def env_int(name, default):
    """The variable as a whole number."""
    value = env_str(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise ImproperlyConfigured(
            "The environment variable %s is %r. Set it to a whole number."
            % (name, os.environ[name])
        ) from None


def env_list(name):
    """The variable split at commas, each item stripped, empty items left out."""
    value = env_str(name)
    if value is None:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def env_origin_hosts(name):
    """The host names of the variable's comma separated origins.

    Each item may be a host name (savannah.example.org, .example.org) or an origin
    (https://savannah.example.org/). The scheme and a trailing slash are removed; a
    path is refused, since an origin has none.
    """
    hosts = []
    for item in env_list(name):
        if "://" in item:
            origin = urlsplit(item)
            host, rest = origin.netloc, origin.path + origin.query + origin.fragment
        else:
            host, _, rest = item.partition("/")
        if not host or rest.strip("/") or "?" in item or "#" in item:
            raise ImproperlyConfigured(
                "The environment variable %s contains %r. Give origins such as "
                "https://savannah.example.org, without a path." % (name, item)
            )
        hosts.append(host)
    return hosts


def env_addresses(name):
    """The variable as (name, address) pairs, from "Name <address>, Name <address>"."""
    value = env_str(name)
    if value is None:
        return []
    # Empty items are left out, as env_list does. Joining the others again keeps the
    # commas inside quoted names.
    items = [item for item in value.split(",") if item.strip()]
    addresses = getaddresses([",".join(items)])
    if not all("@" in address for _, address in addresses):
        raise ImproperlyConfigured(
            "The environment variable %s is %r. Set it to email addresses separated "
            "by commas, each written as name@example.org or Name <name@example.org>."
            % (name, os.environ[name])
        )
    return addresses
