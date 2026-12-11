import pytest
from django.urls import reverse

from corm.models import Source, UserAuthCredentials
from corm.plugins import find_existing_source
from test_source_auth import CONNECTOR_CHECKS, TOKEN, connected_source

pytestmark = pytest.mark.django_db


def enter_community(client, community):
    client.get(reverse("dashboard", kwargs={"community_id": community.pk}))


def signed_in_as(user, connector, server):
    UserAuthCredentials.objects.create(
        user=user,
        connector=connector,
        server=server,
        auth_id="olivia",
        auth_secret=TOKEN,
    )


@pytest.mark.parametrize("connector", sorted(CONNECTOR_CHECKS))
def test_an_existing_source_is_found_even_when_disabled(acme, web, connector):
    existing = connected_source(acme.community, connector, web)
    Source.objects.filter(pk=existing.pk).update(enabled=False)
    fields = CONNECTOR_CHECKS[connector]["source"]

    same = Source(community=acme.community, connector=connector, **fields)
    other = Source(
        community=acme.community,
        connector=connector,
        **{**fields, "auth_id": "someone-else", "server": "https://other.example.com"},
    )

    assert find_existing_source(same) == existing
    assert find_existing_source(other) is None


def test_a_discourse_forum_is_the_same_whichever_user_connected_it(acme, web):
    existing = connected_source(acme.community, "corm.plugins.discourse", web)

    again = Source(
        community=acme.community,
        connector="corm.plugins.discourse",
        server="https://forum.example.com/",
        auth_id="another-admin",
    )

    assert find_existing_source(again) == existing


def test_another_communitys_source_is_not_an_existing_source(acme, globex, web):
    connected_source(globex.community, "corm.plugins.github", web)

    again = Source(
        community=acme.community,
        connector="corm.plugins.github",
        server="https://github.com",
        auth_id="acme",
    )

    assert find_existing_source(again) is None


def test_adding_a_github_organisation_again_offers_to_reconnect(
    owner_client, acme, web
):
    existing = connected_source(acme.community, "corm.plugins.github", web)
    Source.objects.filter(pk=existing.pk).update(enabled=False)
    signed_in_as(acme.owner, "corm.plugins.github", "https://github.com")
    enter_community(owner_client, acme.community)
    before = Source.objects.count()

    response = owner_client.post(reverse("github_add"), {"auth_id": "acme"})

    assert response.status_code == 200
    assert Source.objects.count() == before
    page = response.content.decode()
    assert "already" in page
    assert f'name="reconnect_source" value="{existing.pk}"' in page
    assert 'name="enable"' in page


def test_adding_a_gitlab_group_again_offers_to_reconnect(owner_client, acme, web):
    existing = connected_source(acme.community, "corm.plugins.gitlab", web)
    signed_in_as(acme.owner, "corm.plugins.gitlab", "https://gitlab.com")
    enter_community(owner_client, acme.community)
    before = Source.objects.count()

    response = owner_client.post(reverse("gitlab_add"), {"auth_id": "acme"})

    assert Source.objects.count() == before
    assert f'name="reconnect_source" value="{existing.pk}"' in response.content.decode()
    assert 'name="enable"' not in response.content.decode()


def test_adding_a_discourse_forum_again_offers_a_new_key(owner_client, acme, web):
    existing = connected_source(acme.community, "corm.plugins.discourse", web)
    enter_community(owner_client, acme.community)
    before = Source.objects.count()

    response = owner_client.post(
        reverse("discourse_auth"),
        {
            "name": "Forum",
            "server": "https://forum.example.com/",
            "auth_id": "system",
            "auth_secret": "test-typed-key",
        },
    )

    assert Source.objects.count() == before
    page = response.content.decode()
    key_url = reverse(
        "source_key",
        kwargs={"community_id": acme.community.pk, "source_id": existing.pk},
    )
    assert key_url in page
    assert "test-typed-key" not in page


def test_adding_a_new_github_organisation_still_works(owner_client, acme, web):
    connected_source(acme.community, "corm.plugins.github", web)
    signed_in_as(acme.owner, "corm.plugins.github", "https://github.com")
    enter_community(owner_client, acme.community)

    response = owner_client.post(reverse("github_add"), {"auth_id": "initech"})

    source = Source.objects.get(connector="corm.plugins.github", auth_id="initech")
    assert response["Location"] == reverse(
        "channels", kwargs={"community_id": acme.community.pk, "source_id": source.pk}
    )


def test_signing_in_to_a_slack_workspace_again_updates_the_existing_source(
    owner_client, acme, settings, web
):
    from test_connector_auth import (
        SLACK_TOKEN_URL,
        SLACK_V2_RESPONSE,
        start_slack_connection,
    )

    existing = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.slack",
        name="Example Workspace",
        auth_id="T9TK3CUKW",
        auth_secret=TOKEN,
        enabled=False,
    )
    web.responses[("POST", SLACK_TOKEN_URL)] = (
        "application/json",
        __import__("json").dumps(SLACK_V2_RESPONSE).encode(),
    )
    web.responses[("GET", "https://slack.com/api/auth.test")] = (
        "application/json",
        b'{"ok": true}',
    )
    _, approval_query = start_slack_connection(owner_client, acme, settings)

    returned = owner_client.get(
        reverse("slack_callback"),
        {"code": "one-time-code", "state": approval_query["state"][0]},
        follow=True,
    )

    (source,) = Source.objects.filter(connector="corm.plugins.slack")
    assert source.pk == existing.pk
    assert source.auth_secret == "xoxp-test-user-token"
    assert not source.enabled
    page = returned.content.decode()
    assert "already connected" in page
    assert f'name="enable_source" value="{existing.pk}"' in page
