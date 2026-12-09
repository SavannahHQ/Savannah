"""Members that are bots are marked as Bots, from definite signals only.

The signals are a flag the service sets on the account, an account name only a bot
can have, and the community's own list of known bots. Detection turns Community
members into Bots and nothing else, and leaves alone a role a manager set by hand.
"""

import datetime
import io
import json
from urllib.parse import quote

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError

from conftest import PASSWORD
from corm.bots import DEFAULT_KNOWN_BOTS, is_bot_login, looks_like_bot
from corm.models import Channel, Community, Contact, Member, Source
from corm.plugins import PluginImporter
from corm.plugins.discord import DiscordImporter
from corm.plugins.github import GithubImporter
from corm.plugins.gitlab import GITLAB_ISSUE_COMMENTS, GitlabImporter
from corm.plugins.slack import SlackImporter

pytestmark = pytest.mark.django_db

NOW = datetime.datetime.utcnow().replace(microsecond=0)
STAMP = "%Y-%m-%dT%H:%M:%SZ"
GITHUB_API = "https://api.github.com"


def as_json(data):
    return ("application/json; charset=utf-8", json.dumps(data).encode())


def add_source(community, connector, name="source"):
    source = Source.objects.create(
        community=community,
        connector=connector,
        name=name,
        server="https://example.com",
        auth_id=name,
        auth_secret="test-token",  # nosec B106
    )
    channel = Channel.objects.create(source=source, name="general", origin_id="general")
    return source, channel


def add_member(community, source, detail, *, name=None, role=Member.COMMUNITY, origin_id=None, by_hand=False):
    member = Member.objects.create(
        community=community,
        name=name or detail,
        role=role,
        first_seen=NOW,
        last_seen=NOW,
        auto_update_role=not by_hand,
    )
    Contact.objects.create(
        member=member,
        source=source,
        detail=detail,
        origin_id=origin_id or f"{source.connector}/{detail}",
    )
    return member


def role_of(member):
    member.refresh_from_db()
    return member.role


# The signals themselves


@pytest.mark.parametrize(
    "login",
    ["dependabot[bot]", "GitHub-Actions[Bot]", "project_42_bot", "group_7_bot_0123456789abcdef"],
)
def test_account_names_only_a_bot_can_have_are_recognised(login):
    assert is_bot_login(login)


@pytest.mark.parametrize(
    "login",
    ["talbot", "Talbot", "abbot", "Abbot", "mautibot", "robot", "bot", "project_bot", None, ""],
)
def test_names_that_merely_end_in_bot_are_not_recognised(login):
    assert not is_bot_login(login)


@pytest.mark.parametrize(
    "user, is_bot",
    [
        ({"login": "codecov", "type": "Bot"}, True),
        ({"login": "renovate[bot]", "type": "User"}, True),
        ({"username": "project_9_bot_abcdef", "bot": False}, True),
        ({"username": "mergebot", "bot": True}, True),
        ({"login": "talbot", "type": "User"}, False),
        ({"username": "abbot", "bot": False}, False),
        (None, False),
    ],
)
def test_github_and_gitlab_user_objects(user, is_bot):
    assert looks_like_bot(user) is is_bot


def test_a_new_community_lists_the_common_bots(acme):
    community = Community.objects.create(owner=acme.owner, name="Initech")

    assert community.known_bots == DEFAULT_KNOWN_BOTS
    assert {"slackbot", "codecov-commenter", "dependabot", "github-actions", "renovate"} <= community.known_bot_names
    assert not {"talbot", "abbot"} & community.known_bot_names


# Marking at import


