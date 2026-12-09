import base64
import datetime
import json
import re
from urllib.parse import parse_qs, urlparse

from unittest import mock

import pytest

from django.urls import reverse
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter

from corm.models import Channel, Contact, Contribution, ContributionType, Source
from corm.plugins import jira
from corm.plugins.jira import JiraImporter, JiraPlugin

pytestmark = pytest.mark.django_db

SITE = "https://mautic.atlassian.net"
MYSELF = f"{SITE}/rest/api/3/myself"
PROJECTS = f"{SITE}/rest/api/3/project/search"
SEARCH = f"{SITE}/rest/api/3/search/jql"
EMAIL = "admin@mautic.example"
TOKEN = "ATATT-not-a-real-token"  # nosec B105

ALICE = {
    "accountId": "5b10ac8d82e05b22cc7d4ef5",
    "accountType": "atlassian",
    "displayName": "Alice Example",
    "emailAddress": "alice@example.org",
    "avatarUrls": {"48x48": "https://avatar.example.org/alice.png"},
}
# Atlassian hides the address of a user who has chosen to keep it private.
BOB = {
    "accountId": "712020:bob-account",
    "accountType": "atlassian",
    "displayName": "Bob Example",
    "avatarUrls": {"48x48": "https://avatar.example.org/bob.png"},
}
AUTOMATION = {
    "accountId": "557058:automation",
    "accountType": "app",
    "displayName": "Automation for Jira",
}


def as_json(payload, status=200):
    return ("application/json", json.dumps(payload).encode(), status)


def issue(number, assignee, resolved, summary=None, reporter=BOB):
    return {
        "id": str(10000 + number),
        "key": f"MAUT-{number}",
        "self": f"{SITE}/rest/api/3/issue/{10000 + number}",
        "fields": {
            "summary": summary or f"Issue number {number}",
            "assignee": assignee,
            "reporter": reporter,
            "resolutiondate": resolved,
        },
    }


def query_of(request):
    return {name: values[0] for name, values in parse_qs(urlparse(request.url).query).items()}


def searches(web):
    return [query_of(r) for r in web.requests if r.url.startswith(SEARCH)]


def jql_since(jql):
    """The date the JQL asks for completions from."""
    found = re.search(r'resolved >= "(\d{4}-\d\d-\d\d \d\d:\d\d)"', jql)
    return datetime.datetime.strptime(found.group(1), "%Y-%m-%d %H:%M")


def jira_sources():
    return Source.objects.filter(connector="corm.plugins.jira")


@pytest.fixture
def jira_source(acme):
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.jira",
        name="Mautic Jira",
        server=SITE,
        auth_id=EMAIL,
        auth_secret=TOKEN,
    )
    Channel.objects.create(source=source, name="Mautic (MAUT)", origin_id="10001")
    return source


@pytest.fixture
def channel(jira_source):
    return jira_source.channel_set.get()


def add_site(client, community, **fields):
    session = client.session
    session["community"] = community.pk
    session.save()
    data = {"server": SITE, "auth_id": EMAIL, "auth_secret": TOKEN}
    data.update(fields)
    return client.post(reverse("jira_auth"), data)


# Adding a site


def test_owner_connects_a_jira_site(owner_client, acme, web):
    """Credentials Jira accepts become a source of the session's community."""
    web.responses[("GET", MYSELF)] = as_json(ALICE)

    response = add_site(owner_client, acme.community, server="mautic.atlassian.net/jira/")

    source = jira_sources().get()
    assert source.community == acme.community
    assert source.server == SITE
    assert source.auth_id == EMAIL
    assert source.auth_secret == TOKEN
    assert source.name == "mautic.atlassian.net"
    assert response.url == reverse(
        "channels", kwargs={"community_id": acme.community.pk, "source_id": source.pk}
    )
    (sent,) = web.requests
    expected = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
    assert sent.headers["Authorization"] == f"Basic {expected}"


def test_the_api_token_is_hidden_from_error_reports(owner_client, acme, web):
    """The error report filter masks the posted token, as the sign-in form masks the password."""
    web.responses[("GET", MYSELF)] = as_json(ALICE)

    response = add_site(owner_client, acme.community)

    shown = SafeExceptionReporterFilter().get_post_parameters(response.wsgi_request)
    assert shown["auth_secret"] != TOKEN
    assert shown["auth_id"] == EMAIL


