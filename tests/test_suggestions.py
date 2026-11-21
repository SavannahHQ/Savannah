import datetime

import pytest

from django.core.management import call_command

from corm.models import Conversation, SuggestTag

pytestmark = pytest.mark.django_db

TAGGED_TOPICS = [
    "Our kubernetes operator keeps restarting the database pods",
    "The installer fails on Windows when the path has spaces",
    "Translations for the French locale are missing plural forms",
    "Dark mode makes the sidebar links unreadable",
    "Meetup schedules show the wrong time for remote attendees",
    "Exporting members to CSV drops the company column",
    "Password reset emails land in the spam folder",
    "The mobile layout hides the search box",
]
UNTAGGED_QUESTIONS = [
    "Is there a kubernetes chart for the staging cluster?",
    "Which kubernetes version do you test against?",
    "Does the kubernetes deployment support autoscaling?",
]


def test_word_that_keeps_coming_up_is_suggested_as_a_tag(acme):
    """A word that recurs in untagged conversations is offered as a new tag."""
    yesterday = datetime.datetime.utcnow() - datetime.timedelta(days=1)
    for number, content in enumerate(TAGGED_TOPICS + UNTAGGED_QUESTIONS):
        conversation = Conversation.objects.create(
            community=acme.community,
            source=acme.source,
            channel=acme.channel,
            origin_id=f"topic-{number}",
            speaker=acme.member,
            content=content,
            timestamp=yesterday,
        )
        if content in TAGGED_TOPICS:
            conversation.tags.add(acme.tag)

    call_command("make_suggestions", community_id=acme.community.id)

    assert SuggestTag.objects.filter(
        community=acme.community, keyword="kubernetes"
    ).exists()
