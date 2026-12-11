import datetime
import json
import urllib.parse

import pytest
from django.urls import reverse
from test_source_auth import CONNECTOR_CHECKS, TOKEN, connected_source

from corm.models import (
    Channel,
    Contact,
    Contribution,
    ContributionType,
    Conversation,
    Event,
    EventAttendee,
    Member,
    Source,
    UserAuthCredentials,
)
from corm.plugins import find_existing_source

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


def test_an_organisation_name_matches_whatever_its_case(acme, web):
    existing = connected_source(acme.community, "corm.plugins.github", web)

    again = Source(
        community=acme.community,
        connector="corm.plugins.github",
        server="https://github.com",
        auth_id="ACME",
    )

    assert find_existing_source(again) == existing


def test_an_opaque_id_must_match_exactly(acme, web):
    connected_source(acme.community, "corm.plugins.slack", web)

    again = Source(
        community=acme.community, connector="corm.plugins.slack", auth_id="t9tk3cukw"
    )

    assert find_existing_source(again) is None


def at_the_source_limit(community):
    enabled = community.source_set.filter(enabled=True).exclude(
        connector="corm.plugins.null"
    )
    while enabled.count() < 3:
        Source.objects.create(
            community=community, connector="corm.plugins.rss", name="feed"
        )


DISCOURSE_FORM = {
    "name": "Forum",
    "server": "https://forum.example.com/",
    "auth_id": "system",
    "auth_secret": "test-typed-key",
}


@pytest.mark.billing_on
def test_at_the_plan_limit_adding_an_existing_source_offers_it(
    globex_client, globex, web
):
    existing = connected_source(globex.community, "corm.plugins.discourse", web)
    at_the_source_limit(globex.community)
    enter_community(globex_client, globex.community)

    response = globex_client.post(reverse("discourse_auth"), DISCOURSE_FORM)

    assert response.status_code == 200
    assert (
        reverse(
            "source_key",
            kwargs={"community_id": globex.community.pk, "source_id": existing.pk},
        )
        in response.content.decode()
    )


@pytest.mark.billing_on
def test_at_the_plan_limit_a_new_source_is_still_refused(globex_client, globex):
    at_the_source_limit(globex.community)
    enter_community(globex_client, globex.community)
    before = Source.objects.count()

    response = globex_client.post(reverse("discourse_auth"), DISCOURSE_FORM)

    assert response.status_code == 302
    assert Source.objects.count() == before


def test_signing_in_to_salesforce_again_follows_a_new_instance_address(
    owner_client, acme, settings, web
):
    from test_source_auth import SALESFORCE_SERVER

    existing = connected_source(acme.community, "corm.plugins.salesforce", web)
    Source.objects.filter(pk=existing.pk).update(server="https://old.my.salesforce.com")
    settings.SALESFORCE_CLIENT_ID = "savannah-client-id"
    settings.SALESFORCE_CLIENT_SECRET = "savannah-client-secret"  # nosec B105
    web.responses[("POST", "https://login.salesforce.com/services/oauth2/token")] = (
        "application/json",
        json.dumps(
            {
                "access_token": "test-new-sign-in-token",
                "token_type": "bearer",
                "id": existing.auth_id,
                "instance_url": SALESFORCE_SERVER,
                "refresh_token": "test-new-refresh",
            }
        ).encode(),
    )
    web.responses[("GET", SALESFORCE_SERVER + "/services/oauth2/userinfo")] = (
        "application/json",
        b'{"user_id": "005"}',
    )
    enter_community(owner_client, acme.community)
    approval = owner_client.get(reverse("salesforce_auth"))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(approval["Location"]).query)

    owner_client.get(
        reverse("salesforce_callback"),
        {"code": "one-time-code", "state": query["state"][0]},
    )

    existing.refresh_from_db()
    assert existing.server == SALESFORCE_SERVER
    # The check that follows reached the new address.
    assert existing.auth_status == Source.AUTH_OK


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
        json.dumps(SLACK_V2_RESPONSE).encode(),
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


# Removing a source


def sources_page(community):
    return reverse("sources", kwargs={"community_id": community.pk})


def test_removing_a_source_says_what_would_be_lost(owner_client, acme):
    source = acme.source
    other = Source.objects.create(
        community=acme.community, connector="corm.plugins.null", name="Manual"
    )
    Contact.objects.create(
        member=acme.member, source=other, origin_id="ada-manual", detail="ada"
    )

    response = owner_client.post(
        sources_page(acme.community), {"remove_source": source.pk}
    )

    page = response.content.decode()
    counts = {
        "channel": Channel.objects.filter(source=source).count(),
        "conversation": Conversation.objects.filter(channel__source=source).count(),
        "contribution": Contribution.objects.filter(channel__source=source).count(),
        "identit": Contact.objects.filter(source=source).count(),
    }
    assert counts == {"channel": 1, "conversation": 2, "contribution": 1, "identit": 3}
    assert "1 channel" in page
    assert "2 conversations" in page
    assert "1 contribution" in page
    assert "3 identities" in page
    # Ada has another identity; Grace and Linus would have none left.
    assert "2 members would be left with no identity" in page
    assert page.index('name="disable_source"') < page.index('name="delete_confirm"')
    assert "permanent" in page.lower()


def test_removing_a_source_counts_everything_deleting_it_would_remove(
    owner_client, acme
):
    source = acme.source
    Contribution.objects.create(
        community=acme.community,
        source=source,
        channel=None,
        contribution_type=ContributionType.objects.get(source=source),
        origin_id="pr-2",
        title="A contribution with no channel",
        author=acme.member,
        timestamp=datetime.datetime.utcnow(),
    )

    response = owner_client.post(
        sources_page(acme.community), {"remove_source": source.pk}
    )

    page = response.content.decode()
    assert Contribution.objects.filter(source=source).count() == 2
    assert "2 contributions" in page
    assert Event.objects.filter(source=source).count() == 1
    assert "1 event<" in page
    assert EventAttendee.objects.filter(event__source=source).count() == 1
    assert "1 event attendance" in page


def test_disable_instead_keeps_the_source(owner_client, acme):
    owner_client.post(sources_page(acme.community), {"disable_source": acme.source.pk})

    source = Source.objects.get(pk=acme.source.pk)
    assert not source.enabled


def test_deleting_needs_the_confirmation_to_be_posted(owner_client, acme):
    query = {
        "delete_confirm": "yes",
        "object_id": acme.source.pk,
        "remove_source": acme.source.pk,
    }

    owner_client.get(sources_page(acme.community), query)

    assert Source.objects.filter(pk=acme.source.pk).exists()
    assert Member.objects.filter(community=acme.community).count() == 3


def test_confirming_the_deletion_deletes_the_source(owner_client, acme):
    owner_client.post(
        sources_page(acme.community),
        {"delete_confirm": "yes", "object_id": acme.source.pk},
    )

    assert not Source.objects.filter(pk=acme.source.pk).exists()
