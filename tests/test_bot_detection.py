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
from conftest import PASSWORD
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError

from corm.bots import is_bot_login, looks_like_bot
from corm.models import Channel, Community, Contact, Member, MemberMergeRecord, Source
from corm.plugins import PluginImporter
from corm.plugins.discord import DiscordImporter
from corm.plugins.github import GithubImporter
from corm.plugins.gitlab import (
    GITLAB_ISSUE_COMMENTS,
    GITLAB_MR_COMMENTS,
    GitlabImporter,
)
from corm.plugins.slack import SlackImporter

pytestmark = pytest.mark.django_db

# Naive UTC, as the importers and the models store it (USE_TZ is off).
NOW = datetime.datetime.utcnow().replace(microsecond=0)  # noqa: DTZ003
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


def add_member(
    community,
    source,
    detail,
    *,
    name=None,
    role=Member.COMMUNITY,
    origin_id=None,
    by_hand=False,
):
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
    [
        "dependabot[bot]",
        "GitHub-Actions[Bot]",
        "project_42_bot",
        "group_7_bot_0123456789abcdef",
        "project_42_bot2",
    ],
)
def test_account_names_only_a_bot_can_have_are_recognised(login):
    assert is_bot_login(login)


@pytest.mark.parametrize(
    "login",
    [
        "talbot",
        "Talbot",
        "abbot",
        "Abbot",
        "mautibot",
        "robot",
        "bot",
        "project_bot",
        None,
        "",
    ],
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


# Marking at import


@pytest.fixture
def github(acme, web, monkeypatch):
    """A GitHub repository with one pull request, which people and bots comment on."""
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    _, channel = add_source(acme.community, "corm.plugins.github", "acme")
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
    web.responses[("GET", f"{GITHUB_API}/repos/acme/widgets/pulls/7/reviews")] = (
        as_json([])
    )
    for user in [issue["user"], *commenters]:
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
        for contact in Contact.objects.filter(source=channel.source).select_related(
            "member"
        )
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
    staff = add_member(
        github.source.community,
        github.source,
        "dependabot[bot]",
        role=Member.STAFF,
        origin_id="github.com/dependabot[bot]",
    )
    by_hand = add_member(
        github.source.community,
        github.source,
        "sonarqubecloud",
        origin_id="github.com/sonarqubecloud",
        by_hand=True,
    )

    roles = run_github(github)

    assert (
        Contact.objects.filter(source=github.source).count() == 5
    )  # matched, not added again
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
    author = dict(
        author, web_url=f"https://gitlab.com/{author['username']}", avatar_url=None
    )

    GitlabImporter(source).import_comments(
        source, channel, gitlab_issue(author), GITLAB_ISSUE_COMMENTS
    )

    assert Contact.objects.get(source=source).member.role == role


def test_gitlab_merge_request_submitters_and_note_authors_are_checked(acme, web):
    source, channel = add_source(acme.community, "corm.plugins.gitlab", "acme-gitlab")

    def gitlab_user(username, **flags):
        return dict(
            flags,
            username=username,
            name=username,
            web_url=f"https://gitlab.com/{username}",
            avatar_url=None,
        )

    merge_request = dict(
        gitlab_issue(gitlab_user("group_5_bot_ff00", bot=True)), user_notes_count=2
    )
    notes = [
        {
            "id": 1,
            "created_at": "2026-01-02T10:00:00.000Z",
            "body": "Pipeline passed",
            "author": gitlab_user("ci-runner", bot=True),
        },
        {
            "id": 2,
            "created_at": "2026-01-02T11:00:00.000Z",
            "body": "Thanks",
            "author": gitlab_user("talbot", bot=False),
        },
    ]
    web.responses[
        ("GET", "https://example.com/api/v4/projects/3/merge_requests/1/discussions")
    ] = as_json([{"notes": notes}])

    GitlabImporter(source).import_comments(
        source, channel, merge_request, GITLAB_MR_COMMENTS
    )

    roles = {
        c.detail: c.member.role
        for c in Contact.objects.filter(source=source).select_related("member")
    }
    assert roles == {
        "group_5_bot_ff00": Member.BOT,
        "ci-runner": Member.BOT,
        "talbot": Member.COMMUNITY,
    }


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
    importer._users[profile["id"]] = dict(
        profile,
        real_name=profile["name"],
        profile={"email": None, "real_name": profile["name"]},
    )

    importer.import_message(channel, slack_message(profile["id"], "1700000000.000100"))

    assert Contact.objects.get(source=source).member.role == role


def test_discord_bot_flag_still_marks_bots_but_not_staff(acme):
    source, channel = add_source(acme.community, "corm.plugins.discord", "acme-discord")
    staff = add_member(
        acme.community, source, "helper", role=Member.STAFF, origin_id="22"
    )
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


@pytest.mark.parametrize(
    "connector, detail",
    [
        ("corm.plugins.discord", "project_42_bot"),
        ("corm.plugins.api", "project_42_bot"),
        ("corm.plugins.meetup", "Kim [bot]"),
    ],
)
def test_bot_name_formats_count_only_on_github_and_gitlab(acme, connector, detail):
    source, channel = add_source(acme.community, connector, "elsewhere")

    member = PluginImporter(source).make_member(
        "elsewhere/1", detail=detail, channel=channel
    )
    call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())

    assert role_of(member) == Member.COMMUNITY


