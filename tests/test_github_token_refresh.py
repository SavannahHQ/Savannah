import datetime
import json
import logging
import threading
import urllib.parse

import pytest
import requests
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.db import connection
from django.urls import reverse
from notifications.models import Notification
from test_source_auth import YESTERDAY, json_answer
from test_source_reconnect import sign_in_again, start_reconnect

from corm.models import (
    Channel,
    Community,
    Contact,
    Member,
    Source,
    UserAuthCredentials,
)
from corm.plugins import (
    CHECK_INCONCLUSIVE,
    AuthCheckInconclusive,
    AuthenticationFailed,
    check_source_auth,
    github,
)
from corm.plugins.github import GithubImporter

pytestmark = pytest.mark.django_db

CONNECTOR = "corm.plugins.github"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"
ISSUES_URL = "https://api.github.com/repos/acme/one/issues"
OLD_TOKEN = "test-old-access-token"  # nosec B105
OLD_REFRESH = "test-old-refresh-token"  # nosec B105
NEW_TOKEN = "test-new-access-token"  # nosec B105
NEW_REFRESH = "test-new-refresh-token"  # nosec B105
CLIENT_ID = "savannah-client-id"
CLIENT_SECRET = "savannah-client-secret"  # nosec B105
SECRETS = (OLD_TOKEN, OLD_REFRESH, NEW_TOKEN, NEW_REFRESH, CLIENT_SECRET)

REFUSED = json_answer({"message": "Bad credentials"}, status=401)
NO_ISSUES = json_answer([])


def now():
    return datetime.datetime.utcnow()


def renewed():
    """GitHub's answer to a refresh, for an app with token expiration on."""
    return json_answer(
        {
            "access_token": NEW_TOKEN,
            "expires_in": 28800,
            "refresh_token": NEW_REFRESH,
            "refresh_token_expires_in": 15897600,
            "scope": "",
            "token_type": "bearer",
        }
    )


@pytest.fixture
def github_app(settings):
    settings.GITHUB_CLIENT_ID = CLIENT_ID
    settings.GITHUB_CLIENT_SECRET = CLIENT_SECRET


def expiring_source(community, expires, *repos, refresh=OLD_REFRESH):
    source = Source.objects.create(
        community=community,
        connector=CONNECTOR,
        name="GitHub",
        server="https://github.com",
        auth_id="acme",
        auth_secret=OLD_TOKEN,
        auth_refresh=refresh,
        auth_expires=expires,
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


def stored_credential(user, secret=OLD_TOKEN, refresh=OLD_REFRESH):
    return UserAuthCredentials.objects.create(
        user=user,
        connector=CONNECTOR,
        server="https://github.com",
        auth_id="olivia",
        auth_secret=secret,
        auth_refresh=refresh,
    )


def answer_by_token(monkeypatch, web, url, answers):
    """Answer url according to the token the request was sent with."""
    send = requests.adapters.HTTPAdapter.send

    def by_token(adapter, request, **kwargs):
        if request.url.partition("?")[0] == url:
            token = request.headers["Authorization"].partition(" ")[2]
            web.responses[("GET", url)] = answers[token]
        return send(adapter, request, **kwargs)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", by_token)


def sent(web):
    return [
        (
            request.method,
            request.url.partition("?")[0],
            request.headers.get("Authorization"),
        )
        for request in web.requests
    ]


def token_requests(web):
    return [request for request in web.requests if request.url == TOKEN_URL]


def assert_eight_hours_from_now(when):
    assert now() + datetime.timedelta(hours=7, minutes=59) < when
    assert when < now() + datetime.timedelta(hours=8, minutes=1)


# Signing in


def sign_in(client, acme, remote_service, monkeypatch, answer):
    monkeypatch.setattr(f"{github.__name__}.TOKEN_URL", f"{remote_service.url}/token")
    remote_service.responses[("POST", "/token")] = (
        "application/json",
        json.dumps(answer).encode(),
    )
    client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))
    approval = client.get(reverse("github_auth"))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(approval["Location"]).query)
    return client.get(
        reverse("github_callback"),
        {"code": "one-time-code", "state": query["state"][0]},
    )


