import datetime
import json

import pytest
import requests
from django.core.management import call_command
from django.urls import reverse

from corm.models import (
    Channel,
    Community,
    Contact,
    Member,
    Source,
    UserAuthCredentials,
)
from corm.plugins import (
    AuthCheckInconclusive,
    AuthenticationFailed,
    check_source_auth,
    reddit,
)
from corm.plugins.github import GithubImporter
from corm.plugins.rss import RssImporter
from corm.plugins.slack import SlackImporter

pytestmark = pytest.mark.django_db

TOKEN = "test-sign-in-token"  # nosec B105
FEED_URL = "https://feeds.example.com/feed.xml"
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>News</title><link>https://example.com</link>
<description>Nothing yet</description></channel></rss>
"""
YESTERDAY = datetime.datetime(2026, 12, 9, 12, 0)


def json_answer(data, status=200):
    return ("application/json", json.dumps(data).encode(), status)


def github_source(community, *repos):
    source = Source.objects.create(
        community=community,
        connector="corm.plugins.github",
        name="GitHub",
        server="https://github.com",
        auth_id="acme",
        auth_secret=TOKEN,
    )
    for repo in repos:
        Channel.objects.create(
            source=source,
            name=repo,
            origin_id=f"https://github.com/acme/{repo}",
            first_import=YESTERDAY,
            last_import=YESTERDAY,
        )
    return source


def test_a_new_source_has_not_been_checked(acme):
    source = Source.objects.get(pk=acme.source.pk)

    assert source.auth_status == Source.AUTH_UNKNOWN
    assert source.auth_checked is None
    assert source.auth_error is None


def test_an_import_stops_at_the_first_rejected_sign_in(acme, web):
    """A revoked token fails the source once, not every channel one by one."""
    source = github_source(acme.community, "one", "two", "three")
    for repo in ("one", "two", "three"):
        web.responses[("GET", f"https://api.github.com/repos/acme/{repo}/issues")] = (
            json_answer({"message": "Bad credentials"}, status=401)
        )

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_checked is not None
    assert "401" in source.auth_error
    assert TOKEN not in source.auth_error
    assert "Bad credentials" not in source.auth_error
    for channel in source.channel_set.all():
        assert channel.last_import == YESTERDAY
        assert channel.first_import == YESTERDAY
        assert channel.import_failed_attempts == 0
        assert channel.import_failed_message is None
        assert channel.enabled


def test_a_full_import_rejected_at_sign_in_keeps_the_channel_dates(acme, web):
    source = github_source(acme.community, "one")
    Channel.objects.create(
        source=source, name="new", origin_id="https://github.com/acme/new"
    )
    for repo in ("one", "new"):
        web.responses[("GET", f"https://api.github.com/repos/acme/{repo}/issues")] = (
            json_answer({"message": "Bad credentials"}, status=401)
        )
    importer = GithubImporter(source)
    importer.full_import = True

    with pytest.raises(AuthenticationFailed):
        importer.run()

    dates = {
        channel.name: (channel.first_import, channel.last_import, channel.oldest_import)
        for channel in source.channel_set.all()
    }
    assert dates == {"one": (YESTERDAY, YESTERDAY, None), "new": (None, None, None)}


def test_a_successful_import_marks_the_sign_in_as_working(acme, web):
    web.responses[("GET", FEED_URL)] = ("application/rss+xml", EMPTY_FEED)
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.rss",
        name="News",
        server=FEED_URL,
        auth_status=Source.AUTH_FAILING,
        auth_error="Old problem",
    )
    Channel.objects.create(source=source, name="News", origin_id=FEED_URL)

    RssImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_checked is not None
    assert source.auth_error is None


def test_an_import_where_every_channel_fails_does_not_mark_the_sign_in_as_working(
    acme, web
):
    source = github_source(acme.community, "one")
    web.responses[("GET", "https://api.github.com/repos/acme/one/issues")] = (
        json_answer({"message": "Server error"}, status=500)
    )

    GithubImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_UNKNOWN
    assert source.channel_set.get().import_failed_attempts == 1


def test_updating_member_details_stops_at_a_rejected_sign_in(acme, web):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = github_source(acme.community)
    for login in ("ada", "grace"):
        Contact.objects.create(
            member=Member.objects.create(
                community=acme.community, name=login, first_seen=YESTERDAY
            ),
            source=source,
            origin_id=f"github.com/{login}",
            detail=login,
        )
        web.responses[("GET", f"https://api.github.com/users/{login}")] = json_answer(
            {"message": "Bad credentials"}, status=401
        )

    call_command("update_member_info", source_id=source.pk)

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING


# One cheap signed-in request per connector: what it asks, and the answers that mean
# the sign-in works or no longer does.
REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
TWITTER_TOKEN_URL = "https://api.twitter.com/2/oauth2/token"
SALESFORCE_SERVER = "https://acme.my.salesforce.com"


def with_refresh(connector, token_url):
    def prepare(source, web):
        UserAuthCredentials.objects.create(
            user=source.community.owner,
            connector=connector,
            server=source.server,
            auth_id=source.auth_id,
            auth_secret=TOKEN,
            auth_refresh="test-refresh-token",
        )
        web.responses[("POST", token_url)] = json_answer(
            {"access_token": TOKEN, "token_type": "bearer"}
        )

    return prepare


CONNECTOR_CHECKS = {
    "corm.plugins.github": {
        "source": {"server": "https://github.com", "auth_id": "acme"},
        "request": ("GET", "https://api.github.com/user"),
        "working": json_answer({"login": "acme"}),
        "rejected": json_answer({"message": "Bad credentials"}, status=401),
    },
    "corm.plugins.gitlab": {
        "source": {"server": "https://gitlab.com", "auth_id": "acme"},
        "request": ("GET", "https://gitlab.com/api/v4/user"),
        "working": json_answer({"username": "acme"}),
        "rejected": json_answer({"message": "401 Unauthorized"}, status=401),
    },
    "corm.plugins.discord": {
        "source": {"server": "https://discord.com", "auth_id": "81384788765712384"},
        "request": ("GET", "https://discord.com/api/guilds/81384788765712384"),
        "working": json_answer({"id": "81384788765712384", "name": "Acme"}),
        "rejected": json_answer(
            {"message": "401: Unauthorized", "code": 0}, status=401
        ),
    },
    "corm.plugins.discourse": {
        "source": {"server": "https://forum.example.com", "auth_id": "system"},
        "request": ("GET", "https://forum.example.com/users/system.json"),
        "working": json_answer({"user": {"username": "system"}}),
        "rejected": json_answer(
            {
                "errors": [
                    (
                        "You are not permitted to view the requested resource. "
                        "The API username or key is invalid."
                    )
                ],
                "error_type": "invalid_access",
            },
            status=403,
        ),
    },
    "corm.plugins.facebook": {
        "source": {"server": "https://facebook.com", "auth_id": "1234567890"},
        "request": ("GET", "https://graph.facebook.com/v17.0/me"),
        "working": json_answer({"id": "42"}),
        "rejected": json_answer(
            {"error": {"type": "OAuthException", "code": 190}}, status=400
        ),
    },
    "corm.plugins.meetup": {
        "source": {"server": "https://meetup.com", "auth_id": "12345"},
        "request": ("POST", "https://api.meetup.com/gql"),
        "working": json_answer({"data": {"self": {"id": "42"}}}),
        "rejected": json_answer({"errors": [{"message": "Unauthorized"}]}, status=401),
    },
    "corm.plugins.reddit": {
        "source": {"server": "https://www.reddit.com", "auth_id": None},
        "prepare": with_refresh("corm.plugins.reddit", REDDIT_TOKEN_URL),
        "request": ("GET", "https://oauth.reddit.com/api/v1/me"),
        "working": json_answer({"name": "acme"}),
        "rejected": json_answer({"message": "Unauthorized", "error": 401}, status=401),
    },
    "corm.plugins.salesforce": {
        "source": {
            "server": SALESFORCE_SERVER,
            "auth_id": "https://login.salesforce.com/id/00D/005",
        },
        "prepare": with_refresh(
            "corm.plugins.salesforce", SALESFORCE_SERVER + "/services/oauth2/token"
        ),
        "request": ("GET", SALESFORCE_SERVER + "/services/oauth2/userinfo"),
        "working": json_answer({"user_id": "005"}),
        "rejected": ("text/plain", b"Bad_OAuth_Token", 401),
    },
    "corm.plugins.slack": {
        "source": {"server": "https://acme.slack.com", "auth_id": "T9TK3CUKW"},
        "request": ("GET", "https://slack.com/api/auth.test"),
        "working": json_answer({"ok": True, "team_id": "T9TK3CUKW"}),
        "rejected": json_answer({"ok": False, "error": "token_revoked"}),
    },
    "corm.plugins.stackexchange": {
        "source": {"server": "https://stackexchange.com", "auth_id": "stackoverflow"},
        "request": ("GET", "https://api.stackexchange.com/2.2/me"),
        "working": json_answer({"items": [{"user_id": 42}]}),
        "rejected": json_answer(
            {"error_id": 402, "error_name": "invalid_access_token"}, status=400
        ),
    },
    "corm.plugins.twitter": {
        "source": {"server": "https://api.twitter.com", "auth_id": "acme"},
        "prepare": with_refresh("corm.plugins.twitter", TWITTER_TOKEN_URL),
        "request": ("GET", "https://api.twitter.com/2/users/me"),
        "working": json_answer({"data": {"id": "42", "username": "acme"}}),
        "rejected": json_answer({"title": "Unauthorized", "status": 401}, status=401),
    },
}


TOKEN_URLS = {
    "corm.plugins.reddit": REDDIT_TOKEN_URL,
    "corm.plugins.twitter": TWITTER_TOKEN_URL,
    "corm.plugins.salesforce": SALESFORCE_SERVER + "/services/oauth2/token",
}


def connected_source(community, connector, web):
    check = CONNECTOR_CHECKS[connector]
    source = Source.objects.create(
        community=community,
        connector=connector,
        name=connector.rsplit(".", 1)[-1],
        auth_secret=TOKEN,
        **check["source"],
    )
    if "prepare" in check:
        check["prepare"](source, web)
    return source


@pytest.mark.parametrize("connector", sorted(CONNECTOR_CHECKS))
def test_a_working_sign_in_passes_the_check(acme, web, connector):
    source = connected_source(acme.community, connector, web)
    web.responses[CONNECTOR_CHECKS[connector]["request"]] = CONNECTOR_CHECKS[connector][
        "working"
    ]

    assert source.plugin.check_auth(source) is None
    assert [
        (request.method, request.url.partition("?")[0]) for request in web.requests
    ][-1] == CONNECTOR_CHECKS[connector]["request"]


@pytest.mark.parametrize("connector", sorted(CONNECTOR_CHECKS))
def test_a_rejected_sign_in_fails_the_check(acme, web, connector):
    source = connected_source(acme.community, connector, web)
    web.responses[CONNECTOR_CHECKS[connector]["request"]] = CONNECTOR_CHECKS[connector][
        "rejected"
    ]

    with pytest.raises(AuthenticationFailed) as refused:
        source.plugin.check_auth(source)

    assert refused.value.message
    assert TOKEN not in refused.value.message


@pytest.mark.parametrize("connector", ["corm.plugins.rss", "corm.plugins.ical"])
def test_feeds_need_no_sign_in_and_are_not_checked_over_the_network(
    acme, web, connector
):
    source = Source.objects.create(
        community=acme.community, connector=connector, name="Feed", server=FEED_URL
    )

    assert source.plugin.get_auth_kind() == "none"
    assert source.plugin.check_auth(source) is None
    assert web.requests == []


@pytest.mark.parametrize(
    "connector",
    ["corm.plugins.reddit", "corm.plugins.twitter", "corm.plugins.salesforce"],
)
def test_a_sign_in_that_cannot_be_renewed_fails_the_check(acme, web, connector):
    source = connected_source(acme.community, connector, web)
    web.responses[("POST", TOKEN_URLS[connector])] = json_answer(
        {"error": "invalid_grant"}, status=400
    )

    with pytest.raises(AuthenticationFailed) as refused:
        source.plugin.check_auth(source)

    assert "invalid_grant" not in refused.value.message


@pytest.mark.parametrize("connector", sorted(TOKEN_URLS))
@pytest.mark.parametrize(
    "answer",
    [
        json_answer({"error": "temporarily_unavailable"}, status=503),
        json_answer({"error": "server_error"}, status=500),
        json_answer({"error": "invalid_client"}, status=401),
        json_answer({"token_type": "bearer"}),
    ],
    ids=["temporarily_unavailable", "server_error", "invalid_client", "no_token"],
)
def test_a_renewal_that_fails_for_another_reason_is_inconclusive(
    acme, web, connector, answer
):
    source = connected_source(acme.community, connector, web)
    web.responses[("POST", TOKEN_URLS[connector])] = answer

    with pytest.raises(AuthCheckInconclusive):
        source.plugin.check_auth(source)


def test_renewing_a_sign_in_waits_no_longer_than_the_check_timeout(
    acme, web, settings, monkeypatch
):
    settings.AUTH_CHECK_TIMEOUT = 7
    timeouts = []
    send = requests.adapters.HTTPAdapter.send

    def timed(adapter, request, **kwargs):
        timeouts.append((request.url.partition("?")[0], kwargs.get("timeout")))
        return send(adapter, request, **kwargs)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", timed)
    for connector in sorted(TOKEN_URLS):
        source = connected_source(acme.community, connector, web)
        web.responses[CONNECTOR_CHECKS[connector]["request"]] = CONNECTOR_CHECKS[
            connector
        ]["working"]
        source.plugin.check_auth(source)

    assert {url for url, timeout in timeouts if timeout != 7} == set()
    assert {url for url, _ in timeouts} >= set(TOKEN_URLS.values())


def test_renewing_a_sign_in_keeps_a_status_recorded_meanwhile(acme, web):
    source = connected_source(acme.community, "corm.plugins.reddit", web)
    Source.objects.filter(pk=source.pk).update(
        auth_status=Source.AUTH_FAILING, auth_error="Recorded meanwhile"
    )

    reddit.refresh_auth(source)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "Recorded meanwhile"


def test_a_redirect_is_not_followed_and_is_inconclusive(acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = (
        "text/html",
        b"",
        302,
        {"Location": "https://elsewhere.example.com/login"},
    )

    with pytest.raises(AuthCheckInconclusive):
        source.plugin.check_auth(source)

    assert len(web.requests) == 1


def test_an_unexpected_answer_from_a_server_the_user_named_gives_no_status(acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)
    web.responses[CONNECTOR_CHECKS["corm.plugins.discourse"]["request"]] = (
        "text/html",
        b"",
        418,
    )

    with pytest.raises(AuthCheckInconclusive) as unclear:
        source.plugin.check_auth(source)

    assert "418" not in unclear.value.reason


@pytest.mark.parametrize(
    ("connector", "answer"),
    [
        (
            "corm.plugins.discourse",
            json_answer(
                {
                    "errors": ["You are not permitted to view the requested resource."],
                    "error_type": "invalid_access",
                },
                status=403,
            ),
        ),
        (
            "corm.plugins.facebook",
            json_answer({"error": {"type": "GraphMethodException", "code": 100}}, 400),
        ),
        (
            "corm.plugins.slack",
            json_answer({"ok": False, "error": "channel_not_found"}),
        ),
        (
            "corm.plugins.stackexchange",
            json_answer({"error_id": 502, "error_name": "throttle_violation"}, 400),
        ),
    ],
    ids=["discourse", "facebook", "slack", "stackexchange"],
)
def test_other_errors_are_not_taken_for_a_refused_sign_in(acme, web, connector, answer):
    source = connected_source(acme.community, connector, web)
    web.responses[CONNECTOR_CHECKS[connector]["request"]] = answer

    with pytest.raises(AuthCheckInconclusive):
        source.plugin.check_auth(source)


def test_a_service_error_is_not_mistaken_for_a_rejected_sign_in(acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"message": "Server error"}, status=502
    )

    with pytest.raises(AuthCheckInconclusive) as unclear:
        source.plugin.check_auth(source)

    assert "502" in unclear.value.reason


def test_checking_a_source_records_the_result(acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"message": "Bad credentials"}, status=401
    )

    check_source_auth(source)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_checked is not None
    assert "401" in source.auth_error

    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "acme"}
    )
    check_source_auth(source)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_error is None


def test_a_check_that_cannot_reach_the_service_keeps_the_last_status(acme, monkeypatch):
    source = connected_source(acme.community, "corm.plugins.github", None)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    source.refresh_from_db()

    def unreachable(*args, **kwargs):
        raise requests.ConnectionError(f"could not connect with {TOKEN}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", unreachable)

    check_source_auth(source)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_checked is not None
    assert source.auth_error is None


def test_an_inconclusive_check_keeps_a_failing_status_and_its_reason(acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(
        auth_status=Source.AUTH_FAILING,
        auth_error="The service refused the sign-in (HTTP 401)",
        auth_checked=YESTERDAY,
    )
    source.refresh_from_db()
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"message": "Server error"}, status=502
    )

    outcome, reason = check_source_auth(source)

    source.refresh_from_db()
    assert "502" in reason
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "The service refused the sign-in (HTTP 401)"
    assert source.auth_checked > YESTERDAY


def test_a_slack_channel_that_cannot_be_found_does_not_stop_the_import(acme, web):
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.slack",
        name="Slack",
        server="https://acme.slack.com",
        auth_id="T9TK3CUKW",
        auth_secret=TOKEN,
    )
    for name in ("general", "random"):
        Channel.objects.create(
            source=source, name=name, origin_id=name.upper(), last_import=YESTERDAY
        )
    no_more = {"next_cursor": ""}
    web.responses[("GET", "https://slack.com/api/team.info")] = json_answer(
        {"ok": True, "team": {"domain": "acme"}}
    )
    web.responses[("GET", "https://slack.com/api/conversations.list")] = json_answer(
        {"ok": True, "channels": [], "response_metadata": no_more}
    )
    web.responses[("GET", "https://slack.com/api/users.list")] = json_answer(
        {"ok": True, "members": [], "response_metadata": no_more}
    )
    web.responses[("GET", "https://slack.com/api/conversations.history")] = (
        json_answer({"ok": False, "error": "channel_not_found"})
    )

    SlackImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_UNKNOWN
    histories = [r for r in web.requests if "conversations.history" in r.url]
    assert len(histories) == 2
    assert [c.import_failed_attempts for c in source.channel_set.all()] == [1, 1]


def test_a_slack_import_stops_when_slack_says_the_token_was_revoked(acme, web):
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.slack",
        name="Slack",
        server="https://acme.slack.com",
        auth_id="T9TK3CUKW",
        auth_secret=TOKEN,
    )
    for name in ("general", "random"):
        Channel.objects.create(
            source=source, name=name, origin_id=name.upper(), last_import=YESTERDAY
        )
    revoked = json_answer({"ok": False, "error": "token_revoked"})
    web.responses[("GET", "https://slack.com/api/team.info")] = revoked

    with pytest.raises(AuthenticationFailed):
        SlackImporter(source).run()

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert all(
        channel.last_import == YESTERDAY and channel.import_failed_attempts == 0
        for channel in source.channel_set.all()
    )


def test_an_import_that_cannot_renew_its_sign_in_marks_the_source(acme, web):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.reddit",
        name="Reddit",
        server="https://www.reddit.com",
        auth_secret=TOKEN,
    )
    Channel.objects.create(source=source, name="acme", origin_id="/r/acme/")

    call_command("import", "reddit", source_id=source.pk)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "Savannah has no renewable sign-in for this source"
    assert web.requests == []


def auth_page(community):
    return reverse("source_auth", kwargs={"community_id": community.pk})


def test_the_sign_in_page_lists_each_source_with_its_status(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(
        auth_status=Source.AUTH_FAILING,
        auth_checked=YESTERDAY,
        auth_error="The service refused the sign-in (HTTP 401)",
    )
    Source.objects.create(
        community=acme.community,
        connector="corm.plugins.rss",
        name="News feed",
        server=FEED_URL,
    )

    response = owner_client.get(auth_page(acme.community))

    assert response.status_code == 200
    page = response.content.decode()
    assert "github" in page
    assert "News feed" in page
    assert "The service refused the sign-in (HTTP 401)" in page
    assert "Failing" in page
    assert "Not needed" in page
    assert TOKEN not in page


def test_the_sign_in_page_needs_a_signed_in_manager(client, acme):
    response = client.get(auth_page(acme.community))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


def test_check_now_checks_the_source_and_reports_back(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "acme"}
    )

    response = owner_client.post(
        auth_page(acme.community), {"check_source": source.pk}, follow=True
    )

    assert response.redirect_chain[-1][0] == auth_page(acme.community)
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert "working" in response.content.decode()


def test_check_now_runs_at_most_once_a_minute_for_a_source(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "acme"}
    )
    owner_client.post(auth_page(acme.community), {"check_source": source.pk})

    response = owner_client.post(
        auth_page(acme.community), {"check_source": source.pk}, follow=True
    )

    assert response.status_code == 200
    assert len(web.requests) == 1
    assert "less than a minute ago" in response.content.decode()


def test_check_now_for_an_unknown_source_is_not_found(owner_client, acme):
    missing = Source.objects.order_by("-pk").first().pk + 1000

    for value in (missing, "not-a-number"):
        response = owner_client.post(auth_page(acme.community), {"check_source": value})
        assert response.status_code == 404


def test_check_now_needs_the_page_form_token(acme):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(acme.owner)

    response = client.post(auth_page(acme.community), {"check_source": acme.source.pk})

    assert response.status_code == 403


def test_the_sources_page_links_to_the_sign_in_page(owner_client, acme):
    response = owner_client.get(
        reverse("sources", kwargs={"community_id": acme.community.pk})
    )

    assert auth_page(acme.community) in response.content.decode()


def test_the_sources_page_warns_about_a_failing_sign_in(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    sources_page = reverse("sources", kwargs={"community_id": acme.community.pk})
    assert (
        "can no longer sign in" not in owner_client.get(sources_page).content.decode()
    )

    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_FAILING)
    assert "can no longer sign in" in owner_client.get(sources_page).content.decode()

    Source.objects.filter(pk=source.pk).update(enabled=False)
    assert (
        "can no longer sign in" not in owner_client.get(sources_page).content.decode()
    )


REFUSED = json_answer({"message": "Bad credentials"}, status=401)


def test_an_import_stops_even_when_the_connector_carries_on_after_a_refusal(
    acme, web, monkeypatch
):
    source = github_source(acme.community, "one", "two")
    web.responses[("GET", "https://api.github.com/users/ada")] = REFUSED

    def import_channel(importer, channel, from_date, full_import=False):
        try:
            importer.api_call("https://api.github.com/users/ada")
        except Exception:  # noqa: BLE001, S110 - connector code that carries on regardless
            pass

    monkeypatch.setattr(GithubImporter, "import_channel", import_channel)

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    for channel in source.channel_set.all():
        assert channel.last_import == YESTERDAY
        assert channel.import_failed_attempts == 0


def test_a_refusal_before_the_channels_are_imported_stops_the_import(
    acme, web, monkeypatch
):
    source = github_source(acme.community, "one")
    web.responses[("GET", "https://api.github.com/users/ada")] = REFUSED

    def pre_import(importer, new_only=False, channels=None):
        importer.api_call("https://api.github.com/users/ada")

    monkeypatch.setattr(GithubImporter, "pre_import", pre_import)

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.channel_set.get().last_import == YESTERDAY


def test_an_import_keeps_a_sign_in_status_recorded_while_it_ran(acme, web, monkeypatch):
    source = github_source(acme.community, "one")

    def import_channel(importer, channel, from_date, full_import=False):
        Source.objects.filter(pk=source.pk).update(
            auth_status=Source.AUTH_FAILING, auth_error="Recorded meanwhile"
        )
        raise RuntimeError("Something else went wrong")

    monkeypatch.setattr(GithubImporter, "import_channel", import_channel)

    GithubImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "Recorded meanwhile"
    assert source.import_failed_attempts == 1


def test_updating_member_details_stops_when_the_connector_carries_on_after_a_refusal(
    acme, web, monkeypatch
):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = github_source(acme.community)
    for login in ("ada", "grace"):
        Contact.objects.create(
            member=Member.objects.create(
                community=acme.community, name=login, first_seen=YESTERDAY
            ),
            source=source,
            origin_id=f"github.com/{login}",
            detail=login,
        )
    web.responses[("GET", "https://api.github.com/users/ada")] = REFUSED

    def update_identity(importer, identity):
        try:
            importer.api_call("https://api.github.com/users/ada")
        except Exception:  # noqa: BLE001, S110 - connector code that carries on regardless
            pass

    monkeypatch.setattr(GithubImporter, "update_identity", update_identity)

    call_command("update_member_info", source_id=source.pk)

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING


def test_a_new_source_import_refused_at_sign_in_can_be_retried_as_new(acme, web):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.reddit",
        name="Reddit",
        server="https://www.reddit.com",
        auth_secret=TOKEN,
    )
    Channel.objects.create(source=source, name="acme", origin_id="/r/acme/")

    call_command("import", "reddit", source_id=source.pk, new_only=True)

    source.refresh_from_db()
    assert source.first_import is None
    assert source.auth_status == Source.AUTH_FAILING


def test_check_now_shows_the_source_name_as_text(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(name="<b>x</b>")
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "acme"}
    )

    response = owner_client.post(
        auth_page(acme.community), {"check_source": source.pk}, follow=True
    )

    page = response.content.decode()
    assert "&lt;b&gt;x&lt;/b&gt;" in page
    assert "<b>x</b>" not in page


def test_check_now_runs_again_once_the_minute_has_passed(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "acme"}
    )
    owner_client.post(auth_page(acme.community), {"check_source": source.pk})
    Source.objects.filter(pk=source.pk).update(
        auth_checked=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        - datetime.timedelta(minutes=2)
    )

    owner_client.post(auth_page(acme.community), {"check_source": source.pk})

    assert len(web.requests) == 2


def test_check_now_for_a_source_number_out_of_range_is_not_found(owner_client, acme):
    for value in (2**31, 2**63, -1, 0):
        response = owner_client.post(auth_page(acme.community), {"check_source": value})
        assert response.status_code == 404
