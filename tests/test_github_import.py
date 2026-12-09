import datetime
import time
import types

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


RATE_LIMITED = (
    403,
    {"X-RateLimit-Remaining": "0"},
    {"message": "API rate limit exceeded"},
)


def rate_limited(reset=None):
    status, headers, body = RATE_LIMITED
    if reset is not None:
        headers = {**headers, "X-RateLimit-Reset": str(reset)}
    return (status, headers, body)


@pytest.fixture
def repository(acme, paged_web, monkeypatch):
    """A GitHub repository channel; `waits` lists every pause the importer takes."""
    waits = []
    monkeypatch.setattr("corm.plugins.github.sleep", waits.append)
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
    return types.SimpleNamespace(channel=channel, waits=waits, web=paged_web)


def import_repository(repository, full_import=False):
    """Import the way run() does: full_import is set for a first import or --full."""
    GithubImporter(repository.channel.source).import_channel(
        repository.channel,
        datetime.datetime.utcnow() - datetime.timedelta(days=365),
        full_import,
    )


def test_github_import_waits_for_the_rate_limit_to_reset(repository):
    """An import that uses up GitHub's hourly allowance carries on after the reset."""
    repository.web.replies[ISSUES_URL] = [
        rate_limited(int(time.time()) + 120),
        (200, {}, [PULL_REQUEST]),
    ]

    import_repository(repository)

    assert len(repository.waits) == 1 and 100 <= repository.waits[0] <= 122
    pull_request = Contribution.objects.get(channel=repository.channel)
    assert pull_request.title == "Fix the installer"
    assert pull_request.author.name == "Linus"


@pytest.mark.parametrize(
    "reset,shortest,longest",
    [
        (None, 60, 61),
        ("soon", 60, 61),
        (-30, 1, 1),
        (7200, 3601, 3601),
    ],
    ids=["no reset time", "unreadable reset time", "reset passed", "reset far off"],
)
def test_a_backfill_waits_as_long_as_the_reset_time_says(
    repository, reset, shortest, longest
):
    """A minute when GitHub gives no usable reset time, and never more than an hour."""
    if isinstance(reset, int):
        reset = int(time.time()) + reset
    repository.web.replies[ISSUES_URL] = [
        rate_limited(reset),
        (200, {}, [PULL_REQUEST]),
    ]

    import_repository(repository, full_import=True)

    assert len(repository.waits) == 1
    assert shortest <= repository.waits[0] <= longest


def test_an_hourly_import_does_not_wait_long_for_the_rate_limit(repository):
    """A regular import gives up rather than hold up the other imports for an hour."""
    repository.web.replies[ISSUES_URL] = [
        rate_limited(int(time.time()) + 3000),
        (200, {}, [PULL_REQUEST]),
    ]

    with pytest.raises(RuntimeError, match="403"):
        import_repository(repository)

    assert repository.waits == []


def test_github_import_retries_only_once_after_waiting(repository):
    """Still refused after the wait, the import fails instead of waiting again."""
    repository.web.replies[ISSUES_URL] = [
        rate_limited(int(time.time()) + 60),
        rate_limited(int(time.time()) + 60),
        (200, {}, [PULL_REQUEST]),
    ]

    with pytest.raises(RuntimeError, match="403"):
        import_repository(repository)

    assert len(repository.waits) == 1
    assert sum(url.startswith(ISSUES_URL) for url in repository.web.requests) == 2


def test_a_first_import_waits_for_the_rate_limit_like_a_backfill(repository):
    """A first import fetches the whole window, so it waits out a long reset."""
    repository.web.replies[ISSUES_URL] = [
        rate_limited(int(time.time()) + 3000),
        (200, {}, [PULL_REQUEST]),
    ]

    GithubImporter(repository.channel.source).run()

    repository.channel.refresh_from_db()
    assert repository.channel.import_failed_message is None
    assert len(repository.waits) == 1 and 2990 <= repository.waits[0] <= 3001
    assert Contribution.objects.filter(channel=repository.channel).count() == 1
