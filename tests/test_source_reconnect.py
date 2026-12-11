import datetime
import urllib.parse

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from corm.models import Source, UserAuthCredentials
from corm.plugins import RECONNECT_SESSION_KEY
from test_source_auth import (
    CONNECTOR_CHECKS,
    SALESFORCE_SERVER,
    TOKEN,
    TOKEN_URLS,
    connected_source,
    json_answer,
)

pytestmark = pytest.mark.django_db

NEW_TOKEN = "test-new-sign-in-token"  # nosec B105


def token_answer(**extra):
    return json_answer({"access_token": NEW_TOKEN, "token_type": "bearer", **extra})


# How each connector's callback receives a new sign-in: where the code is exchanged,
# the answer, and any other request the callback makes.
OAUTH = {
    "corm.plugins.github": {
        "token": ("https://github.com/login/oauth/access_token", token_answer()),
    },
    "corm.plugins.gitlab": {
        "token": ("https://gitlab.com/oauth/token", token_answer()),
    },
    "corm.plugins.meetup": {
        "token": ("https://secure.meetup.com/oauth2/access", token_answer()),
    },
    "corm.plugins.stackexchange": {
        "token": ("https://stackexchange.com/oauth/access_token", token_answer()),
    },
    "corm.plugins.facebook": {
        "token": (
            "https://graph.facebook.com/v17.0/oauth/access_token",
            token_answer(),
        ),
    },
    "corm.plugins.slack": {
        "token": (
            "https://slack.com/api/oauth.v2.access",
            json_answer(
                {
                    "ok": True,
                    "access_token": "xoxb-test-bot-token",
                    "token_type": "bot",
                    "scope": "commands",
                    "authed_user": {
                        "id": "U1234",
                        "access_token": NEW_TOKEN,
                        "token_type": "user",
                    },
                    "team": {"name": "Acme", "id": "T9TK3CUKW"},
                    "is_enterprise_install": False,
                }
            ),
        ),
    },
    "corm.plugins.discord": {
        "token": (
            "https://discord.com/api/oauth2/token",
            token_answer(guild={"id": "81384788765712384", "name": "Acme"}),
        ),
    },
    "corm.plugins.reddit": {
        "token": (
            "https://www.reddit.com/api/v1/access_token",
            token_answer(refresh_token="test-new-refresh"),
        ),
    },
    "corm.plugins.twitter": {
        "token": (
            "https://api.twitter.com/2/oauth2/token",
            token_answer(refresh_token="test-new-refresh"),
        ),
    },
    "corm.plugins.salesforce": {
        "token": (
            "https://login.salesforce.com/services/oauth2/token",
            token_answer(
                id="https://login.salesforce.com/id/00D/005",
                instance_url=SALESFORCE_SERVER,
                refresh_token="test-new-refresh",
            ),
        ),
    },
}


@pytest.fixture(autouse=True)
def client_settings(settings):
    for name in (
        "GITHUB",
        "GITLAB",
        "MEETUP",
        "STACKEXCHANGE",
        "FACEBOOK",
        "SLACK",
        "REDDIT",
        "TWITTER",
        "SALESFORCE",
        "DISCORD",
    ):
        setattr(settings, f"{name}_CLIENT_ID", "savannah-client-id")
        setattr(settings, f"{name}_CLIENT_SECRET", "savannah-client-secret")
    settings.DISCORD_APP_SECRET = "savannah-client-secret"  # nosec B105
    settings.DISCORD_BOT_SECRET = NEW_TOKEN


def auth_page(community):
    return reverse("source_auth", kwargs={"community_id": community.pk})


def expect_new_sign_in(connector, web):
    """Answer the code exchange, and the check that follows, with the new token."""
    token_url, answer = OAUTH[connector]["token"]
    web.responses[("POST", token_url)] = answer
    if connector in TOKEN_URLS:
        web.responses[("POST", TOKEN_URLS[connector])] = OAUTH[connector]["token"][1]
    check = CONNECTOR_CHECKS[connector]
    web.responses[check["request"]] = check["working"]