@pytest.fixture
def github(acme, web, monkeypatch):
    """A GitHub repository with one pull request, which people and bots comment on."""
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    source, channel = add_source(acme.community, "corm.plugins.github", "acme")
    channel.origin_id = "https://github.com/acme/widgets"
    channel.save()
    issue = {
        "number": 7,
        "url": f"{GITHUB_API}/repos/acme/widgets/issues/7",
        "html_url": "https://github.com/acme/widgets/pull/7",
        "comments_url": f"{GITHUB_API}/repos/acme/widgets/issues/7/comments",
        "user": {"login": "dependabot[bot]", "type": "Bot"},
        "title": "Bump widgets",
        "body": "Bumps widgets.",
        "comments": 4,
        "created_at": (NOW - datetime.timedelta(days=2)).strftime(STAMP),
        "pull_request": {"url": f"{GITHUB_API}/repos/acme/widgets/pulls/7"},
    }
    commenters = [
        {"login": "sonarqubecloud", "type": "Bot"},
        {"login": "codecov-commenter", "type": "User"},
        {"login": "talbot", "type": "User"},
        {"login": "abbot", "type": "User"},
    ]
    comments = [
        {
            "url": f"{GITHUB_API}/repos/acme/widgets/issues/comments/{n}",
            "html_url": f"https://github.com/acme/widgets/pull/7#issuecomment-{n}",
            "user": user,
            "body": "Looks fine",
            "created_at": (NOW - datetime.timedelta(days=1)).strftime(STAMP),
        }
        for n, user in enumerate(commenters)
    ]
    web.responses[("GET", f"{GITHUB_API}/repos/acme/widgets/issues")] = as_json([issue])
    web.responses[("GET", issue["comments_url"])] = as_json(comments)
    web.responses[("GET", f"{GITHUB_API}/repos/acme/widgets/pulls/7/reviews")] = as_json([])
    for user in [issue["user"]] + commenters:
        web.responses[("GET", f"{GITHUB_API}/users/{quote(user['login'])}")] = as_json(
            {"login": user["login"], "name": None, "email": None, "avatar_url": None}
        )
    return channel


def run_github(channel):
    GithubImporter(channel.source).run()
    channel.refresh_from_db()
    assert channel.import_failed_message is None
    return {
        contact.detail: contact.member.role
        for contact in Contact.objects.filter(source=channel.source).select_related("member")
    }


def test_github_bots_are_marked_and_people_called_talbot_are_not(github):
    roles = run_github(github)

    assert roles == {
        "dependabot[bot]": Member.BOT,  # [bot] login and type Bot
        "sonarqubecloud": Member.BOT,  # type Bot
        "codecov-commenter": Member.BOT,  # in the community's list
        "talbot": Member.COMMUNITY,
        "abbot": Member.COMMUNITY,
    }


def test_github_import_leaves_staff_and_roles_set_by_hand_alone(github):
    staff = add_member(github.source.community, github.source, "dependabot[bot]", role=Member.STAFF, origin_id="github.com/dependabot[bot]")
    by_hand = add_member(github.source.community, github.source, "sonarqubecloud", origin_id="github.com/sonarqubecloud", by_hand=True)

    roles = run_github(github)

    assert Contact.objects.filter(source=github.source).count() == 5  # matched, not added again
    assert role_of(staff) == Member.STAFF
    assert role_of(by_hand) == Member.COMMUNITY
    assert roles["codecov-commenter"] == Member.BOT


def gitlab_issue(author):
    return {
        "id": 501,
        "iid": 1,
        "project_id": 3,
        "created_at": "2026-01-01T10:00:00.000Z",
        "updated_at": "2026-01-01T10:00:00.000Z",
        "web_url": "https://gitlab.com/acme/widgets/-/issues/1",
        "author": author,
        "description": "Pipeline report",
        "title": "Report",
        "user_notes_count": 0,
    }


@pytest.mark.parametrize(
    "author, role",
    [
        ({"username": "project_3_bot_0a1b2c", "name": "Deploy token"}, Member.BOT),
        ({"username": "ci-helper", "name": "CI helper", "bot": True}, Member.BOT),
        ({"username": "renovate[bot]", "name": "Renovate"}, Member.BOT),
        ({"username": "talbot", "name": "Jo Talbot", "bot": False}, Member.COMMUNITY),
    ],
)
def test_gitlab_bots_are_marked(acme, author, role):
    source, channel = add_source(acme.community, "corm.plugins.gitlab", "acme-gitlab")
    author = dict(author, web_url=f"https://gitlab.com/{author['username']}", avatar_url=None)

    GitlabImporter(source).import_comments(source, channel, gitlab_issue(author), GITLAB_ISSUE_COMMENTS)

    assert Contact.objects.get(source=source).member.role == role


