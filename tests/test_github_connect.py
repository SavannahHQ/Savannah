import base64
import json
import urllib.parse

import pytest

from django.urls import reverse

from corm.models import UserAuthCredentials

pytestmark = pytest.mark.django_db

MODULE = "corm.plugins.github"


def test_connecting_github_stores_the_token_github_issues(
    owner_client, acme, remote_service, settings, monkeypatch
):
    """The code GitHub sends the owner back with is exchanged for a stored token."""
    settings.GITHUB_CLIENT_ID = "savannah-client-id"
    settings.GITHUB_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    monkeypatch.setattr(f"{MODULE}.TOKEN_URL", f"{remote_service.url}/access_token")
    remote_service.responses[("POST", "/access_token")] = (
        "application/json",
        json.dumps(
            {"access_token": "test-github-token", "token_type": "bearer"}
        ).encode(),
    )
    owner_client.get(reverse("dashboard", kwargs={"community_id": acme.community.pk}))

    approval = owner_client.get(reverse("github_auth"))
    approval_url = urllib.parse.urlsplit(approval["Location"])
    approval_query = urllib.parse.parse_qs(approval_url.query)
    returned = owner_client.get(
        reverse("github_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
    )

    assert approval_url.netloc == "github.com"
    assert approval_query["client_id"] == ["savannah-client-id"]
    assert approval_query["redirect_uri"] == ["http://testserver/github/callback"]
    (exchange,) = remote_service.requests
    scheme, _, client_credentials = exchange.headers["Authorization"].partition(" ")
    assert scheme == "Basic"
    assert (
        base64.b64decode(client_credentials)
        == b"savannah-client-id:savannah-client-secret"
    )
    assert urllib.parse.parse_qs(exchange.body.decode()) == {
        "grant_type": ["authorization_code"],
        "code": ["one-time-code"],
        "redirect_uri": ["http://testserver/github/callback"],
    }
    assert returned["Location"] == reverse("github_add")
    credentials = UserAuthCredentials.objects.get(
        user=acme.owner, connector="corm.plugins.github"
    )
    assert credentials.auth_secret == "test-github-token"