def sign_in_again(client, approval):
    """Come back from the service's approval page the way the service sends people."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(approval["Location"]).query)
    callback = urllib.parse.urlsplit(query["redirect_uri"][0]).path
    return client.get(
        callback, {"code": "one-time-code", "state": query.get("state", [""])[0]}
    )


def start_reconnect(client, source, **extra):
    started = client.post(
        auth_page(source.community), {"reconnect_source": source.pk, **extra}
    )
    assert started.status_code == 302
    return client.get(started["Location"])


def shown(response):
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


@pytest.mark.parametrize("connector", sorted(OAUTH))
def test_reconnect_updates_the_same_source(owner_client, acme, web, connector):
    source = connected_source(acme.community, connector, web)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_FAILING)
    before = Source.objects.filter(community=acme.community).count()
    expect_new_sign_in(connector, web)

    returned = sign_in_again(owner_client, start_reconnect(owner_client, source))

    assert returned["Location"] == auth_page(acme.community)
    assert Source.objects.filter(community=acme.community).count() == before
    source.refresh_from_db()
    assert source.auth_secret == NEW_TOKEN
    assert source.auth_status == Source.AUTH_OK
    assert "working" in shown(returned)
    assert RECONNECT_SESSION_KEY not in owner_client.session


def test_reconnect_keeps_the_sources_history(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    channel = source.channel_set.create(
        name="one", origin_id="https://github.com/acme/one"
    )
    expect_new_sign_in("corm.plugins.github", web)

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    assert source.channel_set.get() == channel


def test_reconnect_can_enable_a_disabled_source(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(enabled=False)
    expect_new_sign_in("corm.plugins.github", web)

    sign_in_again(owner_client, start_reconnect(owner_client, source, enable="yes"))

    source.refresh_from_db()
    assert source.enabled
    assert source.auth_secret == NEW_TOKEN


def test_reconnect_leaves_a_disabled_source_disabled_unless_asked(
    owner_client, acme, web
):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(enabled=False)
    expect_new_sign_in("corm.plugins.github", web)

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    source.refresh_from_db()
    assert not source.enabled
    assert source.auth_secret == NEW_TOKEN


def test_a_reconnect_left_too_long_is_forgotten(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    expect_new_sign_in("corm.plugins.github", web)
    approval = start_reconnect(owner_client, source)
    session = owner_client.session
    session[RECONNECT_SESSION_KEY]["expires"] = (
        datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
    ).timestamp()
    session.save()

    returned = sign_in_again(owner_client, approval)

    assert returned["Location"] == reverse("github_add")
    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert RECONNECT_SESSION_KEY not in owner_client.session


def test_reconnect_with_a_different_workspace_changes_nothing(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.slack", web)
    Source.objects.filter(pk=source.pk).update(auth_id="T0OTHER")
    expect_new_sign_in("corm.plugins.slack", web)

    returned = sign_in_again(owner_client, start_reconnect(owner_client, source))

    assert returned["Location"] == auth_page(acme.community)
    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert "different" in shown(returned)
    assert not Source.objects.filter(auth_id="T9TK3CUKW").exists()


def test_reconnect_that_the_service_still_refuses_says_so(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    expect_new_sign_in("corm.plugins.github", web)
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"message": "Bad credentials"}, status=401
    )

    returned = sign_in_again(owner_client, start_reconnect(owner_client, source))

    source.refresh_from_db()
    assert source.auth_secret == NEW_TOKEN
    assert source.auth_status == Source.AUTH_FAILING
    assert "refuse" in shown(returned)


def test_only_signed_in_sources_can_be_reconnected(owner_client, acme):
    response = owner_client.post(
        auth_page(acme.community), {"reconnect_source": acme.source.pk}, follow=True
    )

    assert RECONNECT_SESSION_KEY not in owner_client.session
    assert "cannot be reconnected" in response.content.decode()


@pytest.mark.parametrize(
    "connector", ["corm.plugins.github", "corm.plugins.gitlab", "corm.plugins.facebook"]
)
def test_signing_in_again_replaces_the_stored_token(owner_client, acme, web, connector):
    UserAuthCredentials.objects.create(
        user=acme.owner,
        connector=connector,
        server={
            "corm.plugins.github": "https://github.com",
            "corm.plugins.gitlab": "https://gitlab.com",
            "corm.plugins.facebook": "https://facebook.com",
        }[connector],
        auth_secret=TOKEN,
    )
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))
    token_url, answer = OAUTH[connector]["token"]
    web.responses[("POST", token_url)] = answer
    name = connector.rsplit(".", 1)[-1]

    sign_in_again(owner_client, owner_client.get(reverse(f"{name}_auth")))

    assert UserAuthCredentials.objects.get(connector=connector).auth_secret == NEW_TOKEN


def test_the_sign_ins_page_offers_reconnect_for_connected_accounts(
    owner_client, acme, web
):
    source = connected_source(acme.community, "corm.plugins.github", web)

    page = owner_client.get(auth_page(acme.community)).content.decode()

    assert f'name="reconnect_source" value="{source.pk}"' in page


def test_the_failing_banner_offers_reconnect(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_FAILING)

    page = owner_client.get(
        reverse("sources", kwargs={"community_id": acme.community.pk})
    ).content.decode()

    assert f'name="reconnect_source" value="{source.pk}"' in page
    assert f'formaction="{auth_page(acme.community)}"' in page


DISCOURSE = CONNECTOR_CHECKS["corm.plugins.discourse"]
NEW_KEY = "test-new-api-key"  # nosec B105


def key_page(source):
    return reverse(
        "source_key",
        kwargs={"community_id": source.community_id, "source_id": source.pk},
    )


def test_a_new_key_that_works_is_saved(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)
    web.responses[DISCOURSE["request"]] = DISCOURSE["working"]

    response = owner_client.post(key_page(source), {"auth_secret": NEW_KEY})

    assert response["Location"] == auth_page(acme.community)
    (check,) = web.requests
    assert check.headers["Api-Key"] == NEW_KEY
    source.refresh_from_db()
    assert source.auth_secret == NEW_KEY
    assert source.auth_status == Source.AUTH_OK


def test_a_refused_key_is_not_saved(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)
    web.responses[DISCOURSE["request"]] = DISCOURSE["rejected"]

    response = owner_client.post(
        key_page(source), {"auth_secret": NEW_KEY}, follow=True
    )

    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert "refused" in response.content.decode()
    assert NEW_KEY not in response.content.decode()


def test_a_key_that_cannot_be_checked_is_not_saved(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    web.responses[DISCOURSE["request"]] = ("text/html", b"", 502)

    response = owner_client.post(
        key_page(source), {"auth_secret": NEW_KEY}, follow=True
    )

    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert source.auth_status == Source.AUTH_OK
    assert "try again" in response.content.decode()


def test_an_empty_key_is_not_saved(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)

    owner_client.post(key_page(source), {"auth_secret": ""})

    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert web.requests == []


def test_the_key_can_only_be_changed_by_posting_the_form(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)

    assert (
        owner_client.get(key_page(source), {"auth_secret": NEW_KEY}).status_code == 405
    )
    source.refresh_from_db()
    assert source.auth_secret == TOKEN


def test_only_key_sources_take_a_new_key(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)

    response = owner_client.post(key_page(source), {"auth_secret": NEW_KEY})

    assert response.status_code == 404
    source.refresh_from_db()
    assert source.auth_secret == TOKEN


def test_a_new_key_can_be_tried_once_a_minute(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)
    web.responses[DISCOURSE["request"]] = DISCOURSE["rejected"]
    owner_client.post(key_page(source), {"auth_secret": "test-first-try"})
    tried = len(web.requests)

    response = owner_client.post(
        key_page(source), {"auth_secret": NEW_KEY}, follow=True
    )

    assert len(web.requests) == tried
    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert "less than a minute ago" in response.content.decode()


def test_a_new_key_is_kept_out_of_error_reports():
    from frontendv2.views.sources import SourceKey

    assert "key" in SourceKey.try_key.sensitive_variables


def test_the_sign_ins_page_never_shows_a_key(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discourse", web)

    page = owner_client.get(auth_page(acme.community)).content.decode()

    assert key_page(source) in page
    assert 'type="password"' in page
    assert TOKEN not in page
