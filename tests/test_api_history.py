import datetime

import pytest
from django.core.management import call_command

from corm.models import (
    Activity,
    Community,
    Contact,
    Contribution,
    ContributionType,
    Conversation,
    Tag,
)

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
    """Old records sent twice are filed once, in the month they happened."""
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
        "tags": ["speaker"],
    }

    for _ in range(2):
        response = post(client, acme, "/api/v1/conversation/", conversation)
        assert response.status_code == 201
        response = post(client, acme, "/api/v1/contribution/", contribution)
        assert response.status_code == 201

    assert Contact.objects.filter(source=acme.source, origin_id="hamid").count() == 1
    message = Conversation.objects.get(source=acme.source, origin_id="msg-42")
    talk = Contribution.objects.get(source=acme.source, origin_id="talk-7")
    assert message.timestamp == MARCH
    assert talk.timestamp == MARCH
    assert talk.author.first_seen == MARCH
    activity = Activity.objects.get(contribution=talk)
    assert list(activity.tags.values_list("name", flat=True)) == ["speaker"]
    assert list(talk.tags.values_list("name", flat=True)) == ["speaker"]


def test_contributions_sent_by_an_integration_can_be_tagged(client, acme):
    """tag_contributions handles a contribution that arrived through the API."""
    acme.community.status = Community.ACTIVE  # the scheduled commands skip the others
    acme.community.save(update_fields=("status",))
    Tag.objects.create(
        community=acme.community, name="webinar", color="2ca02c", keywords="webinar"
    )
    response = post(
        client,
        acme,
        "/api/v1/contribution/",
        {
            "origin_id": "talk-8",
            "author": "hamid",
            "contribution_type": "Talk",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "title": "Gave the April webinar",
            "tags": ["speaker"],
        },
    )
    assert response.status_code == 201

    call_command("tag_contributions")

    talk = Contribution.objects.get(source=acme.source, origin_id="talk-8")
    assert set(talk.tags.values_list("name", flat=True)) == {"speaker", "webinar"}
    assert set(talk.activity.tags.values_list("name", flat=True)) == {
        "speaker",
        "webinar",
    }


def test_a_contribution_recorded_twice_already_is_updated(client, acme):
    """When two contributions share an origin ID, sending it again updates the first."""
    contribution_type = ContributionType.objects.create(
        community=acme.community, source=acme.source, name="Talk"
    )
    first, _ = (
        Contribution.objects.create(
            community=acme.community,
            source=acme.source,
            channel=acme.channel,
            contribution_type=contribution_type,
            origin_id="talk-9",
            title="Old title",
            author=acme.member,
            timestamp=datetime.datetime(2025, 1, 1),
        )
        for _ in range(2)
    )

    response = post(
        client,
        acme,
        "/api/v1/contribution/",
        {
            "origin_id": "talk-9",
            "author": "hamid",
            "contribution_type": "Talk",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "title": "Gave the March webinar",
        },
    )

    assert response.status_code == 201
    first.refresh_from_db()
    assert first.title == "Gave the March webinar"
    assert first.timestamp == MARCH
    assert Activity.objects.get(contribution=first).long_description == (
        "Gave the March webinar"
    )


def test_a_contribution_takes_over_its_conversations_activity(client, acme):
    """A contribution sent with its conversation shows once in the member's activity."""
    response = post(
        client,
        acme,
        "/api/v1/conversation/",
        {
            "origin_id": "msg-43",
            "speaker": "hamid",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "content": "Here are the slides from the March webinar.",
        },
    )
    assert response.status_code == 201
    response = post(
        client,
        acme,
        "/api/v1/contribution/",
        {
            "origin_id": "talk-10",
            "author": "hamid",
            "contribution_type": "Talk",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "title": "Gave the March webinar",
            "conversation": "msg-43",
        },
    )
    assert response.status_code == 201

    message = Conversation.objects.get(source=acme.source, origin_id="msg-43")
    talk = Contribution.objects.get(source=acme.source, origin_id="talk-10")
    assert talk.conversation == message
    activity = Activity.objects.get(conversation=message)
    assert activity.contribution == talk
    assert Activity.objects.filter(member=talk.author).count() == 1