def test_an_error_report_from_the_add_form_does_not_contain_the_token(owner_client, acme, monkeypatch):
    """A crash while checking the credentials is reported without the token anywhere in it."""
    answer = mock.Mock(status_code=200)
    answer.json.side_effect = RuntimeError("unexpected")
    monkeypatch.setattr(jira.requests, "get", lambda *args, **kwargs: answer)
    owner_client.raise_request_exception = False

    response = add_site(owner_client, acme.community)

    assert response.status_code == 500
    report = ExceptionReporter(response.wsgi_request, *response.exc_info).get_traceback_html()
    assert "RuntimeError" in report
    assert TOKEN not in report


def test_credentials_jira_rejects_are_a_form_error(owner_client, acme, web):
    """Rejected credentials are reported on the form, the token is not shown, and no source is added."""
    web.responses[("GET", MYSELF)] = (
        "text/html",
        b"<script>alert('jira')</script> Unauthorized",
        401,
    )

    response = add_site(owner_client, acme.community)

    page = response.content.decode()
    assert response.status_code == 200
    assert "HTTP 401" in page
    assert TOKEN not in page
    assert "<script>alert('jira')</script>" not in page
    assert not jira_sources().exists()


@pytest.mark.parametrize(
    "server",
    [
        "http://mautic.atlassian.net",
        "https://jira.example.com",
        "https://atlassian.net.example.com",
        "https://mautic.atlassian.net:8443",
        "https://user@mautic.atlassian.net",
        "https://127.0.0.1",
        "https://mautic.atlassian.net.",
        "https://evil.com\\.atlassian.net",
        "https://a.b.atlassian.net",
        "https://mäutic.atlassian.net",
        "mautic\n.atlassian.net",
    ],
)
def test_only_atlassian_cloud_sites_are_accepted(owner_client, acme, web, server):
    """Anything but an https atlassian.net site is a form error, and nothing is asked of it."""
    response = add_site(owner_client, acme.community, server=server)

    assert response.status_code == 200
    assert "Enter a Jira Cloud site" in response.content.decode()
    assert web.requests == []
    assert not jira_sources().exists()


def test_a_redirect_from_jira_is_not_followed(owner_client, acme, web):
    """A redirect answering the credential check is an error, and its target is not asked."""
    web.responses[("GET", MYSELF)] = (
        "text/html",
        b"",
        302,
        {"Location": "http://169.254.169.254/latest/meta-data/"},
    )

    response = add_site(owner_client, acme.community)

    assert "HTTP 302" in response.content.decode()
    assert len(web.requests) == 1
    assert not jira_sources().exists()


def test_a_rate_limited_credential_check_is_a_form_error(owner_client, acme, web, monkeypatch):
    """When Jira limits the rate while a site is added, the form says so and does not wait."""
    monkeypatch.setattr(jira, "sleep", lambda seconds: pytest.fail("slept"))
    web.responses[("GET", MYSELF)] = ("application/json", b"{}", 429, {"Retry-After": "5"})

    response = add_site(owner_client, acme.community)

    assert "HTTP 429" in response.content.decode()
    assert len(web.requests) == 1
    assert not jira_sources().exists()


def test_a_logged_out_visitor_is_sent_to_log_in(client, acme, web):
    """Posting the form without logging in adds nothing and asks Jira nothing."""
    response = add_site(client, acme.community)

    assert response.status_code == 302
    assert reverse("jira_auth") in response.url
    assert web.requests == []
    assert not jira_sources().exists()


def test_a_site_is_not_added_to_another_tenants_community(globex_client, acme, web):
    """A manager cannot add a source to a community they do not manage."""
    response = add_site(globex_client, acme.community)

    assert response.status_code == 404
    assert web.requests == []
    assert not jira_sources().exists()


@pytest.mark.billing_on
def test_a_site_is_not_added_past_the_source_limit(globex_client, globex, web):
    """At the plan's source limit the form adds no source and asks Jira nothing."""
    for number in range(2):
        Source.objects.create(
            community=globex.community, connector="corm.plugins.rss", name=f"feed-{number}"
        )
    # Sanity check
    assert not globex.community.management.can_add_source()

    response = add_site(globex_client, globex.community)

    assert response.url == reverse("sources", kwargs={"community_id": globex.community.pk})
    assert web.requests == []
    assert not jira_sources().exists()