def test_known_bots_match_ignoring_case_and_surrounding_spaces(acme):
    acme.community.known_bots = "  MautiBot  \n\n\tthe-mautibot\nJIRABOT "
    acme.community.save()
    source, channel = add_source(acme.community, "corm.plugins.api", "acme-api")
    importer = PluginImporter(source)

    marked = importer.make_member("x/1", detail="mautibot", channel=channel)
    by_name = importer.make_member(
        "x/2", detail="u-2", name="The-Mautibot", channel=channel
    )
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


@pytest.mark.parametrize(
    "known_bots, error",
    [
        ("x" * 10001, "at most 10,000 characters"),
        ("\n".join(f"bot-{n}" for n in range(501)), "at most 500 names"),
    ],
    ids=["characters", "names"],
)
def test_the_list_has_a_size_limit(owner_client, acme, known_bots, error):
    before = acme.community.known_bots

    response = owner_client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots=known_bots),
    )

    assert response.status_code == 200
    assert error in response.content.decode()
    acme.community.refresh_from_db()
    assert acme.community.known_bots == before


@pytest.mark.parametrize(
    "limit, value, known_bots, error",
    [
        ("KNOWN_BOTS_MAX_CHARACTERS", 1234, "x" * 1235, "at most 1,234 characters"),
        ("KNOWN_BOTS_MAX_NAMES", 2, "a\nb\nc", "at most 2 names"),
    ],
    ids=["characters", "names"],
)
def test_the_size_limit_message_gives_the_limit(
    owner_client, acme, monkeypatch, limit, value, known_bots, error
):
    from frontendv2.views.community import CommunityForm

    monkeypatch.setattr(CommunityForm, limit, value)

    response = owner_client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots=known_bots),
    )

    assert response.status_code == 200
    assert error in response.content.decode()


def test_a_list_at_the_limit_is_saved(owner_client, acme):
    known_bots = "\n".join(f"bot-{n}" for n in range(500))

    response = owner_client.post(
        f"/community/{acme.community.id}/change",
        edit_community_form(acme.community, known_bots=known_bots),
    )

    assert response.status_code == 302
    acme.community.refresh_from_db()
    assert len(acme.community.known_bot_names) == 500


def test_the_settings_page_escapes_the_list(owner_client, acme):
    acme.community.known_bots = "<script>alert(1)</script>\nslackbot"
    acme.community.save()

    page = owner_client.get(f"/community/{acme.community.id}/settings").content.decode()

    assert "&lt;script&gt;alert(1)&lt;/script&gt;<br>slackbot" in page
    assert "<script>alert(1)" not in page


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
    gitlab, _ = add_source(community, "corm.plugins.gitlab", "acme-gitlab")
    discord, _ = add_source(community, "corm.plugins.discord", "acme-discord")
    meetup, _ = add_source(community, "corm.plugins.meetup", "acme-meetup")
    return {
        "app": add_member(community, github, "stale[bot]"),
        "listed": add_member(
            community, github, "codecov-commenter", name="Codecov Comments Bot"
        ),
        "listed_by_name": add_member(
            community, github, "the-bot-account", name="mautibot"
        ),
        "slackbot": add_member(
            community, slack, "Slackbot", origin_id="slack.com/USLACKBOT"
        ),
        "talbot": add_member(community, github, "talbot", name="Jo Talbot"),
        "abbot": add_member(community, slack, "abbot", origin_id="slack.com/U0ABBOT"),
        "staff": add_member(
            community, github, "github-actions[bot]", role=Member.STAFF
        ),
        "by_hand": add_member(community, github, "dependabot[bot]", by_hand=True),
        "gitlab_token": add_member(community, gitlab, "project_9_bot_0a1b"),
        "discord_name": add_member(community, discord, "project_42_bot"),
        "meetup_name": add_member(community, meetup, "Kim [bot]"),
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
        "gitlab_token": Member.BOT,
        "discord_name": Member.COMMUNITY,
        "meetup_name": Member.COMMUNITY,
    }
    assert "Marked 5 member(s) as bots" in out.getvalue()
    assert "Marking stale[bot]" in out.getvalue()
    assert "Talbot" not in out.getvalue()