def slack_message(user_id, ts):
    return {"type": "message", "user": user_id, "ts": ts, "text": "Reminder: stand-up"}


@pytest.mark.parametrize(
    "profile, role",
    [
        ({"id": "USLACKBOT", "name": "slackbot", "is_bot": False}, Member.BOT),
        ({"id": "U0JIRA", "name": "jirabot", "is_bot": True}, Member.BOT),
        ({"id": "U0TALBOT", "name": "talbot", "is_bot": False}, Member.COMMUNITY),
    ],
)
def test_slack_bots_are_marked(acme, profile, role):
    acme.community.known_bots = ""  # so only Slack's own signals count
    acme.community.save()
    source, channel = add_source(acme.community, "corm.plugins.slack", "acme-slack")
    importer = SlackImporter(source)
    importer._users[profile["id"]] = dict(profile, real_name=profile["name"], profile={"email": None, "real_name": profile["name"]})

    importer.import_message(channel, slack_message(profile["id"], "1700000000.000100"))

    assert Contact.objects.get(source=source).member.role == role


def test_discord_bot_flag_still_marks_bots_but_not_staff(acme):
    source, channel = add_source(acme.community, "corm.plugins.discord", "acme-discord")
    staff = add_member(acme.community, source, "helper", role=Member.STAFF, origin_id="22")
    importer = DiscordImporter(source)
    message = {
        "id": "900",
        "author": {"id": "11", "username": "carl-bot", "bot": True},
        "content": "Hi <@!22>",
        "mentions": [{"id": "22", "username": "helper", "bot": True}],
    }

    importer.import_message(channel, message, NOW)

    assert Contact.objects.get(source=source, origin_id="11").member.role == Member.BOT
    assert role_of(staff) == Member.STAFF


def test_known_bots_match_ignoring_case_and_surrounding_spaces(acme):
    acme.community.known_bots = "  MautiBot  \n\n\tthe-mautibot\nJIRABOT "
    acme.community.save()
    source, channel = add_source(acme.community, "corm.plugins.api", "acme-api")
    importer = PluginImporter(source)

    marked = importer.make_member("x/1", detail="mautibot", channel=channel)
    by_name = importer.make_member("x/2", detail="u-2", name="The-Mautibot", channel=channel)
    partial = importer.make_member("x/3", detail="mautibot-fan", channel=channel)

    assert role_of(marked) == Member.BOT
    assert role_of(by_name) == Member.BOT
    assert role_of(partial) == Member.COMMUNITY


# The community's list on its settings page


def edit_community_form(community, **changes):
    data = {
        "name": community.name,
        "suggest_tag": "on",
        "suggest_company": "on",
        "suggest_merge": "on",
        "suggest_contribution": "on",
        "suggest_task": "on",
        "inactivity_threshold_days": 30,
        "inactivity_threshold_previous_activity": 50,
        "inactivity_threshold_previous_days": 90,
        "resuming_threshold_days": 30,
        "resuming_threshold_previous_activity": 20,
        "resuming_threshold_previous_days": 90,
        "known_bots": community.known_bots,
    }
    data.update(changes)
    return data


def test_the_edit_page_shows_and_saves_the_list(owner_client, acme):
    community = acme.community

    page = owner_client.get(f"/community/{community.id}/change")
    assert page.status_code == 200
    assert 'name="known_bots"' in page.content.decode()

    response = owner_client.post(
        f"/community/{community.id}/change",
        edit_community_form(community, known_bots="slackbot\nmautibot\nthe-mautibot"),
    )

    assert response.status_code == 302
    community.refresh_from_db()
    assert community.known_bot_names == {"slackbot", "mautibot", "the-mautibot"}
    settings_page = owner_client.get(f"/community/{community.id}/settings")
    assert "the-mautibot" in settings_page.content.decode()


