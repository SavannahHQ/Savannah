"""Pull request reviews imported from GitHub become Code Review contributions.

Each person who reviews a pull request is credited once for it, however many
reviews or replies they leave on it.
"""

import datetime
import io
import json
import types

import pytest
import requests
from urllib3.response import HTTPResponse

from corm.models import Channel, Contribution, Participant, Source, Tag
from corm.plugins.github import GithubImporter

pytestmark = pytest.mark.django_db

API = "https://api.github.com"
ISSUES_URL = f"{API}/repos/acme/widgets/issues"
COMMENTS_URL = f"{API}/repos/acme/widgets/issues/7/comments"
REVIEWS_URL = f"{API}/repos/acme/widgets/pulls/7/reviews"
PR_URL = "https://github.com/acme/widgets/pull/7"
NOW = datetime.datetime.utcnow().replace(microsecond=0)
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def ago(days):
    return NOW - datetime.timedelta(days=days)


def as_json(data):
    return ("application/json; charset=utf-8", json.dumps(data).encode())


def user(login, kind="User"):
    return {"login": login, "type": kind}


def review(number, login, state, submitted_at, kind="User"):
    data = {
        "id": number,
        "user": user(login, kind) if login else None,
        "body": "",
        "state": state,
        "html_url": f"{PR_URL}#pullrequestreview-{number}",
        "pull_request_url": f"{API}/repos/acme/widgets/pulls/7",
    }
    if submitted_at is not None:
        data["submitted_at"] = submitted_at.strftime(STAMP)
    return data


def pull_request(author="ada", title="Add <b>widgets</b> & gadgets"):
    return {
        "number": 7,
        "url": f"{API}/repos/acme/widgets/issues/7",
        "html_url": PR_URL,
        "comments_url": COMMENTS_URL,
        "user": user(author),
        "title": title,
        "body": "Adds widgets.",
        "comments": 0,
        "created_at": ago(3).strftime(STAMP),
        "updated_at": ago(1).strftime(STAMP),
        "pull_request": {"url": f"{API}/repos/acme/widgets/pulls/7"},
    }


@pytest.fixture
def web(monkeypatch):
    """GitHub's API, answered here so no request reaches the network.

    Like the suite's `web` fixture, but a key may keep its query string (matched
    first, so pages of a listing can differ), a third item adds response headers,
    and `statuses` maps a key to the status code to answer it with (200 if absent).
    """
    service = types.SimpleNamespace(
        responses={}, statuses={}, requests=[], unexpected=[]
    )

    def send(adapter, request, **kwargs):
        service.requests.append(request)
        key = (request.method, request.url)
        if key not in service.responses:
            key = (request.method, request.url.partition("?")[0])
        if key not in service.responses:
            service.unexpected.append(f"{request.method} {request.url}")
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")
        content_type, body, *extra = service.responses[key]
        raw = HTTPResponse(
            body=io.BytesIO(body),
            headers={
                **(extra[0] if extra else {}),
                "Content-Type": content_type,
                "Content-Length": str(len(body)),
            },
            status=service.statuses.get(key, 200),
            preload_content=False,
        )
        return adapter.build_response(request, raw)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    yield service
    assert not service.unexpected, f"Unexpected requests: {service.unexpected}"


@pytest.fixture
def github(acme, web, monkeypatch):
    """A GitHub source with one repository, and GitHub answering for its people."""
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.github",
        name="acme",
        server="https://github.com",
        auth_id="acme",
        auth_secret="test-github-token",  # nosec B106
    )
    channel = Channel.objects.create(
        source=source, name="widgets", origin_id="https://github.com/acme/widgets"
    )
    for login in ("ada", "grace", "alan"):
        web.responses[("GET", f"{API}/users/{login}")] = as_json(
            {"login": login, "name": None, "email": None, "avatar_url": None}
        )
    web.responses[("GET", ISSUES_URL)] = as_json([pull_request()])
    web.responses[("GET", COMMENTS_URL)] = as_json([])
    return channel


def reviews_page(page):
    return ("GET", f"{REVIEWS_URL}?per_page=100&page={page}")


def code_reviews(channel):
    return Contribution.objects.filter(
        channel=channel, contribution_type__name="Code Review"
    )


def reviewers(channel):
    return sorted(code_reviews(channel).values_list("author__name", flat=True))


