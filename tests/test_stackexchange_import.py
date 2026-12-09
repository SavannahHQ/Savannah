import datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from corm.models import Channel, Conversation, Source
from corm.plugins.stackexchange import StackExchangeImporter

pytestmark = pytest.mark.django_db

API = "https://api.stackexchange.com/2.2"
POSTED = int(datetime.datetime(2026, 11, 12, 9, 30).timestamp())


def owner(user_id, name):
    return {
        "user_id": user_id,
        "display_name": name,
        "link": f"https://stackoverflow.com/users/{user_id}/{name.lower()}",
        "profile_image": None,
    }


def comment(comment_id, post_id):
    return {
        "comment_id": comment_id,
        "post_id": post_id,
        "creation_date": POSTED + comment_id,
        "owner": owner(3, "Linus"),
        "body": f"Comment {comment_id}",
        "link": f"https://stackoverflow.com/q/{post_id}#comment{comment_id}",
    }


def test_stackexchange_import_reads_every_page_of_comments(acme, paged_web, settings):
    """A post with more comments than fit on one page has all of them imported."""
    settings.STACKEXCHANGE_CLIENT_KEY = "stackexchange-key"
    question = {
        "question_id": 101,
        "title": "How do I install it?",
        "body": "<p>It fails.</p>",
        "creation_date": POSTED,
        "link": "https://stackoverflow.com/q/101",
        "owner": owner(1, "Ada"),
    }
    paged_web.replies[f"{API}/questions/"] = [
        (200, {}, {"has_more": False, "items": [question]})
    ]
    paged_web.replies[f"{API}/questions/101/answers"] = [
        (200, {}, {"has_more": False, "items": []})
    ]
    paged_web.replies[f"{API}/posts/101/comments"] = [
        (200, {}, {"has_more": True, "items": [comment(1, 101)]}),
        (200, {}, {"has_more": False, "items": [comment(2, 101)]}),
    ]
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.stackexchange",
        name="Stack Overflow",
        auth_id="stackoverflow",
        auth_secret="stackexchange-token",
    )
    channel = Channel.objects.create(source=source, name="acme", origin_id="acme")

    StackExchangeImporter(source).import_channel(
        channel, datetime.datetime(2026, 11, 1)
    )

    comments = Conversation.objects.filter(channel=channel, thread_start__isnull=False)
    assert set(comments.values_list("content", flat=True)) == {"Comment 1", "Comment 2"}
    comment_pages = [
        parse_qs(urlsplit(url).query)["page"]
        for url in paged_web.requests
        if urlsplit(url).path == "/2.2/posts/101/comments"
    ]
    assert comment_pages == [["1"], ["2"]]