def test_signing_in_keeps_the_refresh_token_and_when_the_token_expires(
    owner_client, acme, remote_service, github_app, monkeypatch
):
    returned = sign_in(
        owner_client,
        acme,
        remote_service,
        monkeypatch,
        {
            "access_token": NEW_TOKEN,
            "expires_in": 28800,
            "refresh_token": NEW_REFRESH,
            "refresh_token_expires_in": 15897600,
            "scope": "",
            "token_type": "bearer",
        },
    )

    assert returned["Location"] == reverse("github_add")
    credentials = UserAuthCredentials.objects.get(user=acme.owner, connector=CONNECTOR)
    assert credentials.auth_secret == NEW_TOKEN
    assert credentials.auth_refresh == NEW_REFRESH
    assert_eight_hours_from_now(credentials.auth_expires)


def test_signing_in_with_an_app_whose_tokens_do_not_expire_stores_no_refresh_token(
    owner_client, acme, remote_service, github_app, monkeypatch
):
    stored_credential(acme.owner)
    UserAuthCredentials.objects.filter(user=acme.owner).update(auth_expires=now())

    returned = sign_in(
        owner_client,
        acme,
        remote_service,
        monkeypatch,
        {
            "access_token": NEW_TOKEN,
            "scope": "public_repo,read:org",
            "token_type": "bearer",
        },
    )

    assert returned["Location"] == reverse("github_add")
    credentials = UserAuthCredentials.objects.get(user=acme.owner, connector=CONNECTOR)
    assert credentials.auth_secret == NEW_TOKEN
    assert credentials.auth_refresh is None
    assert credentials.auth_expires is None


def test_reconnecting_gives_the_source_the_refresh_token_and_expiry(
    owner_client, acme, web, github_app
):
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    Source.objects.filter(pk=source.pk).update(auth_refresh=None, auth_expires=None)
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", "https://api.github.com/users/acme")] = json_answer(
        {"login": "acme"}
    )

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    source.refresh_from_db()
    assert source.auth_secret == NEW_TOKEN
    assert source.auth_refresh == NEW_REFRESH
    assert_eight_hours_from_now(source.auth_expires)
    assert source.auth_status == Source.AUTH_OK


def test_reconnecting_with_an_app_whose_tokens_do_not_expire_clears_the_old_refresh_token(
    owner_client, acme, web, github_app
):
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = json_answer(
        {"access_token": NEW_TOKEN, "token_type": "bearer"}
    )
    web.responses[("GET", "https://api.github.com/users/acme")] = json_answer(
        {"login": "acme"}
    )

    sign_in_again(owner_client, start_reconnect(owner_client, source))

    source.refresh_from_db()
    assert source.auth_secret == NEW_TOKEN
    assert source.auth_refresh is None
    assert source.auth_expires is None


def test_a_source_added_later_gets_the_refresh_token_and_expiry(
    owner_client, acme, github_app
):
    expires = now() + datetime.timedelta(hours=3)
    credentials = stored_credential(acme.owner)
    UserAuthCredentials.objects.filter(pk=credentials.pk).update(auth_expires=expires)
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    added = owner_client.post(reverse("github_add"), {"auth_id": "acme"})

    source = Source.objects.get(community=acme.community, connector=CONNECTOR)
    assert added["Location"] == reverse(
        "channels", kwargs={"community_id": acme.community.pk, "source_id": source.pk}
    )
    assert source.auth_secret == OLD_TOKEN
    assert source.auth_refresh == OLD_REFRESH
    assert source.auth_expires == expires


def test_adding_a_source_with_an_expired_stored_sign_in_signs_in_again(
    owner_client, acme, github_app, web
):
    credentials = stored_credential(acme.owner)
    UserAuthCredentials.objects.filter(pk=credentials.pk).update(
        auth_expires=now() - datetime.timedelta(minutes=1)
    )
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    added = owner_client.get(reverse("github_add"))

    assert urllib.parse.urlsplit(added["Location"]).netloc == "github.com"
    assert web.requests == []


# Importing


