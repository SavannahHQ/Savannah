import base64
import json
import urllib.parse

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from corm.models import Source, UserAuthCredentials
from corm.plugins import reddit

pytestmark = pytest.mark.django_db

SLACK_TOKEN_URL = "https://slack.com/api/oauth.v2.access"

# What oauth.v2.access answers when an app asks for the bot scope "commands" and the
# user scopes Savannah reads with, shaped like the example in Slack's documentation.
SLACK_V2_RESPONSE = {
    "ok": True,
    "app_id": "A0KRD7HC3",
    "authed_user": {
        "id": "U1234",
        "scope": "channels:history,channels:read,groups:history,groups:read,"
        "team:read,users:read,users:read.email",
        "access_token": "xoxp-test-user-token",
        "token_type": "user",
    },
    "scope": "commands",
    "token_type": "bot",
    "access_token": "xoxb-test-bot-token",
    "bot_user_id": "U0KRQLJ9H",
    "team": {"name": "Example Workspace", "id": "T9TK3CUKW"},
    "enterprise": None,
    "is_enterprise_install": False,
}


def start_slack_connection(owner_client, acme, settings):
    settings.SLACK_CLIENT_ID = "savannah-client-id"
    settings.SLACK_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))
    approval = owner_client.get(reverse("slack_auth"))
    approval_url = urllib.parse.urlsplit(approval["Location"])
    return approval_url, urllib.parse.parse_qs(approval_url.query)


def test_slack_approval_uses_the_v2_flow_with_user_scopes(owner_client, acme, settings):
    """Slack's v2 approval page is asked for the user scopes Savannah reads with."""
    approval_url, approval_query = start_slack_connection(owner_client, acme, settings)

    assert (approval_url.scheme, approval_url.netloc, approval_url.path) == (
        "https",
        "slack.com",
        "/oauth/v2/authorize",
    )
    assert approval_query["client_id"] == ["savannah-client-id"]
    assert approval_query["redirect_uri"] == ["http://testserver/slack/callback"]
    assert sorted(approval_query["user_scope"][0].split(",")) == [
        "channels:history",
        "channels:read",
        "groups:history",
        "groups:read",
        "team:read",
        "users:read",
        "users:read.email",
    ]
    # The only bot scope is the one message shortcuts need.
    assert approval_query["scope"] == ["commands"]


