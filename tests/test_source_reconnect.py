import datetime
import urllib.parse

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from test_source_auth import (
    CONNECTOR_CHECKS,
    SALESFORCE_SERVER,
    TOKEN,
    TOKEN_URLS,
    connected_source,
    json_answer,
)

from corm.models import Source, UserAuthCredentials
from corm.plugins import RECONNECT_SESSION_KEY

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


# After a reconnect, GitHub and GitLab check one of the source's repositories or
# projects. A source with none yet is checked by its account or group instead.
RECONNECT_CHECKS = {
    "corm.plugins.github": ("GET", "https://api.github.com/users/acme"),
    "corm.plugins.gitlab": ("GET", "https://gitlab.com/api/v4/groups/acme"),
}
TRACKED_CHANNELS = {
    "corm.plugins.github": (
        "https://github.com/acme/one",
        ("GET", "https://api.github.com/repos/acme/one"),
    ),
    "corm.plugins.gitlab": (
        "acme/one",
        ("GET", "https://gitlab.com/api/v4/projects/acme%2Fone"),
    ),
}


def reconnect_check(connector):
    return RECONNECT_CHECKS.get(connector, CONNECTOR_CHECKS[connector]["request"])


def expect_new_sign_in(connector, web):
    """Answer the code exchange, and the check that follows, with the new token."""
    token_url, answer = OAUTH[connector]["token"]
    web.responses[("POST", token_url)] = answer
    if connector in TOKEN_URLS:
        web.responses[("POST", TOKEN_URLS[connector])] = OAUTH[connector]["token"][1]
    web.responses[reconnect_check(connector)] = CONNECTOR_CHECKS[connector]["working"]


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
    web.responses[TRACKED_CHANNELS["corm.plugins.github"][1]] = json_answer(
        {"full_name": "acme/one"}
    )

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


def expire_the_reconnect(client):
    session = client.session
    session[RECONNECT_SESSION_KEY]["expires"] = (
        datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
    ).timestamp()
    session.save()