def test_an_import_with_an_expired_token_renews_it_first(
    acme, web, github_app, settings, monkeypatch
):
    settings.AUTH_CHECK_TIMEOUT = 7
    source = expiring_source(
        acme.community, now() - datetime.timedelta(minutes=1), "one"
    )
    credentials = stored_credential(acme.owner)
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", ISSUES_URL)] = NO_ISSUES
    timeouts = []
    send = requests.adapters.HTTPAdapter.send

    def timed(adapter, request, **kwargs):
        timeouts.append((request.url, kwargs.get("timeout")))
        return send(adapter, request, **kwargs)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", timed)

    GithubImporter(source).run()

    assert sent(web) == [
        ("POST", TOKEN_URL, None),
        ("GET", ISSUES_URL, f"token {NEW_TOKEN}"),
    ]
    (renewal,) = token_requests(web)
    assert renewal.headers["Accept"] == "application/json"
    assert urllib.parse.parse_qs(renewal.body) == {
        "client_id": [CLIENT_ID],
        "client_secret": [CLIENT_SECRET],
        "grant_type": ["refresh_token"],
        "refresh_token": [OLD_REFRESH],
    }
    assert (TOKEN_URL, 7) in timeouts
    source.refresh_from_db()
    credentials.refresh_from_db()
    for stored in (source, credentials):
        assert stored.auth_secret == NEW_TOKEN
        assert stored.auth_refresh == NEW_REFRESH
        assert_eight_hours_from_now(stored.auth_expires)
    assert source.auth_status == Source.AUTH_OK


def test_a_token_about_to_expire_is_renewed_before_importing(acme, web, github_app):
    source = expiring_source(
        acme.community, now() + datetime.timedelta(minutes=2), "one"
    )
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", ISSUES_URL)] = NO_ISSUES

    GithubImporter(source).run()

    assert [method for method, _, _ in sent(web)] == ["POST", "GET"]


def test_a_token_with_time_left_is_not_renewed(acme, web, github_app):
    source = expiring_source(acme.community, now() + datetime.timedelta(hours=1), "one")
    web.responses[("GET", ISSUES_URL)] = NO_ISSUES

    GithubImporter(source).run()

    assert sent(web) == [("GET", ISSUES_URL, f"token {OLD_TOKEN}")]
    source.refresh_from_db()
    assert source.auth_secret == OLD_TOKEN


def test_a_refused_token_is_renewed_once_and_the_request_sent_again(
    acme, web, github_app, monkeypatch
):
    source = expiring_source(acme.community, None, "one")
    credentials = stored_credential(acme.owner)
    web.responses[("POST", TOKEN_URL)] = renewed()
    answer_by_token(
        monkeypatch, web, ISSUES_URL, {OLD_TOKEN: REFUSED, NEW_TOKEN: NO_ISSUES}
    )

    GithubImporter(source).run()

    assert sent(web) == [
        ("GET", ISSUES_URL, f"token {OLD_TOKEN}"),
        ("POST", TOKEN_URL, None),
        ("GET", ISSUES_URL, f"token {NEW_TOKEN}"),
    ]
    source.refresh_from_db()
    credentials.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_secret == credentials.auth_secret == NEW_TOKEN
    assert source.auth_refresh == credentials.auth_refresh == NEW_REFRESH


def test_a_token_refused_again_after_renewal_stops_the_import(
    acme, web, github_app, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, None, "one", "two")
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", ISSUES_URL)] = REFUSED
    web.responses[("GET", "https://api.github.com/repos/acme/two/issues")] = REFUSED
    importer = GithubImporter(source)
    importer.verbosity = 3

    with pytest.raises(AuthenticationFailed) as refused:
        importer.run()

    assert [method for method, _, _ in sent(web)] == ["GET", "POST", "GET"]
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert "401" in source.auth_error
    assert all(
        channel.last_import == YESTERDAY and channel.import_failed_attempts == 0
        for channel in source.channel_set.all()
    )
    shown = (
        refused.value.message,
        source.auth_error,
        caplog.text,
        *capsys.readouterr(),
    )
    for secret in SECRETS:
        assert not any(secret in text for text in shown)


def test_a_refused_token_without_a_refresh_token_stops_the_import_as_before(
    acme, web, github_app
):
    source = expiring_source(acme.community, None, "one", refresh=None)
    stored_credential(acme.owner)
    web.responses[("GET", ISSUES_URL)] = REFUSED

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    assert sent(web) == [("GET", ISSUES_URL, f"token {OLD_TOKEN}")]
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_secret == OLD_TOKEN