def test_mark_bots_with_an_empty_known_bots_list_still_marks_app_accounts(acme):
    acme.community.known_bots = ""
    acme.community.save()
    source, _ = add_source(acme.community, "corm.plugins.github", "acme-github")
    app = add_member(acme.community, source, "stale[bot]")
    out = io.StringIO()

    call_command("mark_bots", community_id=acme.community.id, stdout=out)

    assert role_of(app) == Member.BOT
    assert "Marked 1 member(s) as bots" in out.getvalue()


@pytest.mark.parametrize("detail", ["Stale[BOT]", "Project_9_Bot_0A1B"])
def test_mark_bots_ignores_case_in_account_names(acme, detail):
    source, _ = add_source(acme.community, "corm.plugins.github", "acme-github")
    member = add_member(acme.community, source, detail)

    call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())

    assert role_of(member) == Member.BOT


def test_mark_bots_dry_run_changes_nothing(existing, acme):
    out = io.StringIO()
    call_command("mark_bots", community_id=acme.community.id, dry_run=True, stdout=out)

    assert all(role_of(m) != Member.BOT for m in existing.values())
    assert "Would mark 5 member(s) as bots" in out.getvalue()
    assert "Would mark Slackbot" in out.getvalue()


def test_mark_bots_keeps_to_the_community_it_is_given(existing, acme, globex):
    other_source, _ = add_source(
        globex.community, "corm.plugins.github", "globex-github"
    )
    other = add_member(globex.community, other_source, "stale[bot]")

    call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())

    assert role_of(existing["app"]) == Member.BOT
    assert role_of(other) == Member.COMMUNITY


def test_mark_bots_without_a_community_runs_for_every_active_community(
    existing, globex
):
    other_source, _ = add_source(
        globex.community, "corm.plugins.github", "globex-github"
    )
    other = add_member(globex.community, other_source, "stale[bot]")

    call_command("mark_bots", stdout=io.StringIO())

    assert role_of(other) == Member.BOT


@pytest.mark.parametrize(
    "status", [Community.ARCHIVED, Community.SUSPENDED, Community.DEACTIVE]
)
def test_mark_bots_without_a_community_skips_communities_that_are_not_active(
    acme, status
):
    archived = Community.objects.create(owner=acme.owner, name="Initech", status=status)
    source, _ = add_source(archived, "corm.plugins.github", "initech-github")
    member = add_member(archived, source, "stale[bot]")

    call_command("mark_bots", stdout=io.StringIO())

    assert role_of(member) == Member.COMMUNITY


def test_mark_bots_counts_only_the_members_it_changed(existing, acme, monkeypatch):
    """A member set by hand after being found is not changed, nor counted."""
    from corm.management.commands import mark_bots

    found = mark_bots.Command.candidates

    def found_then_set_by_hand(self, community):
        candidates = found(self, community)
        Member.objects.filter(pk=existing["app"].pk).update(auto_update_role=False)
        return candidates

    monkeypatch.setattr(mark_bots.Command, "candidates", found_then_set_by_hand)
    out = io.StringIO()
    call_command("mark_bots", community_id=acme.community.id, stdout=out)

    assert role_of(existing["app"]) == Member.COMMUNITY
    assert "Marked 4 member(s) as bots" in out.getvalue()


def test_mark_bots_uses_a_fixed_number_of_queries(
    existing, acme, django_assert_max_num_queries
):
    with django_assert_max_num_queries(6):
        call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())


def test_mark_bots_rejects_an_unknown_community(db):
    with pytest.raises(CommandError, match="There is no community 987654"):
        call_command("mark_bots", community_id=987654, stdout=io.StringIO())


