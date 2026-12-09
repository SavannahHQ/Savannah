"""Pull request reviews imported from GitHub become Code Review contributions."""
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
        "user": user(login, kind),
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
    first, so pages of a listing can differ) and a third item adds response headers.
    """
    service = types.SimpleNamespace(responses={}, requests=[], unexpected=[])

    def send(adapter, request, **kwargs):
        service.requests.append(request)
        response = service.responses.get(
            (request.method, request.url)
        ) or service.responses.get((request.method, request.url.partition("?")[0]))
        if response is None:
            service.unexpected.append(f"{request.method} {request.url}")
            raise AssertionError(f"Unexpected request: {request.method} {request.url}")
        content_type, body, *extra = response
        raw = HTTPResponse(
            body=io.BytesIO(body),
            headers={
                **(extra[0] if extra else {}),
                "Content-Type": content_type,
                "Content-Length": str(len(body)),
            },
            status=200,
            preload_content=False,
        )
        return adapter.build_response(request, raw)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    yield service
    assert not service.unexpected, f"Unexpected requests: {service.unexpected}"


@pytest.fixture
def github(acme, web):
    """A GitHub source with one repository, and GitHub answering for its people."""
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
    for login in ("ada", "grace", "alan", "dependabot%5Bbot%5D"):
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


def test_each_submitted_review_is_credited_to_its_reviewer(github, web):
    github.tag = Tag.objects.create(community=github.source.community, name="widgets")
    github.save()
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(2)),
            review(2, "alan", "CHANGES_REQUESTED", ago(2)),
            review(3, "dependabot[bot]", "COMMENTED", ago(2), kind="Bot"),
            review(4, "alan", "DISMISSED", ago(2)),
        ]
    )

    GithubImporter(github.source).run()

    github.refresh_from_db()
    assert github.import_failed_message is None
    assert reviewers(github) == ["alan", "alan", "dependabot[bot]", "grace"]
    approval = code_reviews(github).get(author__name="grace")
    assert approval.origin_id == f"{PR_URL}#pullrequestreview-1"
    assert approval.location == f"{PR_URL}#pullrequestreview-1"
    assert approval.title == "Reviewed: Add <b>widgets</b> & gadgets"
    assert approval.timestamp == ago(2)
    assert approval.source == github.source
    assert approval.contribution_type.source == github.source
    assert approval.activity.member == approval.author
    assert list(approval.tags.values_list("name", flat=True)) == ["widgets"]
    assert list(approval.activity.tags.values_list("name", flat=True)) == ["widgets"]
    pull = Contribution.objects.get(channel=github, contribution_type__name="Pull Request")
    assert pull.author.name == "ada"
    assert set(
        Participant.objects.filter(conversation=pull.conversation).values_list(
            "member__name", flat=True
        )
    ) == {"ada", "grace", "alan", "dependabot[bot]"}


def test_reviews_not_yet_submitted_are_not_credited(github, web):
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "PENDING", None)])

    GithubImporter(github.source).run()

    assert not code_reviews(github).exists()


def test_authors_reviewing_their_own_pull_request_are_not_credited(github, web):
    web.responses[reviews_page(1)] = as_json(
        [review(1, "ada", "COMMENTED", ago(2)), review(2, "ADA", "COMMENTED", ago(2))]
    )

    GithubImporter(github.source).run()

    assert not code_reviews(github).exists()


def test_importing_again_does_not_duplicate_reviews(github, web, monkeypatch):
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(2))])

    GithubImporter(github.source).run()
    importer = GithubImporter(github.source)
    importer.full_import = True
    importer.run()

    assert reviewers(github) == ["grace"]


def test_every_page_of_reviews_is_read(github, web):
    web.responses[reviews_page(1)] = (
        *as_json([review(1, "grace", "APPROVED", ago(2))]),
        {"Link": f'<{REVIEWS_URL}?per_page=100&page=2>; rel="next"'},
    )
    web.responses[reviews_page(2)] = as_json([review(2, "alan", "APPROVED", ago(2))])

    GithubImporter(github.source).run()

    assert reviewers(github) == ["alan", "grace"]


def test_incremental_import_skips_reviews_from_before_the_last_import(github, web):
    github.first_import = ago(30)
    github.last_import = ago(2)
    github.save()
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(5)),
            review(2, "alan", "APPROVED", ago(1)),
        ]
    )

    GithubImporter(github.source).run()

    assert reviewers(github) == ["alan"]
    (issues_request,) = [r for r in web.requests if r.url.startswith(f"{ISSUES_URL}?")]
    assert f"since={ago(2).strftime(STAMP)}" in issues_request.url


def test_full_import_backfills_reviews_older_than_the_import_window(
    github, web, monkeypatch
):
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    github.first_import = ago(30)
    github.last_import = ago(2)
    github.save()
    web.responses[reviews_page(1)] = as_json(
        [
            review(1, "grace", "APPROVED", ago(400)),
            review(2, "alan", "APPROVED", ago(1)),
        ]
    )

    importer = GithubImporter(github.source)
    importer.full_import = True
    importer.run()

    assert reviewers(github) == ["alan", "grace"]
    assert code_reviews(github).get(author__name="grace").timestamp == ago(400)


def test_issues_that_are_not_pull_requests_have_no_reviews_to_fetch(github, web):
    issue = pull_request()
    del issue["pull_request"]
    web.responses[("GET", ISSUES_URL)] = as_json([issue])

    GithubImporter(github.source).run()

    assert not code_reviews(github).exists()
    assert not [r for r in web.requests if "/reviews" in r.url]


def test_a_long_pull_request_title_fits_the_review_title(github, web):
    web.responses[("GET", ISSUES_URL)] = as_json([pull_request(title="x" * 300)])
    web.responses[reviews_page(1)] = as_json([review(1, "grace", "APPROVED", ago(2))])

    GithubImporter(github.source).run()

    title = code_reviews(github).get().title
    assert title.startswith("Reviewed: xxx")
    assert len(title) == 255