def test_a_contribution_can_be_sent_again_with_another_conversation(client, acme):
    """Re-sending a contribution with a different conversation moves it there."""
    for origin_id in ("msg-44", "msg-45"):
        response = post(
            client,
            acme,
            "/api/v1/conversation/",
            {
                "origin_id": origin_id,
                "speaker": "hamid",
                "channel": "webinars",
                "timestamp": "2025-03-04T10:00:00Z",
                "content": f"Slides from the March webinar ({origin_id})",
            },
        )
        assert response.status_code == 201
    for origin_id in ("msg-44", "msg-45"):
        response = post(
            client,
            acme,
            "/api/v1/contribution/",
            {
                "origin_id": "talk-11",
                "author": "hamid",
                "contribution_type": "Talk",
                "channel": "webinars",
                "timestamp": "2025-03-04T10:00:00Z",
                "title": "Gave the March webinar",
                "conversation": origin_id,
            },
        )
        assert response.status_code == 201

    talk = Contribution.objects.get(source=acme.source, origin_id="talk-11")
    first = Conversation.objects.get(source=acme.source, origin_id="msg-44")
    second = Conversation.objects.get(source=acme.source, origin_id="msg-45")
    assert first.contribution is None
    assert second.contribution == talk
    activity = Activity.objects.get(contribution=talk)
    assert activity.conversation == second
    first_activity = Activity.objects.get(conversation=first)
    assert first_activity.short_description == "Commented"
    assert first_activity.timestamp == first.timestamp
    assert Activity.objects.filter(member=talk.author).count() == 2


def test_a_contribution_sent_alone_and_then_with_a_conversation(client, acme):
    """A contribution that already has an activity of its own keeps just that one."""
    response = post(
        client,
        acme,
        "/api/v1/conversation/",
        {
            "origin_id": "msg-46",
            "speaker": "hamid",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "content": "Slides from the March webinar",
        },
    )
    assert response.status_code == 201
    contribution = {
        "origin_id": "talk-12",
        "author": "hamid",
        "contribution_type": "Talk",
        "channel": "webinars",
        "timestamp": "2025-03-04T10:00:00Z",
        "title": "Gave the March webinar",
    }
    response = post(client, acme, "/api/v1/contribution/", contribution)
    assert response.status_code == 201

    response = post(
        client,
        acme,
        "/api/v1/contribution/",
        {**contribution, "conversation": "msg-46"},
    )

    assert response.status_code == 201
    talk = Contribution.objects.get(source=acme.source, origin_id="talk-12")
    assert talk.conversation.origin_id == "msg-46"
    assert Activity.objects.filter(contribution=talk).count() == 1


def test_a_conversation_moved_to_another_contribution_leaves_both_an_activity(
    client, acme
):
    """A contribution that loses its conversation keeps its activity."""
    acme.community.status = Community.ACTIVE  # the scheduled commands skip the others
    acme.community.save(update_fields=("status",))
    Tag.objects.create(
        community=acme.community, name="webinar", color="2ca02c", keywords="webinar"
    )
    response = post(
        client,
        acme,
        "/api/v1/conversation/",
        {
            "origin_id": "msg-47",
            "speaker": "hamid",
            "channel": "webinars",
            "timestamp": "2025-03-04T10:00:00Z",
            "content": "Slides and recording from the March webinar",
        },
    )
    assert response.status_code == 201
    for origin_id, title in (("talk-13", "Gave the webinar"), ("talk-14", "Recording")):
        response = post(
            client,
            acme,
            "/api/v1/contribution/",
            {
                "origin_id": origin_id,
                "author": "hamid",
                "contribution_type": "Talk",
                "channel": "webinars",
                "timestamp": "2025-03-04T10:00:00Z",
                "title": title,
                "conversation": "msg-47",
            },
        )
        assert response.status_code == 201

    call_command("tag_contributions")

    for origin_id in ("talk-13", "talk-14"):
        talk = Contribution.objects.get(source=acme.source, origin_id=origin_id)
        assert Activity.objects.filter(contribution=talk).count() == 1
    talk = Contribution.objects.get(source=acme.source, origin_id="talk-13")
    assert list(talk.activity.tags.values_list("name", flat=True)) == ["webinar"]
