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
