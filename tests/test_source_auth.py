import datetime
import json

import pytest
from django.core.management import call_command

from corm.models import Channel, Community, Contact, Member, Source
from corm.plugins import AuthenticationFailed
from corm.plugins.github import GithubImporter
from corm.plugins.rss import RssImporter

pytestmark = pytest.mark.django_db

TOKEN = "test-sign-in-token"  # nosec B105
FEED_URL = "https://feeds.example.com/feed.xml"
EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>News</title><link>https://example.com</link>
<description>Nothing yet</description></channel></rss>
"""
YESTERDAY = datetime.datetime(2026, 12, 9, 12, 0)


def json_answer(data, status=200):
    return ("application/json", json.dumps(data).encode(), status)


def github_source(community, *repos):
    source = Source.objects.create(
        community=community,
        connector="corm.plugins.github",
        name="GitHub",
        server="https://github.com",
        auth_id="acme",
        auth_secret=TOKEN,
    )
    for repo in repos:
        Channel.objects.create(
            source=source,
            name=repo,
            origin_id=f"https://github.com/acme/{repo}",
            first_import=YESTERDAY,
            last_import=YESTERDAY,
        )
    return source


def test_a_new_source_has_not_been_checked(acme):
    source = Source.objects.get(pk=acme.source.pk)

    assert source.auth_status == Source.AUTH_UNKNOWN
    assert source.auth_checked is None
    assert source.auth_error is None


def test_an_import_stops_at_the_first_rejected_sign_in(acme, web):
    """A revoked token fails the source once, not every channel one by one."""
    source = github_source(acme.community, "one", "two", "three")
    for repo in ("one", "two", "three"):
        web.responses[("GET", f"https://api.github.com/repos/acme/{repo}/issues")] = (
            json_answer({"message": "Bad credentials"}, status=401)
        )

    with pytest.raises(AuthenticationFailed):
        GithubImporter(source).run()

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
    assert source.auth_checked is not None
    assert "401" in source.auth_error
    assert TOKEN not in source.auth_error
    assert "Bad credentials" not in source.auth_error
    for channel in source.channel_set.all():
        assert channel.last_import == YESTERDAY
        assert channel.first_import == YESTERDAY
        assert channel.import_failed_attempts == 0
        assert channel.import_failed_message is None
        assert channel.enabled


def test_a_full_import_rejected_at_sign_in_keeps_the_channel_dates(acme, web):
    source = github_source(acme.community, "one")
    Channel.objects.create(
        source=source, name="new", origin_id="https://github.com/acme/new"
    )
    for repo in ("one", "new"):
        web.responses[("GET", f"https://api.github.com/repos/acme/{repo}/issues")] = (
            json_answer({"message": "Bad credentials"}, status=401)
        )
    importer = GithubImporter(source)
    importer.full_import = True

    with pytest.raises(AuthenticationFailed):
        importer.run()

    dates = {
        channel.name: (channel.first_import, channel.last_import, channel.oldest_import)
        for channel in source.channel_set.all()
    }
    assert dates == {"one": (YESTERDAY, YESTERDAY, None), "new": (None, None, None)}


def test_a_successful_import_marks_the_sign_in_as_working(acme, web):
    web.responses[("GET", FEED_URL)] = ("application/rss+xml", EMPTY_FEED)
    source = Source.objects.create(
        community=acme.community,
        connector="corm.plugins.rss",
        name="News",
        server=FEED_URL,
        auth_status=Source.AUTH_FAILING,
        auth_error="Old problem",
    )
    Channel.objects.create(source=source, name="News", origin_id=FEED_URL)

    RssImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_OK
    assert source.auth_checked is not None
    assert source.auth_error is None


def test_an_import_where_every_channel_fails_does_not_mark_the_sign_in_as_working(
    acme, web
):
    source = github_source(acme.community, "one")
    web.responses[("GET", "https://api.github.com/repos/acme/one/issues")] = (
        json_answer({"message": "Server error"}, status=500)
    )

    GithubImporter(source).run()

    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_UNKNOWN
    assert source.channel_set.get().import_failed_attempts == 1


def test_updating_member_details_stops_at_a_rejected_sign_in(acme, web):
    Community.objects.filter(pk=acme.community.pk).update(status=Community.ACTIVE)
    source = github_source(acme.community)
    for login in ("ada", "grace"):
        Contact.objects.create(
            member=Member.objects.create(
                community=acme.community, name=login, first_seen=YESTERDAY
            ),
            source=source,
            origin_id=f"github.com/{login}",
            detail=login,
        )
        web.responses[("GET", f"https://api.github.com/users/{login}")] = json_answer(
            {"message": "Bad credentials"}, status=401
        )

    call_command("update_member_info", source_id=source.pk)

    assert len(web.requests) == 1
    source.refresh_from_db()
    assert source.auth_status == Source.AUTH_FAILING