def run_import(channel, *, full=False):
    importer = GithubImporter(channel.source)
    importer.full_import = full
    importer.run()
    channel.refresh_from_db()


def make_incremental(channel, since):
    channel.first_import = ago(30)
    channel.last_import = since
    channel.save()


def user_lookups(web, login):
    return [r for r in web.requests if r.url == f"{API}/users/{login}"]


def test_each_reviewer_is_credited_once_for_the_pull_request(github, web):
    github.tag = Tag.objects.create(community=github.source.community, name="widgets")
    github.save()
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(2)),
            review(2, "alan", "CHANGES_REQUESTED", ago(2)),
            review(3, "alan", "DISMISSED", ago(1)),
        ]
    )

    run_import(github)

    assert github.import_failed_message is None
    assert reviewers(github) == ["alan", "grace"]
    approval = code_reviews(github).get(author__name="grace")
    assert approval.origin_id == f"{PR_URL}#review-grace"
    assert approval.location == f"{PR_URL}#pullrequestreview-1"
    assert approval.title == "Reviewed: Add <b>widgets</b> & gadgets"
    assert approval.timestamp == ago(2)
    assert approval.source == github.source
    assert approval.contribution_type.source == github.source
    assert approval.activity.member == approval.author
    assert list(approval.tags.values_list("name", flat=True)) == ["widgets"]
    assert list(approval.activity.tags.values_list("name", flat=True)) == ["widgets"]
    pull = Contribution.objects.get(
        channel=github, contribution_type__name="Pull Request"
    )
    assert pull.author.name == "ada"
    assert set(
        Participant.objects.filter(conversation=pull.conversation).values_list(
            "member__name", flat=True
        )
    ) == {"ada", "grace", "alan"}


def test_replies_in_a_review_thread_do_not_add_reviews(github, web):
    """A review and five replies to it, each a COMMENTED review, count once."""
    web.responses[reviews_page(1)] = as_json(
        [review(1, "grace", "COMMENTED", ago(2))]
        + [review(n, "grace", "COMMENTED", ago(1)) for n in range(2, 7)]
    )

    run_import(github)

    (contribution,) = code_reviews(github)
    assert contribution.author.name == "grace"
    assert contribution.timestamp == ago(2)
    assert contribution.location == f"{PR_URL}#pullrequestreview-1"


def test_the_earliest_review_is_credited_whatever_order_they_arrive_in(github, web):
    web.responses[reviews_page(1)] = as_json(
        [
            review(5, "grace", "APPROVED", ago(1)),
            review(4, "grace", "COMMENTED", ago(2)),
        ]
    )

    run_import(github)

    (contribution,) = code_reviews(github)
    assert contribution.timestamp == ago(2)
    assert contribution.location == f"{PR_URL}#pullrequestreview-4"


def test_a_review_dismissed_since_the_last_import_is_still_one_review(github, web):
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(2))])
    run_import(github)
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "DISMISSED", ago(2))])

    run_import(github, full=True)

    assert reviewers(github) == ["grace"]


@pytest.mark.parametrize("state", ["PENDING", "FOO"])
def test_reviews_that_are_not_submitted_reviews_are_not_credited(github, web, state):
    submitted = None if state == "PENDING" else ago(2)
    web.responses[reviews_page(1)] = as_json([review(1, "grace", state, submitted)])

    run_import(github)

    assert github.import_failed_message is None
    assert not code_reviews(github).exists()


def test_reviews_by_deleted_accounts_are_skipped(github, web):
    web.responses[reviews_page(1)] = as_json([review(1, None, "APPROVED", ago(2))])

    run_import(github)

    assert github.import_failed_message is None
    assert not code_reviews(github).exists()


def test_bots_are_not_credited_with_reviews(github, web):
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "dependabot[bot]", "COMMENTED", ago(2), kind="Bot"),
            review(2, "renovate[bot]", "APPROVED", ago(2)),
            review(3, "copilot", "COMMENTED", ago(2), kind="Bot"),
        ]
    )

    run_import(github)

    assert github.import_failed_message is None
    assert not code_reviews(github).exists()


def test_authors_reviewing_their_own_pull_request_are_not_credited(github, web):
    web.responses[reviews_page(1)] = as_json(
        [review(1, "ada", "COMMENTED", ago(2)), review(2, "ADA", "COMMENTED", ago(2))]
    )

    run_import(github)

    assert not code_reviews(github).exists()