def test_a_reconnect_left_too_long_changes_nothing(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.github", web)
    expect_new_sign_in("corm.plugins.github", web)
    approval = start_reconnect(owner_client, source)
    expire_the_reconnect(owner_client)

    returned = sign_in_again(owner_client, approval)

    assert returned["Location"] == auth_page(acme.community)
    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert RECONNECT_SESSION_KEY not in owner_client.session
    assert "expired" in shown(returned)


def test_a_discord_reconnect_left_too_long_adds_no_server(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.discord", web)
    Source.objects.filter(pk=source.pk).update(auth_id="999")
    before = Source.objects.count()
    expect_new_sign_in("corm.plugins.discord", web)
    approval = start_reconnect(owner_client, source)
    expire_the_reconnect(owner_client)

    returned = sign_in_again(owner_client, approval)

    assert Source.objects.count() == before
    assert not Source.objects.filter(auth_id="81384788765712384").exists()
    assert returned["Location"] == auth_page(acme.community)
    assert "expired" in shown(returned)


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
    web.responses[RECONNECT_CHECKS["corm.plugins.github"]] = json_answer(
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


@pytest.mark.parametrize("connector", sorted(RECONNECT_CHECKS))
def test_a_reconnect_without_channels_checks_the_account_or_group(
    owner_client, acme, web, connector
):
    source = connected_source(acme.community, connector, web)
    expect_new_sign_in(connector, web)

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    checks = [(r.method, r.url.partition("?")[0]) for r in web.requests]
    assert checks[-1] == RECONNECT_CHECKS[connector]


def test_a_personal_sign_in_that_cannot_see_the_organisation_is_not_working(
    owner_client, acme, web
):
    source = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    expect_new_sign_in("corm.plugins.github", web)
    web.responses[RECONNECT_CHECKS["corm.plugins.github"]] = json_answer(
        {"message": "Not Found"}, status=404
    )

    returned = sign_in_again(owner_client, start_reconnect(owner_client, source))

    source.refresh_from_db()
    assert source.auth_status != Source.AUTH_OK
    assert "working" not in shown(returned)


def test_a_reconnect_names_the_account_it_signed_in_to(owner_client, acme, web):
    source = connected_source(acme.community, "corm.plugins.slack", web)
    expect_new_sign_in("corm.plugins.slack", web)

    returned = sign_in_again(owner_client, start_reconnect(owner_client, source))

    assert "as <b>Acme</b>" in shown(returned)


def add_page(community, connector):
    return reverse(
        "add_source", kwargs={"community_id": community.pk, "connector": connector}
    )


def test_an_abandoned_reconnect_does_not_take_over_the_next_add(
    owner_client, acme, web
):
    source = connected_source(acme.community, "corm.plugins.github", web)
    start_reconnect(owner_client, source)  # and give up on GitHub's page
    token_url, answer = OAUTH["corm.plugins.github"]["token"]
    web.responses[("POST", token_url)] = answer
    web.responses[("GET", "https://api.github.com/user")] = json_answer(
        {"login": "olivia"}
    )

    returned = sign_in_again(
        owner_client, owner_client.get(add_page(acme.community, "corm.plugins.github"))
    )
    owner_client.post(reverse("github_add"), {"auth_id": "initech"})

    assert returned["Location"] == reverse("github_add")
    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    added = Source.objects.get(connector="corm.plugins.github", auth_id="initech")
    assert added.auth_secret == NEW_TOKEN


def test_an_abandoned_reconnect_does_not_stop_adding_another_workspace(
    owner_client, acme, web
):
    source = connected_source(acme.community, "corm.plugins.slack", web)
    Source.objects.filter(pk=source.pk).update(auth_id="T0OTHER")
    start_reconnect(owner_client, source)  # and give up on Slack's page
    token_url, answer = OAUTH["corm.plugins.slack"]["token"]
    web.responses[("POST", token_url)] = answer

    returned = sign_in_again(
        owner_client, owner_client.get(add_page(acme.community, "corm.plugins.slack"))
    )

    source.refresh_from_db()
    assert source.auth_secret == TOKEN
    assert Source.objects.filter(auth_id="T9TK3CUKW").exists()
    assert "different" not in shown(returned)


def test_a_pending_reconnect_is_not_used_by_another_connector(owner_client, acme, web):
    github = connected_source(acme.community, "corm.plugins.github", web)
    start_reconnect(owner_client, github)
    token_url, answer = OAUTH["corm.plugins.slack"]["token"]
    web.responses[("POST", token_url)] = answer

    sign_in_again(
        owner_client, owner_client.get(add_page(acme.community, "corm.plugins.slack"))
    )

    github.refresh_from_db()
    assert github.auth_secret == TOKEN
    assert Source.objects.filter(
        connector="corm.plugins.slack", auth_id="T9TK3CUKW"
    ).exists()


def at_the_source_limit(community):
    """Give a community three enabled sources, the limit of a community without a plan."""
    enabled = community.source_set.filter(enabled=True).exclude(
        connector="corm.plugins.null"
    )
    while enabled.count() < 3:
        Source.objects.create(
            community=community, connector="corm.plugins.rss", name="feed"
        )


def reconnect_and_enable_at_the_limit(client, community, web):
    source = connected_source(community, "corm.plugins.github", web)
    Source.objects.filter(pk=source.pk).update(enabled=False)
    at_the_source_limit(community)
    expect_new_sign_in("corm.plugins.github", web)
    returned = sign_in_again(client, start_reconnect(client, source, enable="yes"))
    source.refresh_from_db()
    return source, returned


@pytest.mark.billing_on
def test_reconnect_and_enable_at_the_plan_limit_leaves_the_source_disabled(
    globex_client, globex, web
):
    source, returned = reconnect_and_enable_at_the_limit(
        globex_client, globex.community, web
    )

    assert source.auth_secret == NEW_TOKEN
    assert not source.enabled
    assert "left disabled" in shown(returned)


@pytest.mark.billing_off
def test_reconnect_and_enable_without_billing_enables_the_source(
    globex_client, globex, web
):
    source, _ = reconnect_and_enable_at_the_limit(globex_client, globex.community, web)

    assert source.auth_secret == NEW_TOKEN
    assert source.enabled


@pytest.mark.parametrize("connector", sorted(TRACKED_CHANNELS))
def test_a_reconnect_checks_a_tracked_repository_or_project(
    owner_client, acme, web, connector
):
    source = connected_source(acme.community, connector, web)
    origin_id, check = TRACKED_CHANNELS[connector]
    source.channel_set.create(name="one", origin_id=origin_id)
    expect_new_sign_in(connector, web)
    web.responses[check] = json_answer({"id": 1})

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    checks = [(r.method, r.url.partition("?")[0]) for r in web.requests]
    assert checks[-1] == check
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK


LIMITED_SIGN_INS = ["discord", "gitlab", "reddit", "stackexchange"]


@pytest.mark.billing_on
@pytest.mark.parametrize("name", LIMITED_SIGN_INS)
def test_at_the_plan_limit_a_reconnect_marker_alone_does_not_start_a_sign_in(
    globex_client, globex, web, name
):
    source = connected_source(globex.community, f"corm.plugins.{name}", web)
    at_the_source_limit(globex.community)
    globex_client.get(
        reverse("dashboard", kwargs={"community_id": globex.community.pk})
    )

    response = globex_client.get(reverse(f"{name}_auth"), {"reconnect": source.pk})

    assert response["Location"] == reverse(
        "sources", kwargs={"community_id": globex.community.pk}
    )
    assert "maximum number of Sources" in shown(response)


@pytest.mark.billing_on
@pytest.mark.parametrize("name", LIMITED_SIGN_INS)
def test_at_the_plan_limit_a_reconnect_for_another_source_does_not_start_a_sign_in(
    globex_client, globex, web, name
):
    connector = f"corm.plugins.{name}"
    source = connected_source(globex.community, connector, web)
    other = connected_source(globex.community, connector, web)
    Source.objects.filter(pk=other.pk).update(auth_id="other")
    at_the_source_limit(globex.community)
    globex_client.post(auth_page(globex.community), {"reconnect_source": other.pk})

    response = globex_client.get(reverse(f"{name}_auth"), {"reconnect": source.pk})

    assert response["Location"] == reverse(
        "sources", kwargs={"community_id": globex.community.pk}
    )
    assert "maximum number of Sources" in shown(response)