# Roles set by hand


def member_form(member, **changes):
    data = {
        "name": member.name,
        "company": member.company_id or "",
        "role": member.role,
        "email_address": member.email_address or "",
        "avatar_url": "",
        "phone_number": "",
        "mailing_address": "",
    }
    data.update(changes)
    return data


def test_setting_a_role_by_hand_stops_detection_changing_it(owner_client, acme):
    source, channel = add_source(acme.community, "corm.plugins.github", "acme-github")
    member = add_member(acme.community, source, "renovate[bot]")
    member.role = Member.BOT
    member.save()

    response = owner_client.post(
        f"/member/{member.id}/edit", member_form(member, role=Member.COMMUNITY)
    )

    assert response.status_code == 302
    member.refresh_from_db()
    assert member.role == Member.COMMUNITY
    assert member.auto_update_role is False

    # Neither the next import nor the nightly command turns it back.
    PluginImporter(source).make_member(
        f"{source.connector}/renovate[bot]",
        detail="renovate[bot]",
        channel=channel,
        bot=True,
    )
    call_command("mark_bots", community_id=acme.community.id, stdout=io.StringIO())
    assert role_of(member) == Member.COMMUNITY


def test_saving_a_member_without_changing_the_role_keeps_detection_on(
    owner_client, acme
):
    member = acme.member

    response = owner_client.post(
        f"/member/{member.id}/edit", member_form(member, name="Ada L.")
    )

    assert response.status_code == 302
    member.refresh_from_db()
    assert member.name == "Ada L."
    assert member.auto_update_role is True


def test_a_manager_can_hand_the_role_back_to_detection(owner_client, acme):
    member = acme.member
    member.auto_update_role = False
    member.save()

    response = owner_client.post(
        f"/member/{member.id}/settings",
        {"auto_update_role": "on", "auto_update_company": "on"},
    )

    assert response.status_code == 302
    member.refresh_from_db()
    assert member.auto_update_role is True


def staff_company_form(company, is_staff):
    data = {"name": company.name, "website": company.website or "", "domains": ""}
    if is_staff:
        data["is_staff"] = "on"
    return data


def test_making_a_company_staff_leaves_roles_set_by_hand_alone(owner_client, acme):
    company = acme.company
    by_hand = Member.objects.get(company=company, name__startswith="Ada")
    by_hand.auto_update_role = False
    by_hand.save()
    automatic = Member.objects.get(company=company, name__startswith="Grace")

    response = owner_client.post(
        f"/company/{company.id}/edit", staff_company_form(company, True)
    )
    assert response.status_code == 302
    assert (role_of(by_hand), role_of(automatic)) == (Member.COMMUNITY, Member.STAFF)

    by_hand.role = Member.STAFF
    by_hand.save()
    owner_client.post(f"/company/{company.id}/edit", staff_company_form(company, False))
    assert (role_of(by_hand), role_of(automatic)) == (Member.STAFF, Member.COMMUNITY)


def test_joining_a_staff_company_leaves_a_role_set_by_hand_alone(acme):
    staff = acme.company
    staff.is_staff = True
    staff.tag = acme.tag
    staff.save()
    source, _ = add_source(acme.community, "corm.plugins.api", "acme-api")
    by_hand = add_member(acme.community, source, "kim", by_hand=True)
    automatic = add_member(acme.community, source, "lee")

    by_hand.set_company(staff)
    automatic.set_company(staff)

    assert (role_of(by_hand), role_of(automatic)) == (Member.COMMUNITY, Member.STAFF)


# Merging


def merge_pair(acme, *, kept, removed):
    source, _ = add_source(acme.community, "corm.plugins.github", "acme-github")
    keep = add_member(acme.community, source, "keep", role=kept[0], by_hand=kept[1])
    gone = add_member(
        acme.community, source, "gone", role=removed[0], by_hand=removed[1]
    )
    keep.merge_with(gone)
    keep.refresh_from_db()
    return keep


