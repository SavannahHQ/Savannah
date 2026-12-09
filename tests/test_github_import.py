import datetime
import time

import pytest

from corm.models import Channel, Contribution, Source
from corm.plugins.github import GithubImporter

pytestmark = pytest.mark.django_db

ISSUES_URL = "https://api.github.com/repos/acme/widgets/issues"
COMMENTS_URL = "https://api.github.com/repos/acme/widgets/issues/7/comments"
USER_URL = "https://api.github.com/users/linus"

PULL_REQUEST = {
    "url": "https://api.github.com/repos/acme/widgets/issues/7",
    "html_url": "https://github.com/acme/widgets/pull/7",
    "comments_url": COMMENTS_URL,
    "title": "Fix the installer",
    "body": "This fixes the installer.",
    "created_at": "2026-11-12T09:30:00Z",
    "comments": 0,
    "user": {"login": "linus"},
    "pull_request": {"url": "https://api.github.com/repos/acme/widgets/pulls/7"},
}


def test_github_import_waits_for_the_rate_limit_to_reset(acme, paged_web, monkeypatch):
    """A long backfill that uses up GitHub's hourly allowance carries on after the reset."""
    waits = []
    monkeypatch.setattr("corm.plugins.github.sleep", waits.append, raising=False)
    reset = int(time.time()) + 120
    paged_web.replies[ISSUES_URL] = [
        (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)},
         {"message": "API rate limit exceeded"}),
        (200, {}, [PULL_REQUEST]),
    ]
    paged_web.replies[COMMENTS_URL] = [(200, {}, [])]
    paged_web.replies[USER_URL] = [
        (200, {}, {"name": "Linus", "email": None, "avatar_url": None, "company": None})
    ]
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.github",
        name="acme",
        auth_id="acme",
        auth_secret="github-token",
    )
    channel = Channel.objects.create(
        source=source, name="widgets", origin_id="https://github.com/acme/widgets"
    )

    GithubImporter(source).import_channel(
        channel, datetime.datetime.utcnow() - datetime.timedelta(days=365)
    )

    assert len(waits) == 1 and 100 <= waits[0] <= 130
    pull_request = Contribution.objects.get(channel=channel)
    assert pull_request.title == "Fix the installer"
    assert pull_request.author.name == "Linus"
