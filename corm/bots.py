"""Recognising the members of a community that are bots.

A member is marked as a bot from definite signals only: a flag the platform sets
on the account, a name format that only bot accounts can have, or a name the
community has listed as a known bot. A name merely ending in "bot" is never
enough, because people are called Talbot and Abbot.

Detection only ever turns a Community member into a Bot. It never changes Staff,
never turns a bot back into anything else, and leaves alone any member whose role
a manager has set by hand (`Member.auto_update_role` is then off).
"""

import re

from django.db.models import Q

# The names listed for a new community, and for each community that existed
# before the list did. Each one is a bot's account name on the service it posts
# from, matched in full, so none of them can match a person's name.
DEFAULT_KNOWN_BOTS = "\n".join(
    [
        "codecov-commenter",
        "dependabot",
        "github-actions",
        "renovate",
        "slackbot",
    ]
)

# Slack's own Slackbot. Its profile does not have is_bot set.
SLACKBOT_ID = "USLACKBOT"

# GitHub App accounts, such as dependabot[bot]. GitHub and GitLab do not allow
# brackets in the name of an account a person signs up for.
_APP_SUFFIX = "[bot]"

# The users GitLab creates for project and group access tokens, such as
# project_42_bot, project_42_bot2 or project_42_bot_0123456789abcdef. GitHub does
# not allow underscores in account names, so no GitHub user matches either.
# Bandit reads "token" in the name as a password; this is a pattern for account names.
GITLAB_TOKEN_BOT_PATTERN = r"^(project|group)_\d+_bot\d*(_[0-9a-f]+)?$"  # nosec B105
_GITLAB_TOKEN_BOT = re.compile(GITLAB_TOKEN_BOT_PATTERN)

# The services whose account names are checked with is_bot_login. Elsewhere a name
# such as "Kim [bot]" is only a display name that anyone can choose.
BOT_LOGIN_CONNECTORS = ("corm.plugins.github", "corm.plugins.gitlab")


def is_bot_login(login):
    """True if a GitHub or GitLab account name can only belong to a bot."""
    if not login:
        return False
    login = login.strip().lower()
    return login.endswith(_APP_SUFFIX) or bool(_GITLAB_TOKEN_BOT.match(login))


def looks_like_bot(user):
    """True if a user object from the GitHub or GitLab API is a bot account.

    GitHub sets "type" to "Bot" on an app's account and GitLab sets "bot" on the
    users it makes for access tokens and integrations.
    """
    if not user:
        return False
    if user.get("type") == "Bot" or user.get("bot") is True:
        return True
    return is_bot_login(user.get("login") or user.get("username"))


def is_slackbot(user_id):
    return user_id == SLACKBOT_ID


def parse_known_bots(text):
    """The names in a community's known bots list, one per line, in lower case."""
    if not text:
        return frozenset()
    return frozenset(line.strip().lower() for line in text.splitlines() if line.strip())


def is_known_bot(known_bots, *names):
    """True if any of the names is in a parsed known bots list, ignoring case."""
    return any(name and name.strip().lower() in known_bots for name in names)


def bot_contact_filter():
    """A filter for the Contacts already stored that show their member is a bot.

    It applies the same signals as is_bot_login and is_slackbot, in the database.
    """
    bot_login = Q(source__connector__in=BOT_LOGIN_CONNECTORS) & (
        Q(detail__iendswith=_APP_SUFFIX) | Q(detail__iregex=GITLAB_TOKEN_BOT_PATTERN)
    )
    slackbot = Q(
        source__connector="corm.plugins.slack", origin_id__endswith="/" + SLACKBOT_ID
    )
    return bot_login | slackbot


def can_mark_as_bot(member):
    """True if detection may turn this member into a bot."""
    return member.role == member.COMMUNITY and member.auto_update_role


def apply_bot_role(member):
    """Mark a member as a bot if detection may change their role.

    Returns True if the role changed.
    """
    if not can_mark_as_bot(member):
        return False
    member.role = member.BOT
    member.save(update_fields=["role"])
    return True