def test_slack_callback_stores_the_user_token_and_the_workspace(
    owner_client, acme, settings, web
):
    """The code is exchanged at oauth.v2.access and the installing user's token kept."""
    web.responses[("POST", SLACK_TOKEN_URL)] = (
        "application/json",
        json.dumps(SLACK_V2_RESPONSE).encode(),
    )
    _, approval_query = start_slack_connection(owner_client, acme, settings)

    returned = owner_client.get(
        reverse("slack_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )

    (exchange,) = web.requests
    scheme, _, client_credentials = exchange.headers["Authorization"].partition(" ")
    assert scheme == "Basic"
    assert (
        base64.b64decode(client_credentials)
        == b"savannah-client-id:savannah-client-secret"
    )
    assert urllib.parse.parse_qs(exchange.body) == {
        "grant_type": ["authorization_code"],
        "code": ["one-time-code"],
        "redirect_uri": ["http://testserver/slack/callback"],
    }
    source = Source.objects.get(
        community=acme.community, connector="corm.plugins.slack"
    )
    assert source.auth_id == "T9TK3CUKW"
    assert source.name == "Example Workspace"
    assert source.auth_secret == "xoxp-test-user-token"
    assert source.server == "https://slack.com"
    credentials = UserAuthCredentials.objects.get(
        user=acme.owner, connector="corm.plugins.slack"
    )
    assert credentials.auth_id == "U1234"
    assert credentials.auth_secret == "xoxp-test-user-token"
    assert returned["Location"] == reverse(
        "channels", kwargs={"community_id": acme.community.pk, "source_id": source.pk}
    )


def test_slack_callback_updates_a_source_connected_with_the_classic_flow(
    owner_client, acme, settings, web
):
    """Reconnecting a workspace connected before the v2 flow updates the same source."""
    web.responses[("POST", SLACK_TOKEN_URL)] = (
        "application/json",
        json.dumps(SLACK_V2_RESPONSE).encode(),
    )
    existing = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.slack",
        name="Example Workspace",
        auth_id="T9TK3CUKW",
        auth_secret="xoxp-classic-token",  # nosec B106
        server="https://example.slack.com",
    )
    # The updated sign-in is checked straight away.
    web.responses[("GET", "https://slack.com/api/auth.test")] = (
        "application/json",
        b'{"ok": true}',
    )
    _, approval_query = start_slack_connection(owner_client, acme, settings)

    owner_client.get(
        reverse("slack_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )

    (source,) = Source.objects.filter(
        community=acme.community, connector="corm.plugins.slack"
    )
    assert source.pk == existing.pk
    assert source.auth_secret == "xoxp-test-user-token"


def refused_slack_connection(owner_client, acme, settings, web, answer):
    """Return the callback's redirect and messages for an oauth.v2.access answer."""
    web.responses[("POST", SLACK_TOKEN_URL)] = (
        "application/json",
        json.dumps(answer).encode(),
    )
    _, approval_query = start_slack_connection(owner_client, acme, settings)
    returned = owner_client.get(
        reverse("slack_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )
    assert returned["Location"] == reverse(
        "sources", kwargs={"community_id": acme.community.pk}
    )
    assert not Source.objects.filter(connector="corm.plugins.slack").exists()
    assert not UserAuthCredentials.objects.filter(
        connector="corm.plugins.slack"
    ).exists()
    return [str(message) for message in get_messages(returned.wsgi_request)]


def test_slack_callback_refuses_a_rotating_user_token(
    owner_client, acme, settings, web
):
    """Savannah never refreshes a token, so one that expires cannot be used."""
    rotating = {
        **SLACK_V2_RESPONSE,
        "authed_user": {
            **SLACK_V2_RESPONSE["authed_user"],
            "access_token": "xoxe.xoxp-test-user-token",
            "refresh_token": "xoxe-1-test-refresh",
            "expires_in": 43200,
        },
    }

    shown = refused_slack_connection(owner_client, acme, settings, web, rotating)

    assert any("turn off token rotation" in message for message in shown)


def test_slack_callback_refuses_an_organisation_wide_install(
    owner_client, acme, settings, web
):
    """An Enterprise Grid install has no single workspace to make a source of."""
    org_wide = {
        **SLACK_V2_RESPONSE,
        "team": None,
        "enterprise": {"name": "Example Org", "id": "E12345678"},
        "is_enterprise_install": True,
    }

    shown = refused_slack_connection(owner_client, acme, settings, web, org_wide)

    assert any(
        "into a single workspace, not the organisation" in message
        for message in shown
    )


def test_slack_callback_refuses_an_answer_without_a_user_token(
    owner_client, acme, settings, web
):
    """A bot-only answer has no token Savannah can read channels with."""
    bot_only = {**SLACK_V2_RESPONSE, "authed_user": {"id": "U1234"}}

    shown = refused_slack_connection(owner_client, acme, settings, web, bot_only)

    assert any("user token scopes" in message for message in shown)


def test_slack_callback_with_a_rejected_code_connects_nothing(
    owner_client, acme, settings, web
):
    """Slack refusing the code is reported without the secret or the code."""
    shown = refused_slack_connection(
        owner_client,
        acme,
        settings,
        web,
        {"ok": False, "error": "invalid_code"},
    )

    assert shown
    for message in shown:
        assert "savannah-client-secret" not in message
        assert "one-time-code" not in message


REDDIT_UA = "web:org.example.savannah:2.0 (by /u/example-maintainer)"


def test_reddit_token_exchange_sends_the_configured_user_agent(
    owner_client, acme, settings, web
):
    settings.REDDIT_CLIENT_ID = "savannah-client-id"
    settings.REDDIT_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    settings.REDDIT_USER_AGENT = REDDIT_UA
    web.responses[("POST", reddit.TOKEN_URL)] = (
        "application/json",
        json.dumps(
            {
                "access_token": "test-reddit-token",
                "refresh_token": "test-reddit-refresh",
                "token_type": "bearer",
                "scope": "identity read mysubreddits",
            }
        ).encode(),
    )
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))
    approval = owner_client.get(reverse("reddit_auth"))
    approval_query = urllib.parse.parse_qs(
        urllib.parse.urlsplit(approval["Location"]).query
    )

    owner_client.get(
        reverse("reddit_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )

    (exchange,) = web.requests
    assert exchange.headers["User-Agent"] == REDDIT_UA
    assert Source.objects.get(connector="corm.plugins.reddit").auth_secret == (
        "test-reddit-token"
    )


def test_reddit_api_requests_send_the_configured_user_agent(acme, settings, web):
    settings.REDDIT_CLIENT_ID = "savannah-client-id"
    settings.REDDIT_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    settings.REDDIT_USER_AGENT = REDDIT_UA
    web.responses[("POST", reddit.REFRESH_URL)] = (
        "application/json",
        json.dumps({"access_token": "test-new-token", "token_type": "bearer"}).encode(),
    )
    web.responses[("GET", reddit.SUBREDDITS_DEFAULT_URL)] = (
        "application/json",
        json.dumps({"data": {"children": []}}).encode(),
    )
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.reddit",
        name="Reddit",
        server="https://www.reddit.com",
        auth_secret="test-old-token",  # nosec B106
    )
    UserAuthCredentials.objects.create(
        user=acme.owner,
        connector="corm.plugins.reddit",
        server="https://www.reddit.com",
        auth_secret="test-old-token",  # nosec B106
        auth_refresh="test-reddit-refresh",
    )

    reddit.RedditPlugin().get_channels(source)
    importer = reddit.RedditImporter(Source.objects.get(pk=source.pk))

    assert [request.headers["User-Agent"] for request in web.requests] == [
        REDDIT_UA,
        REDDIT_UA,
        REDDIT_UA,
    ]
    assert importer.API_HEADERS["User-Agent"] == REDDIT_UA


@pytest.mark.parametrize("configured", ["unset", None])
def test_reddit_default_user_agent_names_no_person(settings, configured):
    """Without a configured agent, whether the setting is absent or None, a generic one is sent."""
    if configured == "unset":
        if hasattr(settings, "REDDIT_USER_AGENT"):
            del settings.REDDIT_USER_AGENT
    else:
        settings.REDDIT_USER_AGENT = configured

    user_agent = reddit.user_agent()

    assert user_agent.startswith("web:")
    assert "/u/" not in user_agent