def test_an_import_whose_renewal_is_refused_marks_the_source_failing(
    acme, web, github_app, caplog, capsys
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(hours=1), "one")
    web.responses[("POST", TOKEN_URL)] = json_answer(
        {
            "error": "bad_refresh_token",
            "error_description": "The refresh token passed is incorrect or expired.",
        }
    )
    importer = GithubImporter(source)
    importer.verbosity = 3

    with pytest.raises(AuthenticationFailed) as refused:
        importer.run()

    assert [method for method, _, _ in sent(web)] == ["POST"]
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "The service would not renew the sign-in"
    assert source.auth_secret == OLD_TOKEN
    assert source.auth_refresh == OLD_REFRESH
    assert source.channel_set.get().last_import == YESTERDAY
    shown = (refused.value.message, caplog.text, *capsys.readouterr())
    for secret in SECRETS:
        assert not any(secret in text for text in shown)
    assert not any("incorrect or expired" in text for text in shown)


def test_an_import_whose_renewal_fails_on_githubs_side_does_not_fail_the_sign_in(
    acme, web, github_app
):
    source = expiring_source(
        acme.community, now() - datetime.timedelta(hours=1), "one", "two"
    )
    Source.objects.filter(pk=source.pk).update(
        auth_status=Source.AUTH_OK, import_failed_attempts=1
    )
    source.refresh_from_db()
    web.responses[("POST", TOKEN_URL)] = json_answer({"message": "oops"}, status=502)

    with pytest.raises(AuthCheckInconclusive):
        GithubImporter(source).run()

    assert len(token_requests(web)) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_secret == OLD_TOKEN
    assert source.import_failed_attempts == 1
    for channel in source.channel_set.all():
        assert channel.import_failed_attempts == 0
        assert channel.import_failed_message is None
        assert channel.last_import == YESTERDAY


def test_an_import_whose_renewal_after_a_refusal_fails_on_githubs_side_stops_quietly(
    acme, web, github_app
):
    source = expiring_source(acme.community, None, "one", "two")
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    source.refresh_from_db()
    web.responses[("GET", ISSUES_URL)] = REFUSED
    web.responses[("POST", TOKEN_URL)] = json_answer({"message": "oops"}, status=503)

    with pytest.raises(AuthCheckInconclusive):
        GithubImporter(source).run()

    assert [method for method, _, _ in sent(web)] == ["GET", "POST"]
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.import_failed_attempts == 0
    for channel in source.channel_set.all():
        assert channel.import_failed_attempts == 0
        assert channel.last_import == YESTERDAY
        assert channel.first_import == YESTERDAY


def test_the_import_command_tries_again_after_a_renewal_that_could_not_finish(
    acme, web, github_app
):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = expiring_source(acme.community, now() - datetime.timedelta(hours=1))
    Channel.objects.create(
        source=source, name="one", origin_id="https://github.com/acme/one"
    )
    web.responses[("POST", TOKEN_URL)] = json_answer({"message": "oops"}, status=502)

    call_command("import", "github", new_only=True)

    source.refresh_from_db()
    assert source.first_import is None
    assert source.import_failed_attempts == 0
    assert source.channel_set.get().import_failed_attempts == 0

    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", ISSUES_URL)] = NO_ISSUES
    call_command("import", "github", new_only=True)

    source.refresh_from_db()
    assert source.first_import is not None
    assert source.auth_secret == NEW_TOKEN


@pytest.mark.parametrize(
    ("answer", "logged"),
    [
        (
            json_answer(
                {
                    "error": "bad_refresh_token",
                    "error_description": "The refresh token passed is incorrect or expired.",
                }
            ),
            "bad_refresh_token",
        ),
        (
            json_answer({"error": "incorrect_client_credentials"}),
            "incorrect_client_credentials",
        ),
        (json_answer({"message": "oops"}, status=502), "502"),
    ],
    ids=["bad_refresh_token", "incorrect_client_credentials", "502"],
)
def test_why_a_renewal_did_not_work_is_logged_without_tokens(
    acme, web, github_app, caplog, answer, logged
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = answer

    check_source_auth(source)

    (warning,) = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == github.__name__
    ]
    assert logged in warning.getMessage()
    assert "incorrect or expired" not in caplog.text
    for secret in SECRETS:
        assert secret not in caplog.text


