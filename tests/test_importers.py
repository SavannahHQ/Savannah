import datetime

import pytest

from corm.models import Channel, Contribution, Event, Source
from corm.plugins.ical import iCalImporter
from corm.plugins.rss import RssImporter

pytestmark = pytest.mark.django_db

FEED_URL = "https://feeds.example.com/feed.xml"
CALENDAR_URL = "https://calendar.example.com/events.ics"

BLOG_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Café communautaire</title>
    <link>https://blog.example.com</link>
    <description>Nouvelles de la communauté</description>
    <item>
      <title>Bienvenue à la communauté — été 2026</title>
      <link>https://blog.example.com/bienvenue</link>
      <dc:creator>Zoë Müller</dc:creator>
      <pubDate>Mon, 02 Nov 2026 10:00:00 +0000</pubDate>
      <description>&lt;p&gt;Déjà trois cents membres : merci à toutes et à tous.&lt;/p&gt;</description>
    </item>
  </channel>
</rss>
""".encode()

RELEASE_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>Release notes</title>
    <link>https://blog.example.com</link>
    <description>What changed in each release</description>
    <item>
      <title>Launch day 🚀</title>
      <link>https://blog.example.com/launch</link>
      <dc:creator>Ada Lovelace</dc:creator>
      <pubDate>Tue, 03 Nov 2026 09:00:00 +0000</pubDate>
      <description>The new release is out today. Thank you to everyone who tested
      the release candidates, reported problems and sent in fixes.</description>
    </item>
  </channel>
</rss>
""".encode()

PODCAST_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>The Community Podcast</title>
    <link>https://podcast.example.com</link>
    <description>Conversations with the community</description>
    <itunes:author>The Community Podcast</itunes:author>
    <item>
      <title>Episode 12: Getting started</title>
      <link>https://podcast.example.com/12</link>
      <itunes:author>Grace Hopper</itunes:author>
      <pubDate>Wed, 04 Nov 2026 08:00:00 +0000</pubDate>
      <description>How to make a first contribution.</description>
    </item>
    <item>
      <title>Episode 13: Guest host</title>
      <link>https://podcast.example.com/13</link>
      <dc:creator>Alan Turing</dc:creator>
      <itunes:author>Grace Hopper</itunes:author>
      <pubDate>Thu, 05 Nov 2026 08:00:00 +0000</pubDate>
      <description>A guest takes over.</description>
    </item>
    <item>
      <title>Episode 14: Tidy tags</title>
      <link>https://podcast.example.com/14</link>
      <author/>
      <itunes:author>
        Katherine Johnson
      </itunes:author>
      <pubDate>Fri, 06 Nov 2026 08:00:00 +0000</pubDate>
      <description>An empty author tag and a wrapped one.</description>
    </item>
    <item>
      <title>Episode 15: Nobody named</title>
      <link>https://podcast.example.com/15</link>
      <pubDate>Sat, 07 Nov 2026 08:00:00 +0000</pubDate>
      <description>No author at item level.</description>
    </item>
  </channel>
</rss>
"""

MEETUP_CALENDAR = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Community Calendar//EN
BEGIN:VEVENT
UID:meetup-42@example.com
SUMMARY:Contributor meetup
DESCRIPTION:Monthly get-together
URL:https://events.example.com/42
DTSTART:20261105T180000Z
DTEND:20261105T200000Z
ATTENDEE;CN=Grace Hopper:mailto:grace.hopper@example.org
ATTENDEE;CN=Alan Turing:mailto:alan.turing@example.org
ATTENDEE;CN=Katherine Johnson:mailto:katherine.johnson@example.org
END:VEVENT
END:VCALENDAR
""".replace(b"\n", b"\r\n")


def add_channel(community, *, connector, url):
    source = Source.objects.create(
        community=community, connector=connector, name="Imported", server=url
    )
    return Channel.objects.create(source=source, name="Imported", origin_id=url)


def test_rss_import_records_each_article_as_a_blog_post(acme, web):
    """An article in a feed becomes a contribution by its author, accents intact."""
    web.responses[("GET", FEED_URL)] = ("application/rss+xml", BLOG_FEED)
    channel = add_channel(acme.community, connector="corm.plugins.rss", url=FEED_URL)

    RssImporter(channel.source).run()

    channel.refresh_from_db()
    assert channel.import_failed_message is None
    article = Contribution.objects.get(channel=channel)
    assert article.title == "Bienvenue à la communauté — été 2026"
    assert article.location == "https://blog.example.com/bienvenue"
    assert article.timestamp == datetime.datetime(2026, 11, 2, 10, 0)
    assert article.author.name == "Zoë Müller"
    assert (
        article.conversation.content
        == "Déjà trois cents membres : merci à toutes et à tous."
    )


def test_rss_import_keeps_a_lone_emoji_in_an_english_feed(acme, web):
    """One multi-byte character in an otherwise plain feed is imported as written."""
    web.responses[("GET", FEED_URL)] = ("application/rss+xml", RELEASE_FEED)
    channel = add_channel(acme.community, connector="corm.plugins.rss", url=FEED_URL)

    RssImporter(channel.source).run()

    assert Contribution.objects.get(channel=channel).title == "Launch day 🚀"


def test_rss_import_credits_a_podcast_episode_to_its_itunes_author(acme, web):
    """Episodes are credited to the first author tag with a name in it, trimmed.

    The show's own itunes:author is not a person, so an episode with no author
    of its own is skipped rather than credited to the show.
    """
    web.responses[("GET", FEED_URL)] = ("application/rss+xml", PODCAST_FEED)
    channel = add_channel(acme.community, connector="corm.plugins.rss", url=FEED_URL)

    RssImporter(channel.source).run()

    authors = {
        episode.title: episode.author.name
        for episode in Contribution.objects.filter(channel=channel)
    }
    assert authors == {
        "Episode 12: Getting started": "Grace Hopper",
        "Episode 13: Guest host": "Alan Turing",
        "Episode 14: Tidy tags": "Katherine Johnson",
    }


def test_ical_import_records_the_event_with_its_attendees(acme, web):
    """A calendar entry becomes an event attended by the people invited to it."""
    web.responses[("GET", CALENDAR_URL)] = (
        "text/calendar; charset=utf-8",
        MEETUP_CALENDAR,
    )
    channel = add_channel(
        acme.community,
        connector="corm.plugins.ical",
        url=CALENDAR_URL,
    )

    iCalImporter(channel.source).run()

    channel.refresh_from_db()
    assert channel.import_failed_message is None
    event = Event.objects.get(channel=channel)
    assert event.title == "Contributor meetup"
    assert event.start_timestamp == datetime.datetime(2026, 11, 5, 18, 0)
    assert event.end_timestamp == datetime.datetime(2026, 11, 5, 20, 0)
    assert set(event.rsvp.values_list("member__email_address", flat=True)) == {
        "grace.hopper@example.org",
        "alan.turing@example.org",
        "katherine.johnson@example.org",
    }