# Projects


def test_projects_are_listed_as_channels_across_pages(jira_source, web):
    """Every page of projects is listed, each with its description."""
    def projects(request):
        if query_of(request).get("startAt", "0") == "0":
            return as_json(
                {
                    "startAt": 0,
                    "isLast": False,
                    "values": [
                        {
                            "id": "10001",
                            "key": "MAUT",
                            "name": "Mautic",
                            "description": "The Mautic project",
                        }
                    ],
                }
            )
        return as_json(
            {
                "startAt": 1,
                "isLast": True,
                "values": [
                    {"id": "10002", "key": "DOCS", "name": "Documentation", "isPrivate": True}
                ],
            }
        )

    web.responses[("GET", PROJECTS)] = projects

    channels = JiraPlugin().get_channels(jira_source)

    assert [(c["id"], c["name"], c["is_private"]) for c in channels] == [
        ("10001", "Mautic (MAUT)", False),
        ("10002", "Documentation (DOCS)", True),
    ]
    assert channels[0]["topic"] == "The Mautic project"
    assert query_of(web.requests[0])["expand"] == "description"
    assert query_of(web.requests[1])["startAt"] == "1"


def test_the_channels_page_lists_the_projects(owner_client, acme, jira_source, web):
    """Project names are shown on the channels page as text."""
    web.responses[("GET", PROJECTS)] = as_json(
        {"isLast": True, "values": [{"id": "10002", "key": "DOCS", "name": "Docs & <b>Guides</b>"}]}
    )

    response = owner_client.get(
        reverse("channels", kwargs={"community_id": acme.community.pk, "source_id": jira_source.pk})
    )

    page = response.content.decode()
    assert "Docs &amp; &lt;b&gt;Guides&lt;/b&gt; (DOCS)" in page


# Importing completed issues


def test_completed_issues_become_contributions_of_their_assignee(channel, web):
    """Each completed issue is credited to its assignee; unassigned and app-assigned ones are not."""
    web.responses[("GET", SEARCH)] = as_json(
        {
            "isLast": True,
            "issues": [
                issue(1, ALICE, "2026-11-02T10:00:00.000+0100", summary="Fix the <b>form</b>"),
                issue(2, BOB, "2026-11-03T12:30:15.123+0000"),
                issue(3, None, "2026-11-04T09:00:00.000+0000"),
                issue(4, AUTOMATION, "2026-11-04T09:00:00.000+0000"),
            ],
        }
    )
    importer = JiraImporter(channel.source)

    importer.import_channel(channel, datetime.datetime(2026, 11, 1))

    contributions = Contribution.objects.filter(source=channel.source).order_by("timestamp")
    assert [(c.author.name, c.title) for c in contributions] == [
        ("Alice Example", "MAUT-1: Fix the <b>form</b>"),
        ("Bob Example", "MAUT-2: Issue number 2"),
    ]
    first, second = contributions
    assert first.timestamp == datetime.datetime(2026, 11, 2, 9, 0)
    assert first.location == f"{SITE}/browse/MAUT-1"
    assert first.origin_id == f"{SITE}/rest/api/3/issue/10001"
    assert first.channel == channel
    assert first.contribution_type == ContributionType.objects.get(
        source=channel.source, name="Issue Completed"
    )
    assert first.author.email_address == "alice@example.org"
    assert second.author.email_address is None
    assert Contact.objects.get(source=channel.source, origin_id=BOB["accountId"]).member == second.author
    assert second.author.last_seen == datetime.datetime(2026, 11, 3, 12, 30, 15, 123000)

    (query,) = searches(web)
    assert query["jql"].startswith(
        'project = 10001 AND statusCategory = Done AND resolved >= "'
    )
    assert query["jql"].endswith("ORDER BY resolved ASC")
    assert set(query["fields"].split(",")) >= {"summary", "assignee", "resolutiondate"}