def test_importing_again_does_not_duplicate_reviews(github, web):
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(2))])

    run_import(github)
    run_import(github, full=True)

    assert reviewers(github) == ["grace"]


def test_every_page_of_reviews_is_read(github, web):
    web.responses[reviews_page(1)] = (
        *as_json([review(1, "grace", "APPROVED", ago(1))]),
        {"Link": f'<{REVIEWS_URL}?per_page=100&page=2>; rel="next"'},
    )
    web.responses[reviews_page(2)] = as_json(
        [review(2, "alan", "APPROVED", ago(2)), review(3, "grace", "APPROVED", ago(2))]
    )

    run_import(github)

    assert reviewers(github) == ["alan", "grace"]
    assert code_reviews(github).get(author__name="grace").timestamp == ago(2)


@pytest.mark.parametrize("page", [1, 2])
def test_a_failed_reviews_request_fails_the_channel_import(github, web, page):
    """The next import then starts from the same date, so no review is lost."""
    make_incremental(github, ago(2))
    web.responses[reviews_page(1)] = (
        *as_json([review(1, "grace", "APPROVED", ago(1))]),
        {"Link": f'<{REVIEWS_URL}?per_page=100&page=2>; rel="next"'},
    )
    web.responses[reviews_page(2)] = as_json(
        {"message": "Server Error with secret detail"}
    )
    web.statuses[reviews_page(page)] = 502

    run_import(github)

    assert github.import_failed_message == (
        "Error reading reviews from Github, API returned 502"
    )
    assert github.import_failed_attempts == 1
    assert github.last_import == ago(2)


def test_incremental_import_credits_new_reviewers(github, web):
    make_incremental(github, ago(2))
    web.responses[reviews_page(1)] = as_json([review(1, "alan", "APPROVED", ago(1))])

    run_import(github)

    assert reviewers(github) == ["alan"]
    (issues_request,) = [r for r in web.requests if r.url.startswith(f"{ISSUES_URL}?")]
    assert f"since={ago(2).strftime(STAMP)}" in issues_request.url


def test_incremental_import_leaves_reviewers_already_credited_alone(github, web):
    """A reviewer credited by an earlier import is not looked up again."""
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(5))])
    run_import(github)
    make_incremental(github, ago(2))
    web.requests.clear()
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(5)),
            review(2, "grace", "COMMENTED", ago(1)),
        ]
    )

    run_import(github)

    (contribution,) = code_reviews(github)
    assert contribution.timestamp == ago(5)
    assert not user_lookups(web, "grace")


def test_incremental_import_credits_an_earlier_reviewer_not_yet_credited(github, web):
    """Reviews from before the last import that no import has recorded yet count."""
    make_incremental(github, ago(2))
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(5))])

    run_import(github)

    assert reviewers(github) == ["grace"]
    assert code_reviews(github).get().timestamp == ago(5)


def test_a_renamed_pull_request_renames_its_reviews(github, web):
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(5))])
    run_import(github)
    make_incremental(github, ago(2))
    web.responses[("GET", ISSUES_URL)] = as_json([pull_request(title="Add widgets")])

    run_import(github)

    contribution = code_reviews(github).get()
    assert contribution.title == "Reviewed: Add widgets"
    assert contribution.activity.long_description == "Reviewed: Add widgets"


def test_full_import_backfills_reviews_older_than_the_import_window(github, web):
    make_incremental(github, ago(2))
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(400)),
            review(2, "alan", "APPROVED", ago(1)),
        ]
    )

    run_import(github, full=True)

    assert reviewers(github) == ["alan", "grace"]
    assert code_reviews(github).get(author__name="grace").timestamp == ago(400)


def test_issues_that_are_not_pull_requests_have_no_reviews_to_fetch(github, web):
    issue = pull_request()
    del issue["pull_request"]
    web.responses[("GET", ISSUES_URL)] = as_json([issue])

    run_import(github)

    assert not code_reviews(github).exists()
    assert not [r for r in web.requests if "/reviews" in r.url]


def test_a_long_pull_request_title_fits_the_review_title(github, web):
    web.responses[("GET", ISSUES_URL)] = as_json([pull_request(title="x" * 300)])
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(2))])

    run_import(github)

    title = code_reviews(github).get().title
    assert title.startswith("Reviewed: xxx")
    assert len(title) == 255