@pytest.mark.parametrize(
    "kept, removed, role, by_hand",
    [
        # Detected roles merge as before: Bot wins, then Staff.
        ((Member.COMMUNITY, False), (Member.BOT, False), Member.BOT, False),
        ((Member.STAFF, False), (Member.BOT, False), Member.BOT, False),
        ((Member.COMMUNITY, False), (Member.STAFF, False), Member.STAFF, False),
        # A role set by hand on either side outlasts a detected one.
        ((Member.COMMUNITY, True), (Member.BOT, False), Member.COMMUNITY, True),
        ((Member.BOT, False), (Member.COMMUNITY, True), Member.COMMUNITY, True),
        # Set by hand on both sides, the kept member's role stays.
        ((Member.STAFF, True), (Member.BOT, True), Member.STAFF, True),
    ],
)
def test_merging_members_keeps_a_role_set_by_hand(acme, kept, removed, role, by_hand):
    merged = merge_pair(acme, kept=kept, removed=removed)

    assert merged.role == role
    assert merged.auto_update_role is not by_hand


def test_undoing_a_merge_restores_whether_each_role_was_set_by_hand(acme):
    merged = merge_pair(
        acme, kept=(Member.BOT, False), removed=(Member.COMMUNITY, True)
    )

    restored = MemberMergeRecord.objects.get(merged_with=merged).restore()

    merged.refresh_from_db()
    assert (merged.role, merged.auto_update_role) == (Member.BOT, True)
    assert (restored.role, restored.auto_update_role) == (Member.COMMUNITY, False)


def test_undoing_a_merge_keeps_a_role_changed_by_hand_since(acme):
    """If the merged member's role was set by hand after the merge, it stays so."""
    merged = merge_pair(
        acme, kept=(Member.BOT, False), removed=(Member.COMMUNITY, True)
    )
    merged.role = Member.STAFF
    merged.save()

    MemberMergeRecord.objects.get(merged_with=merged).restore()

    merged.refresh_from_db()
    assert (merged.role, merged.auto_update_role) == (Member.STAFF, False)


def test_undoing_a_merge_hands_an_unchanged_role_back_to_detection(acme):
    """The same role on both sides, set by hand only on the removed member."""
    merged = merge_pair(
        acme, kept=(Member.COMMUNITY, False), removed=(Member.COMMUNITY, True)
    )
    assert merged.auto_update_role is False

    restored = MemberMergeRecord.objects.get(merged_with=merged).restore()

    merged.refresh_from_db()
    assert (merged.role, merged.auto_update_role) == (Member.COMMUNITY, True)
    assert (restored.role, restored.auto_update_role) == (Member.COMMUNITY, False)


# Undoing merges


def test_a_merge_of_members_never_seen_can_be_undone(acme):
    source, _ = add_source(acme.community, "corm.plugins.api", "acme-api")
    keep = add_member(acme.community, source, "keep")
    gone = add_member(acme.community, source, "gone")
    Member.objects.filter(pk__in=[keep.pk, gone.pk]).update(last_seen=None)
    keep.refresh_from_db()
    gone.refresh_from_db()
    keep.merge_with(gone)

    restored = MemberMergeRecord.objects.get(merged_with=keep).restore()

    keep.refresh_from_db()
    assert keep.last_seen is None
    assert restored.last_seen is None
    assert list(restored.contact_set.values_list("detail", flat=True)) == ["gone"]
    assert list(keep.contact_set.values_list("detail", flat=True)) == ["keep"]


def test_a_merge_recorded_before_roles_were_kept_can_be_undone(acme):
    merged = merge_pair(
        acme, kept=(Member.COMMUNITY, False), removed=(Member.BOT, False)
    )
    record = MemberMergeRecord.objects.get(merged_with=merged)
    for side in ("removed", "original"):
        del record.data[side]["auto_update_role"]
    record.save()

    restored = record.restore()

    merged.refresh_from_db()
    assert (merged.role, merged.auto_update_role) == (Member.COMMUNITY, True)
    assert (restored.role, restored.auto_update_role) == (Member.BOT, True)


def test_a_failed_undo_changes_nothing(acme, monkeypatch):
    merged = merge_pair(
        acme, kept=(Member.COMMUNITY, False), removed=(Member.BOT, False)
    )
    record = MemberMergeRecord.objects.get(merged_with=merged)
    members = Member.objects.filter(community=acme.community).count()

    def fail(self, *args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(MemberMergeRecord, "delete", fail)
    with pytest.raises(RuntimeError):
        record.restore()

    assert Member.objects.filter(community=acme.community).count() == members
    assert sorted(merged.contact_set.values_list("detail", flat=True)) == [
        "gone",
        "keep",
    ]
    merged.refresh_from_db()
    assert merged.role == Member.BOT