def test_results_are_followed_page_by_page(channel, web):
    """The search is followed with nextPageToken until Jira says it is the last page."""
    def search(request):
        token = query_of(request).get("nextPageToken")
        if token is None:
            return as_json(
                {"nextPageToken": "page-2", "issues": [issue(1, ALICE, "2026-11-02T10:00:00.000+0000")]}
            )
        assert token == "page-2"
        return as_json(
            {"isLast": True, "issues": [issue(2, BOB, "2026-11-03T10:00:00.000+0000")]}
        )

    web.responses[("GET", SEARCH)] = search

    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    assert Contribution.objects.filter(source=channel.source).count() == 2
    first, second = searches(web)
    assert "nextPageToken" not in first
    assert second["nextPageToken"] == "page-2"
    assert second["jql"] == first["jql"]


def test_a_repeated_page_token_stops_the_import(channel, web):
    """A search that keeps sending the same token is not followed for ever."""
    web.responses[("GET", SEARCH)] = as_json(
        {"nextPageToken": "same", "issues": [issue(1, ALICE, "2026-11-02T10:00:00.000+0000")]}
    )

    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    assert len(searches(web)) == 2
    assert Contribution.objects.filter(source=channel.source).count() == 1


def test_a_page_without_issues_ends_the_search(channel, web):
    """A page with no issues is the last one followed, even if it carries a token."""
    web.responses[("GET", SEARCH)] = as_json({"nextPageToken": "more", "issues": []})

    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    assert len(searches(web)) == 1


def test_the_number_of_pages_is_capped(channel, web, monkeypatch):
    """A search that never ends is cut off after JIRA_MAX_SEARCH_PAGES pages."""
    monkeypatch.setattr(jira, "JIRA_MAX_SEARCH_PAGES", 3)
    pages = iter(range(1, 20))

    def search(request):
        number = next(pages)
        return as_json(
            {
                "nextPageToken": f"page-{number + 1}",
                "issues": [issue(number, ALICE, "2026-11-02T10:00:00.000+0000")],
            }
        )

    web.responses[("GET", SEARCH)] = search

    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    assert len(searches(web)) == 3
    assert Contribution.objects.filter(source=channel.source).count() == 3


def test_an_issue_with_an_unreadable_date_is_skipped(channel, web):
    """An issue whose resolution date cannot be read is left out, and the others still import."""
    channel.first_import = channel.last_import = datetime.datetime.utcnow()
    channel.save()
    web.responses[("GET", SEARCH)] = as_json(
        {
            "isLast": True,
            "issues": [
                issue(1, ALICE, "<b>not-a-date</b>"),
                issue(2, BOB, "2026-11-03T10:00:00.000+0000"),
            ],
        }
    )

    JiraImporter(channel.source).run()

    channel.refresh_from_db()
    assert [c.title for c in Contribution.objects.filter(source=channel.source)] == [
        "MAUT-2: Issue number 2"
    ]
    assert "not-a-date" not in (channel.import_failed_message or "")


def test_a_rate_limited_search_waits_at_most_a_minute(channel, web, monkeypatch):
    """A 429 is retried after Retry-After seconds, capped at 60."""
    slept = []
    monkeypatch.setattr(jira, "sleep", slept.append)
    answers = iter(
        [
            ("application/json", b"{}", 429, {"Retry-After": "99999"}),
            as_json({"isLast": True, "issues": [issue(1, ALICE, "2026-11-02T10:00:00.000+0000")]}),
        ]
    )
    web.responses[("GET", SEARCH)] = lambda request: next(answers)

    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    assert slept == [60]
    assert Contribution.objects.filter(source=channel.source).count() == 1


def test_a_verbose_import_does_not_print_the_credentials(channel, web, capsys):
    """Even at verbosity 2 the import prints neither the token nor the Authorization value."""
    channel.first_import = channel.last_import = datetime.datetime.utcnow()
    channel.save()
    web.responses[("GET", SEARCH)] = as_json(
        {"isLast": True, "issues": [issue(1, ALICE, "2026-11-02T10:00:00.000+0000")]}
    )
    importer = JiraImporter(channel.source)
    importer.verbosity = 2

    importer.run()

    printed = capsys.readouterr()
    output = printed.out + printed.err
    basic = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
    assert "API Call:" in output
    assert TOKEN not in output
    assert basic not in output


