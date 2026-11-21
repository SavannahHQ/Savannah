import json
import urllib.parse

import pytest

from django.urls import reverse

from corm.models import Source, UserAuthCredentials
from corm.plugins import salesforce

pytestmark = pytest.mark.django_db


def test_salesforce_token_is_refreshed_with_the_stored_refresh_token(
    acme, web, settings
):
    """An expired Salesforce token is replaced on the source and the saved credentials."""
    settings.SALESFORCE_CLIENT_ID = "savannah-client-id"
    settings.SALESFORCE_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    server = "https://example.my.salesforce.com"
    web.responses[("POST", f"{server}/services/oauth2/token")] = (
        "application/json",
        json.dumps({"access_token": "test-new-token", "token_type": "Bearer"}).encode(),
    )
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.salesforce",
        name="Salesforce",
        server=server,
        auth_secret="test-expired-token",  # nosec B106
    )
    credentials = UserAuthCredentials.objects.create(
        user=acme.owner,
        connector="corm.plugins.salesforce",
        server=server,
        auth_secret="test-expired-token",  # nosec B106
        auth_refresh="test-refresh-token",
    )

    salesforce.refresh_auth(source)

    (refresh,) = web.requests
    assert urllib.parse.parse_qs(refresh.body) == {
        "grant_type": ["refresh_token"],
        "refresh_token": ["test-refresh-token"],
        "client_id": ["savannah-client-id"],
        "client_secret": ["savannah-client-secret"],
    }
    source.refresh_from_db()
    credentials.refresh_from_db()
    assert source.auth_secret == "test-new-token"
    assert credentials.auth_secret == "test-new-token"


def test_connecting_meetup_sends_the_client_credentials_in_the_form(
    owner_client, acme, remote_service, settings, monkeypatch
):
    """Meetup gets the client id and secret as form fields and its token is stored."""
    settings.MEETUP_CLIENT_ID = "savannah-client-id"
    settings.MEETUP_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    monkeypatch.setattr(
        "corm.plugins.meetup.TOKEN_URL", f"{remote_service.url}/oauth2/access"
    )
    remote_service.responses[("POST", "/oauth2/access")] = (
        "application/json",
        json.dumps(
            {"access_token": "test-meetup-token", "token_type": "bearer"}
        ).encode(),
    )
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    approval = owner_client.get(reverse("meetup_auth"))
    approval_query = urllib.parse.parse_qs(
        urllib.parse.urlsplit(approval["Location"]).query
    )
    returned = owner_client.get(
        reverse("meetup_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )

    (exchange,) = remote_service.requests
    assert "Authorization" not in exchange.headers
    assert urllib.parse.parse_qs(exchange.body.decode()) == {
        "grant_type": ["authorization_code"],
        "client_id": ["savannah-client-id"],
        "client_secret": ["savannah-client-secret"],
        "code": ["one-time-code"],
        "redirect_uri": ["http://testserver/meetup/callback"],
    }
    assert returned["Location"] == reverse("meetup_add")
    credentials = UserAuthCredentials.objects.get(
        user=acme.owner, connector="corm.plugins.meetup"
    )
    assert credentials.auth_secret == "test-meetup-token"