def test_a_manager_who_is_not_the_owner_can_edit_the_list(client, acme):
    manager = User.objects.create_user("mona", "mona@example.com", PASSWORD)
    manager.groups.add(acme.community.managers)
    client.force_login(manager)

    response = client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots="mautibot"),
    )

    assert response.status_code == 302
    acme.community.refresh_from_db()
    assert acme.community.known_bots == "mautibot"


def test_a_manager_of_another_community_cannot_edit_the_list(globex_client, acme):
    before = acme.community.known_bots

    page = globex_client.get(f"/community/{acme.community.id}/change")
    response = globex_client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots="ada"),
    )

    assert page.status_code == 404
    assert response.status_code == 404
    acme.community.refresh_from_db()
    assert acme.community.known_bots == before


def test_signed_out_visitors_cannot_edit_the_list(client, acme):
    before = acme.community.known_bots

    response = client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots="ada"),
    )

    assert response.status_code == 302
    assert "/login" in response["Location"]
    acme.community.refresh_from_db()
    assert acme.community.known_bots == before


# The mark_bots command


@pytest.fixture
def existing(acme):
    """Members imported before detection existed, all still in the Community role."""
    community = acme.community
    community.known_bots = "codecov-commenter\nMautibot"
    community.save()
    github, _ = add_source(community, "corm.plugins.github", "acme-github")
    slack, _ = add_source(community, "corm.plugins.slack", "acme-slack")
    return {
        "app": add_member(community, github, "stale[bot]"),
        "listed": add_member(community, github, "codecov-commenter", name="Codecov Comments Bot"),
        "listed_by_name": add_member(community, github, "the-bot-account", name="mautibot"),
        "slackbot": add_member(community, slack, "Slackbot", origin_id="slack.com/USLACKBOT"),
        "talbot": add_member(community, github, "talbot", name="Jo Talbot"),
        "abbot": add_member(community, slack, "abbot", origin_id="slack.com/U0ABBOT"),
        "staff": add_member(community, github, "github-actions[bot]", role=Member.STAFF),
        "by_hand": add_member(community, github, "dependabot[bot]", by_hand=True),
    }


def test_mark_bots_marks_existing_bots_only(existing, acme):
    out = io.StringIO()
    call_command("mark_bots", community_id=acme.community.id, stdout=out)

    roles = {key: role_of(member) for key, member in existing.items()}
    assert roles == {
        "app": Member.BOT,
        "listed": Member.BOT,
        "listed_by_name": Member.BOT,
        "slackbot": Member.BOT,
        "talbot": Member.COMMUNITY,
        "abbot": Member.COMMUNITY,
        "staff": Member.STAFF,
        "by_hand": Member.COMMUNITY,
    }
    assert "Marked 4 member(s) as bots" in out.getvalue()
    assert "Marked stale[bot]" in out.getvalue()
    assert "Talbot" not in out.getvalue()


def test_mark_bots_dry_run_changes_nothing(existing, acme):
    out = io.StringIO()
    call_command("mark_bots", community_id=acme.community.id, dry_run=True, stdout=out)

    assert all(role_of(m) != Member.BOT for m in existing.values())
    assert "Would mark 4 member(s) as bots" in out.getvalue()
    assert "Would mark Slackbot" in out.getvalue()


def test_mark_bots_keeps_to_the_community_it_is_given(existing, acme, globex):
    other_source, _ = add_source(globex.community, "corm.plugins.github", "globex-github")
    other = add_member(globex.community, other_source, "stale[bot]")

    call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())

    assert role_of(existing["app"]) == Member.BOT
    assert role_of(other) == Member.COMMUNITY


def test_mark_bots_without_a_community_runs_for_every_active_community(existing, globex):
    other_source, _ = add_source(globex.community, "corm.plugins.github", "globex-github")
    other = add_member(globex.community, other_source, "stale[bot]")

    call_command("mark_bots", stdout=io.StringIO())

    assert role_of(other) == Member.BOT


def test_mark_bots_rejects_an_unknown_community(db):
    with pytest.raises(CommandError, match="There is no community 987654"):
        call_command("mark_bots", community_id=987654, stdout=io.StringIO())