def test_a_renewal_that_cannot_reach_github_is_logged_without_tokens(
    acme, github_app, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))

    def too_slow(*args, **kwargs):
        raise requests.Timeout(f"timed out sending {OLD_REFRESH}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", too_slow)

    check_source_auth(source)

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == github.__name__
    ]
    assert warnings == [
        f"GitHub could not be reached to renew the sign-in for source {source.pk}: Timeout"
    ]
    for secret in SECRETS:
        assert secret not in caplog.text


def test_importing_new_sources_renews_a_sign_in_they_share_once(acme, web, github_app):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    expired = now() - datetime.timedelta(minutes=1)
    first = expiring_source(acme.community, expired)
    second = expiring_source(acme.community, expired)
    Source.objects.filter(pk=second.pk).update(auth_id="acme-labs")
    for source, owner in ((first, "acme"), (second, "acme-labs")):
        Channel.objects.create(
            source=source, name="one", origin_id=f"https://github.com/{owner}/one"
        )
        web.responses[("GET", f"https://api.github.com/repos/{owner}/one/issues")] = (
            NO_ISSUES
        )
    web.responses[("POST", TOKEN_URL)] = renewed()

    call_command("import", "github", new_only=True)

    assert len(token_requests(web)) == 1
    for source in (first, second):
        source.refresh_from_db()
        assert source.auth_secret == NEW_TOKEN
        assert source.auth_refresh == NEW_REFRESH
        assert source.first_import is not None


# Checking the sign-in


def test_checking_an_expired_sign_in_renews_it(acme, web, github_app):
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    credentials = stored_credential(acme.owner)
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", USER_URL)] = json_answer({"login": "olivia"})

    outcome, reason = check_source_auth(source)

    assert (outcome, reason) == (Source.AUTH_OK, None)
    assert sent(web) == [
        ("POST", TOKEN_URL, None),
        ("GET", USER_URL, f"token {NEW_TOKEN}"),
    ]
    source.refresh_from_db()
    credentials.refresh_from_db()
    assert source.auth_secret == credentials.auth_secret == NEW_TOKEN
    assert source.auth_refresh == credentials.auth_refresh == NEW_REFRESH


def test_checking_a_refused_sign_in_with_a_refresh_token_renews_it_once(
    acme, web, github_app, monkeypatch
):
    source = expiring_source(acme.community, None)
    web.responses[("POST", TOKEN_URL)] = renewed()
    answer_by_token(
        monkeypatch,
        web,
        USER_URL,
        {OLD_TOKEN: REFUSED, NEW_TOKEN: json_answer({"login": "olivia"})},
    )

    assert check_source_auth(source) == (Source.AUTH_OK, None)
    assert [method for method, _, _ in sent(web)] == ["GET", "POST", "GET"]


def test_check_now_renews_an_expired_sign_in(owner_client, acme, web, github_app):
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = renewed()
    web.responses[("GET", USER_URL)] = json_answer({"login": "olivia"})

    checked = owner_client.post(
        reverse("source_auth", kwargs={"community_id": acme.community.pk}),
        {"check_source": source.pk},
    )

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_secret == NEW_TOKEN
    shown = " ".join(str(message) for message in get_messages(checked.wsgi_request))
    for secret in SECRETS:
        assert secret not in shown


@pytest.mark.parametrize("error", ["bad_refresh_token"])
def test_a_refused_renewal_fails_the_check(acme, web, github_app, caplog, error):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = json_answer({"error": error})

    outcome, reason = check_source_auth(source)

    assert outcome == Source.AUTH_FAILING
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == reason == "The service would not renew the sign-in"
    for secret in SECRETS:
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        json_answer({"message": "Server error"}, status=500),
        json_answer({"message": "Unavailable"}, status=503),
        json_answer({"error": "incorrect_client_credentials"}),
        json_answer({"error": "unsupported_grant_type"}),
        json_answer({"error": "unauthorized"}),
        json_answer({"error": "something_new"}),
        json_answer({"token_type": "bearer"}),
        ("text/html", b"<html>Unicorn</html>", 200),
    ],
    ids=[
        "500",
        "503",
        "incorrect_client_credentials",
        "unsupported_grant_type",
        "unauthorized",
        "unknown_error",
        "no_token",
        "not_json",
    ],
)
def test_a_renewal_that_fails_for_another_reason_is_inconclusive(
    acme, web, github_app, caplog, answer
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    source.refresh_from_db()
    web.responses[("POST", TOKEN_URL)] = answer

    outcome, reason = check_source_auth(source)

    assert outcome == CHECK_INCONCLUSIVE
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_error is None
    assert source.auth_secret == OLD_TOKEN
    assert source.auth_refresh == OLD_REFRESH
    for secret in SECRETS:
        assert secret not in reason
        assert secret not in caplog.text


def test_a_renewal_that_times_out_is_inconclusive(
    acme, github_app, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))

    def too_slow(*args, **kwargs):
        raise requests.Timeout(f"timed out sending {OLD_REFRESH}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", too_slow)

    outcome, reason = check_source_auth(source)

    assert outcome == CHECK_INCONCLUSIVE
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_UNKNOWN
    assert source.auth_refresh == OLD_REFRESH
    for secret in SECRETS:
        assert secret not in reason
        assert secret not in caplog.text


