import datetime

import pytest

from django.core.management import call_command

from corm.models import Activity, Community, Contact, Contribution, Conversation, Tag

pytestmark = pytest.mark.django_db

MARCH = datetime.datetime(2025, 3, 4, 10, 0)


def post(client, acme, path, data):
    return client.post(
        path,
        data,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Token {acme.source.api_key}",
    )


def test_an_integration_can_send_its_history_again(client, acme):
    """Sending the same old records twice files them once, in the month they happened."""
    conversation = {
        "origin_id": "msg-42",
        "speaker": "hamid",
        "channel": "webinars",
        "timestamp": "2025-03-04T10:00:00Z",
        "content": "Thanks for the webinar!",
    }
    contribution = {
        "origin_id": "talk-7",
        "author": "hamid",
        "contribution_type": "Talk",
        "channel": "webinars",
        "timestamp": "2025-03-04T10:00:00Z",
        "title": "Gave the March webinar",
    }

    for _ in range(2):
        assert post(client, acme, "/api/v1/conversation/", conversation).status_code == 201
        assert post(client, acme, "/api/v1/contribution/", contribution).status_code == 201

    assert Contact.objects.filter(source=acme.source, origin_id="hamid").count() == 1
    message = Conversation.objects.get(source=acme.source, origin_id="msg-42")
    talk = Contribution.objects.get(source=acme.source, origin_id="talk-7")
    assert message.timestamp == MARCH
    assert talk.timestamp == MARCH
    assert talk.author.first_seen == MARCH
    assert Activity.objects.filter(contribution=talk).count() == 1


def test_contributions_sent_by_an_integration_can_be_tagged(client, acme):
    """tag_contributions handles a contribution that arrived through the API."""
    acme.community.status = Community.ACTIVE  # the scheduled commands skip the others
    acme.community.save(update_fields=("status",))
    Tag.objects.create(
        community=acme.community, name="webinar", color="2ca02c", keywords="webinar"
    )
    response = post(client, acme, "/api/v1/contribution/", {
        "origin_id": "talk-8",
        "author": "hamid",
        "contribution_type": "Talk",
        "channel": "webinars",
        "timestamp": "2025-03-04T10:00:00Z",
        "title": "Gave the April webinar",
    })
    assert response.status_code == 201

    call_command("tag_contributions")

    talk = Contribution.objects.get(source=acme.source, origin_id="talk-8")
    assert list(talk.tags.values_list("name", flat=True)) == ["webinar"]