def test_profile_links_quote_the_account_id(channel, web):
    """An accountId with a colon in it is quoted in the profile link."""
    web.responses[("GET", SEARCH)] = as_json(
        {"isLast": True, "issues": [issue(1, BOB, "2026-11-02T10:00:00.000+0000")]}
    )
    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))
    contact = Contact.objects.get(source=channel.source, origin_id=BOB["accountId"])

    assert JiraPlugin().get_identity_url(contact) == f"{SITE}/jira/people/712020%3Abob-account"


def test_importing_again_updates_rather_than_duplicates(channel, web):
    """A second import updates the contributions it finds again rather than adding more."""
    web.responses[("GET", SEARCH)] = as_json(
        {"isLast": True, "issues": [issue(1, ALICE, "2026-11-02T10:00:00.000+0000")]}
    )
    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    web.responses[("GET", SEARCH)] = as_json(
        {
            "isLast": True,
            "issues": [
                issue(1, BOB, "2026-11-05T10:00:00.000+0000", summary="Renamed"),
                issue(2, ALICE, "2026-11-06T10:00:00.000+0000"),
            ],
        }
    )
    JiraImporter(channel.source).import_channel(channel, datetime.datetime(2026, 11, 1))

    contributions = Contribution.objects.filter(source=channel.source).order_by("timestamp")
    assert [(c.title, c.author.name) for c in contributions] == [
        ("MAUT-1: Renamed", "Bob Example"),
        ("MAUT-2: Issue number 2", "Alice Example"),
    ]
    assert Contact.objects.filter(source=channel.source).count() == 2
    assert ContributionType.objects.filter(source=channel.source).count() == 1


def test_an_incremental_import_asks_from_the_last_import(channel, web):
    """The window starts at the last import, with a day's overlap for Jira's time zones."""
    last_import = datetime.datetime.utcnow() - datetime.timedelta(days=2)
    channel.first_import = last_import
    channel.last_import = last_import
    channel.save()
    web.responses[("GET", SEARCH)] = as_json({"isLast": True, "issues": []})

    JiraImporter(channel.source).run()

    (query,) = searches(web)
    since = jql_since(query["jql"])
    expected = last_import - datetime.timedelta(days=1)
    assert abs(since - expected) < datetime.timedelta(minutes=2)


def test_a_full_import_reaches_back_to_the_history_limit(channel, web, settings, monkeypatch):
    """A full import asks for completions back to MAX_IMPORT_HISTORY_DAYS."""
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    settings.MAX_IMPORT_HISTORY_DAYS = 3650
    channel.first_import = channel.last_import = datetime.datetime.utcnow()
    channel.save()
    web.responses[("GET", SEARCH)] = as_json(
        {"isLast": True, "issues": [issue(1, ALICE, "2017-03-01T10:00:00.000+0000")]}
    )
    importer = JiraImporter(channel.source)
    importer.full_import = True

    importer.run()

    (query,) = searches(web)
    ten_years_ago = datetime.datetime.utcnow() - datetime.timedelta(days=3651)
    assert abs(jql_since(query["jql"]) - ten_years_ago) < datetime.timedelta(minutes=2)
    assert Contribution.objects.get(source=channel.source).timestamp.year == 2017


def test_jira_import_history_days_overrides_the_full_import_window(channel, web, settings):
    """JIRA_IMPORT_HISTORY_DAYS sets how far back a full Jira import reaches."""
    settings.JIRA_IMPORT_HISTORY_DAYS = 4000
    web.responses[("GET", SEARCH)] = as_json({"isLast": True, "issues": []})
    importer = JiraImporter(channel.source)

    importer.import_channel(channel, datetime.datetime.utcnow(), full_import=True)

    (query,) = searches(web)
    expected = datetime.datetime.utcnow() - datetime.timedelta(days=4001)
    assert abs(jql_since(query["jql"]) - expected) < datetime.timedelta(minutes=2)


def test_a_failed_search_is_recorded_without_the_answer(channel, web):
    """A failed search marks the channel with the status only, not what Jira answered."""
    channel.first_import = channel.last_import = datetime.datetime.utcnow()
    channel.save()
    web.responses[("GET", SEARCH)] = ("text/html", b"<h1>Internal secret detail</h1>", 500)

    JiraImporter(channel.source).run()

    channel.refresh_from_db()
    assert channel.import_failed_message == "Jira answered with HTTP 500"
    assert not Contribution.objects.filter(source=channel.source).exists()