# Renewing


def test_a_second_renewal_uses_the_token_another_process_already_renewed(
    acme, web, github_app
):
    expired = now() - datetime.timedelta(minutes=1)
    source = expiring_source(acme.community, expired)
    stale = Source.objects.get(pk=source.pk)
    web.responses[("POST", TOKEN_URL)] = renewed()

    github.refresh_auth(source)
    github.refresh_auth(stale)

    assert len(token_requests(web)) == 1
    assert stale.auth_secret == NEW_TOKEN
    assert stale.auth_refresh == NEW_REFRESH


def test_a_second_renewal_after_a_refusal_uses_the_already_renewed_token(
    acme, web, github_app
):
    source = expiring_source(acme.community, None)
    stale = Source.objects.get(pk=source.pk)
    web.responses[("POST", TOKEN_URL)] = renewed()

    github.refresh_auth(source, refused=True)
    github.refresh_auth(stale, refused=True)

    assert len(token_requests(web)) == 1
    assert stale.auth_secret == NEW_TOKEN


@pytest.mark.django_db(transaction=True)
def test_a_renewal_waits_for_one_already_under_way(acme, web, github_app, monkeypatch):
    source = expiring_source(acme.community, now() - datetime.timedelta(minutes=1))
    web.responses[("POST", TOKEN_URL)] = renewed()
    asking, answer = threading.Event(), threading.Event()
    send = requests.adapters.HTTPAdapter.send

    def slow(adapter, request, **kwargs):
        asking.set()
        answer.wait(10)
        return send(adapter, request, **kwargs)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", slow)
    results = {}

    def renew(name):
        try:
            copy = Source.objects.get(pk=source.pk)
            github.refresh_auth(copy)
            results[name] = copy.auth_secret
        except Exception as e:  # noqa: BLE001 - reported by the assertion below
            results[name] = repr(e)
        finally:
            connection.close()

    first = threading.Thread(target=renew, args=("first",))
    first.start()
    assert asking.wait(10)
    asking.clear()
    second = threading.Thread(target=renew, args=("second",))
    second.start()
    second.join(0.5)
    waited = second.is_alive() and not asking.is_set()
    answer.set()
    first.join(10)
    second.join(10)

    assert waited
    assert results == {"first": NEW_TOKEN, "second": NEW_TOKEN}
    assert len(token_requests(web)) == 1


def test_renewal_updates_every_source_and_credential_sharing_the_sign_in(
    acme, web, github_app
):
    expired = now() - datetime.timedelta(minutes=1)
    source = expiring_source(acme.community, expired)
    other_org = expiring_source(acme.community, expired)
    Source.objects.filter(pk=other_org.pk).update(auth_id="acme-labs")
    credentials = stored_credential(acme.owner)
    unrelated = expiring_source(acme.community, expired, refresh="test-other-refresh")
    web.responses[("POST", TOKEN_URL)] = renewed()

    github.refresh_auth(source)

    for stored in (source, other_org, credentials):
        stored.refresh_from_db()
        assert stored.auth_secret == NEW_TOKEN
        assert stored.auth_refresh == NEW_REFRESH
    unrelated.refresh_from_db()
    assert unrelated.auth_refresh == "test-other-refresh"


def test_renewal_leaves_a_credential_for_another_sign_in_alone(acme, web, github_app):
    source = expiring_source(acme.community, now() - datetime.timedelta(minutes=1))
    credentials = stored_credential(
        acme.owner, secret="test-later-token", refresh="test-later-refresh"
    )
    web.responses[("POST", TOKEN_URL)] = renewed()

    github.refresh_auth(source)

    credentials.refresh_from_db()
    assert credentials.auth_secret == "test-later-token"
    assert credentials.auth_refresh == "test-later-refresh"


def test_renewal_keeps_a_sign_in_status_recorded_meanwhile(acme, web, github_app):
    source = expiring_source(acme.community, now() - datetime.timedelta(minutes=1))
    Source.objects.filter(pk=source.pk).update(
        auth_status=Source.AUTH_FAILING, auth_error="Recorded meanwhile"
    )

    web.responses[("POST", TOKEN_URL)] = renewed()
    github.refresh_auth(source)

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_error == "Recorded meanwhile"


def test_listing_repositories_renews_an_expired_token(
    acme, web, github_app, monkeypatch
):
    source = expiring_source(acme.community, now() - datetime.timedelta(minutes=1))
    repos_url = "https://api.github.com/orgs/acme/repos"
    answer_by_token(monkeypatch, web, repos_url, {NEW_TOKEN: json_answer([])})
    web.responses[("POST", TOKEN_URL)] = renewed()

    assert source.plugin.get_channels(source) == []

    assert sent(web) == [
        ("POST", TOKEN_URL, None),
        ("GET", repos_url, f"token {NEW_TOKEN}"),
    ]


def test_updating_member_details_skips_a_source_whose_renewal_cannot_finish(
    acme, web, github_app
):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = expiring_source(acme.community, now() - datetime.timedelta(minutes=1))
    Source.objects.filter(pk=source.pk).update(auth_status=Source.AUTH_OK)
    for login in ("ada", "grace"):
        Contact.objects.create(
            member=Member.objects.create(
                community=acme.community, name=login, first_seen=YESTERDAY
            ),
            source=source,
            origin_id=f"github.com/{login}",
            detail=login,
        )
    web.responses[("POST", TOKEN_URL)] = json_answer({"message": "Down"}, status=503)

    call_command("update_member_info", source_id=source.pk)

    assert len(token_requests(web)) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_refresh == OLD_REFRESH


def test_an_error_that_is_not_text_is_inconclusive(acme, web, github_app):
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = json_answer({"error": ["x"]})

    outcome, reason = check_source_auth(source)

    assert outcome == CHECK_INCONCLUSIVE
    assert reason == "The service could not renew the sign-in just now"


def test_the_logged_error_code_is_one_short_line(acme, web, github_app, caplog):
    caplog.set_level(logging.WARNING)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = json_answer(
        {"error": "bad\nthing" + "x" * 100}
    )

    check_source_auth(source)

    prefix = f"GitHub would not renew the sign-in for source {source.pk}: "
    (logged,) = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(prefix)
    ]
    assert "\n" not in logged
    assert len(logged) - len(prefix) <= 64


@pytest.mark.parametrize(
    "answer",
    [
        json_answer({"error": "bad_refresh_token"}),
        json_answer({"message": "oops"}, status=503),
    ],
    ids=["refused", "inconclusive"],
)
def test_a_renewal_that_did_not_work_logs_which_source(
    acme, web, github_app, caplog, answer
):
    caplog.set_level(logging.DEBUG)
    source = expiring_source(acme.community, now() - datetime.timedelta(days=1))
    web.responses[("POST", TOKEN_URL)] = answer

    check_source_auth(source)

    assert any(
        record.levelno == logging.WARNING
        and f"source {source.pk}" in record.getMessage()
        for record in caplog.records
    )
    for secret in SECRETS:
        assert secret not in caplog.text


def test_a_new_channel_whose_renewal_cannot_finish_is_left_as_new(
    acme, web, github_app
):
    source = expiring_source(acme.community, None)
    channel = Channel.objects.create(
        source=source, name="one", origin_id="https://github.com/acme/one"
    )
    web.responses[("GET", ISSUES_URL)] = REFUSED
    web.responses[("POST", TOKEN_URL)] = json_answer({"message": "oops"}, status=503)

    with pytest.raises(AuthCheckInconclusive):
        GithubImporter(source).run()

    channel.refresh_from_db()
    assert channel.first_import is None
    assert channel.last_import is None
    assert channel.oldest_import is None
    assert not Notification.objects.filter(verb="has been imported into").exists()
