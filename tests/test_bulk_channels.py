"""Adding several of a source's channels to the tracker at once, and removing them."""

import datetime

import pytest
from django.contrib.messages import constants, get_messages
from django.urls import reverse

from corm.connectors import ConnectionManager
from corm.models import Channel, Conversation, Source
from corm.plugins import BasePlugin
from frontendv2.views.sources import Channels

pytestmark = pytest.mark.django_db

CONNECTOR = "corm.plugins.discourse"

FORUM_CATEGORIES = [
    {"id": "c/announcements/1", "name": "Announcements", "topic": "News", "count": 50},
    {"id": "c/dev/2", "name": "Developers", "topic": "Code talk", "count": 40},
    {"id": "c/dev-help/3", "name": "Developer help", "topic": "Ask", "count": 30},
    {"id": "c/staff/4", "name": "Staff", "topic": "", "count": 20, "is_private": True},
    {"id": "c/mods/5", "name": "Moderators", "topic": "", "count": 10, "is_private": True},
    {"id": "c/events/6", "name": "Events", "topic": "Meetups", "count": 5},
]
PUBLIC_IDS = {c["id"] for c in FORUM_CATEGORIES if not c.get("is_private")}
ALL_IDS = {c["id"] for c in FORUM_CATEGORIES}


class ForumPlugin(BasePlugin):
    """Stands in for a forum, listing whatever categories a test gives it."""

    def __init__(self, channels, warning=None):
        self.channels = channels
        self.warning = warning
        self.get_channels_calls = 0

    def get_channels(self, source):
        self.get_channels_calls += 1
        return [dict(channel) for channel in self.channels]

    def get_channel_add_warning(self, channel):
        return self.warning


class BrokenSearchPlugin(ForumPlugin):
    """A forum whose search fails."""

    def search_channels(self, source, text):
        raise RuntimeError("search is down")


def use_plugin(monkeypatch, plugin):
    monkeypatch.setitem(ConnectionManager.CONNECTOR_PLUGINS, CONNECTOR, plugin)
    return plugin


@pytest.fixture
def forum(monkeypatch):
    return use_plugin(monkeypatch, ForumPlugin(FORUM_CATEGORIES))


@pytest.fixture
def source(acme):
    return Source.objects.create(
        community=acme.community,
        connector=CONNECTOR,
        name="Community forum",
        icon_name="fab fa-discourse",
        server="https://forum.example.com",
    )


@pytest.fixture
def channels_url(acme, source):
    return reverse(
        "channels",
        kwargs={"community_id": acme.community.pk, "source_id": source.pk},
    )


def tracked(source):
    return set(Channel.objects.filter(source=source).values_list("origin_id", flat=True))


LEVELS = {
    "info": constants.INFO,
    "success": constants.SUCCESS,
    "warning": constants.WARNING,
}


def messages_of(response):
    return [(message.level, str(message)) for message in get_messages(response.wsgi_request)]


def texts_of(response, level):
    return [text for found, text in messages_of(response) if found == LEVELS[level]]


def selected(*origin_ids):
    return {"track_selected": "1", "track_channel_ids": list(origin_ids)}


class TestAddSelected:
    def test_adds_every_selected_channel(self, owner_client, forum, source, channels_url):
        """Every ticked channel is tracked, under the name the provider gives it."""
        response = owner_client.post(channels_url, selected("c/dev/2", "c/events/6"))

        assert response.status_code == 302
        assert tracked(source) == {"c/dev/2", "c/events/6"}
        names = dict(Channel.objects.filter(source=source).values_list("origin_id", "name"))
        assert names["c/dev/2"] == "Developers"

    def test_adds_selected_private_channels(self, owner_client, forum, source, channels_url):
        """Private channels can be added by ticking them."""
        owner_client.post(channels_url, selected("c/staff/4", "c/events/6"))

        assert tracked(source) == {"c/staff/4", "c/events/6"}

    def test_ignores_ids_the_provider_does_not_list(self, owner_client, forum, source, channels_url):
        """Only ids in the provider's channel list are tracked."""
        owner_client.post(channels_url, selected("c/dev/2", "c/made-up/99"))

        assert tracked(source) == {"c/dev/2"}

    def test_skips_channels_already_tracked(self, owner_client, forum, source, channels_url):
        """A channel that is already tracked is not added again or named as added."""
        Channel.objects.create(source=source, origin_id="c/dev/2", name="Developers (renamed)")

        response = owner_client.post(channels_url, selected("c/dev/2", "c/events/6"))

        assert Channel.objects.filter(source=source, origin_id="c/dev/2").count() == 1
        assert tracked(source) == {"c/dev/2", "c/events/6"}
        success = texts_of(response, "success")
        assert len(success) == 1
        assert "Events" in success[0]
        assert "Developers" not in success[0]

    def test_adding_the_same_channels_again_changes_nothing(self, owner_client, forum, source, channels_url):
        """Adding channels twice tracks them once and says nothing new was added."""
        data = selected("c/dev/2", "c/events/6")
        owner_client.post(channels_url, data, follow=True)
        response = owner_client.post(channels_url, data)

        assert Channel.objects.filter(source=source).count() == 2
        assert texts_of(response, "success") == []
        assert texts_of(response, "info") == ["No new channels were added."]

    def test_selecting_nothing_adds_nothing(self, owner_client, forum, source, channels_url):
        """Pressing Add selected with nothing ticked tracks nothing."""
        response = owner_client.post(channels_url, {"track_selected": "1"})

        assert response.status_code == 302
        assert tracked(source) == set()


class TestAddAll:
    def test_adds_every_listed_public_channel(self, owner_client, forum, source, channels_url):
        """Add all tracks every listed channel except the private ones."""
        response = owner_client.post(channels_url, {"track_all": "1", "search_channels": ""})

        assert response.status_code == 302
        assert tracked(source) == PUBLIC_IDS

    def test_says_which_private_channels_were_left_out(self, owner_client, forum, source, channels_url):
        """One message names the private channels Add all left out."""
        response = owner_client.post(channels_url, {"track_all": "1"})

        assert texts_of(response, "info") == [
            (
                "2 private channels were not added - select them individually to add them: "
                "<b>Staff</b>, <b>Moderators</b>"
            )
        ]
        assert texts_of(response, "warning") == []

    def test_counts_many_private_channels_left_out(self, owner_client, monkeypatch, source, channels_url):
        """When many private channels are left out the message only counts them."""
        hidden = [
            {"id": f"c/p{n}", "name": f"Private {n}", "topic": "", "count": n, "is_private": True}
            for n in range(8)
        ]
        use_plugin(monkeypatch, ForumPlugin(hidden))

        response = owner_client.post(channels_url, {"track_all": "1"})

        assert tracked(source) == set()
        assert texts_of(response, "info") == [
            "No new channels were added.",
            "8 private channels were not added - select them individually to add them.",
        ]

    def test_private_channels_already_tracked_are_not_reported(self, owner_client, forum, source, channels_url):
        """Private channels that are already tracked are not reported as left out."""
        Channel.objects.create(source=source, origin_id="c/staff/4", name="Staff")
        Channel.objects.create(source=source, origin_id="c/mods/5", name="Moderators")

        response = owner_client.post(channels_url, {"track_all": "1"})

        assert tracked(source) == ALL_IDS
        assert texts_of(response, "info") == []

    def test_with_a_search_adds_only_matching_channels(self, owner_client, forum, source, channels_url):
        """With a search, Add all tracks only the channels that match it."""
        owner_client.post(channels_url, {"track_all": "1", "search_channels": "Developer"})

        assert tracked(source) == {"c/dev/2", "c/dev-help/3"}

    def test_with_the_search_remembered_from_the_page(self, owner_client, forum, source, channels_url):
        """The page sends the search it remembers along with Add all."""
        owner_client.get(channels_url, {"search_channels": "Developer"})
        page = owner_client.get(channels_url)
        assert 'name="search_channels" value="Developer"' in page.content.decode()

        owner_client.post(channels_url, {"track_all": "1", "search_channels": "Developer"})

        assert tracked(source) == {"c/dev/2", "c/dev-help/3"}

    def test_a_failing_search_adds_nothing(self, owner_client, monkeypatch, source, channels_url):
        """When the provider's search fails, nothing is tracked and a warning says why."""
        use_plugin(monkeypatch, BrokenSearchPlugin(FORUM_CATEGORIES))

        response = owner_client.post(channels_url, {"track_all": "1", "search_channels": "Dev"})

        assert tracked(source) == set()
        assert texts_of(response, "warning") == ["Unable to list available channels: search is down"]
        assert texts_of(response, "success") == []

    def test_skips_channels_already_tracked(self, owner_client, forum, source, channels_url):
        """Add all does not add a channel that is already tracked."""
        Channel.objects.create(source=source, origin_id="c/dev/2", name="Developers")

        owner_client.post(channels_url, {"track_all": "1"})

        assert Channel.objects.filter(source=source, origin_id="c/dev/2").count() == 1
        assert tracked(source) == PUBLIC_IDS


class TestLimits:
    def test_add_all_adds_at_most_the_cap(self, owner_client, monkeypatch, source, channels_url):
        """Add all tracks at most MAX_CHANNELS_PER_ADD channels, and the rest on the next go."""
        cap = Channels.MAX_CHANNELS_PER_ADD
        many = [{"id": f"c/{n}", "name": f"Category {n}", "topic": "", "count": n} for n in range(cap + 5)]
        use_plugin(monkeypatch, ForumPlugin(many))

        response = owner_client.post(channels_url, {"track_all": "1"}, follow=True)

        assert len(tracked(source)) == cap
        assert f"Added the first {cap} - add again for the rest." in [
            str(m) for m in response.context["messages"]
        ]

        owner_client.post(channels_url, {"track_all": "1"})

        assert len(tracked(source)) == cap + 5

    def test_add_selected_adds_at_most_the_cap(self, owner_client, monkeypatch, forum, source, channels_url):
        """Add selected is held to the same cap."""
        monkeypatch.setattr(Channels, "MAX_CHANNELS_PER_ADD", 2)

        response = owner_client.post(channels_url, selected("c/dev/2", "c/events/6", "c/staff/4"))

        assert len(tracked(source)) == 2
        assert "Added the first 2 - add again for the rest." in texts_of(response, "info")

    def test_long_names_are_cut_to_fit(self, owner_client, monkeypatch, source, channels_url):
        """A name longer than the field allows is shortened rather than failing."""
        long_name = "x" * 300
        use_plugin(monkeypatch, ForumPlugin([{"id": "c/1", "name": long_name, "topic": "", "count": 1}]))

        owner_client.post(channels_url, selected("c/1"))

        assert Channel.objects.get(source=source, origin_id="c/1").name == long_name[:256]


class TestProviderRequests:
    @pytest.mark.parametrize(
        "data",
        [
            {"track_all": "1"},
            {"track_all": "1", "search_channels": "Dev"},
            selected("c/dev/2", "c/events/6", "c/staff/4"),
            {"track_channel_id": "c/dev/2"},
        ],
        ids=["all", "all-matching", "selected", "single"],
    )
    def test_the_channel_list_is_fetched_once(self, owner_client, forum, source, channels_url, data):
        """Each kind of add asks the provider for its channel list once."""
        owner_client.post(channels_url, data)

        assert forum.get_channels_calls == 1


class TestMessages:
    def test_one_message_names_a_few_added_channels(self, owner_client, forum, source, channels_url):
        """A few added channels are named in one success message."""
        response = owner_client.post(channels_url, selected("c/dev/2", "c/events/6"))

        assert texts_of(response, "success") == [
            (
                "2 channels have been added to your community tracker, and will appear in the "
                "next import: <b>Developers</b>, <b>Events</b>"
            )
        ]

    def test_one_message_counts_many_added_channels(self, owner_client, monkeypatch, source, channels_url):
        """Many added channels are counted, not named, in one success message."""
        many = [{"id": f"c/{n}", "name": f"Category {n}", "topic": "", "count": n} for n in range(12)]
        use_plugin(monkeypatch, ForumPlugin(many))

        response = owner_client.post(channels_url, {"track_all": "1"})

        assert texts_of(response, "success") == [
            "12 channels have been added to your community tracker, and will appear in the next import."
        ]

    def test_one_warning_lists_every_private_channel(self, owner_client, forum, source, channels_url):
        """Adding several private channels gives one warning that names them all."""
        response = owner_client.post(channels_url, selected(*sorted(ALL_IDS)))

        warnings = texts_of(response, "warning")
        assert len(warnings) == 1
        assert "<b>Staff</b>" in warnings[0]
        assert "<b>Moderators</b>" in warnings[0]
        assert "Announcements" not in warnings[0]
        assert len(texts_of(response, "success")) == 1

    def test_identical_plugin_warnings_are_shown_once(self, owner_client, monkeypatch, source, channels_url):
        """The same plugin warning for several channels is shown once."""
        plugin = ForumPlugin(FORUM_CATEGORIES[:3], warning="Only track categories that belong to your community.")
        use_plugin(monkeypatch, plugin)

        response = owner_client.post(channels_url, {"track_all": "1"})

        assert texts_of(response, "warning") == ["Only track categories that belong to your community."]

    def test_names_are_shown_as_text(self, owner_client, monkeypatch, source, channels_url):
        """Channel names appear in messages as text, not markup."""
        odd = [
            {"id": "c/1", "name": "<i>Tips</i> & tricks", "topic": "", "count": 2},
            {"id": "c/2", "name": "<b>Secret</b>", "topic": "", "count": 1, "is_private": True},
        ]
        use_plugin(monkeypatch, ForumPlugin(odd))

        added_all = owner_client.post(channels_url, {"track_all": "1"}, follow=True)
        added_one = owner_client.post(channels_url, selected("c/2"))

        everything = " ".join(
            [str(m) for m in added_all.context["messages"]] + [text for _, text in messages_of(added_one)]
        )
        assert "&lt;i&gt;Tips&lt;/i&gt; &amp; tricks" in everything
        assert "&lt;b&gt;Secret&lt;/b&gt;" in everything
        assert "<i>Tips</i>" not in everything
        assert "<b>Secret</b>" not in everything


class TestAddOne:
    def test_the_add_button_still_adds_one_channel(self, owner_client, forum, source, channels_url):
        """A row's Add button tracks that channel only, whatever is ticked."""
        response = owner_client.post(
            channels_url,
            {"track_channel_id": "c/dev/2", "track_channel_ids": ["c/events/6"]},
        )

        assert response.status_code == 302
        assert tracked(source) == {"c/dev/2"}
        assert texts_of(response, "success") == [
            "<b>Developers</b> has been added to your community tracker, and will appear in the next import"
        ]

    def test_adding_a_private_channel_warns(self, owner_client, forum, source, channels_url):
        """Adding one private channel with its Add button warns about it."""
        response = owner_client.post(channels_url, {"track_channel_id": "c/staff/4"})

        assert tracked(source) == {"c/staff/4"}
        warnings = texts_of(response, "warning")
        assert len(warnings) == 1
        assert "<b>Staff</b> is a private channel" in warnings[0]

    def test_shows_the_plugin_warning(self, owner_client, monkeypatch, source, channels_url):
        """The plugin's warning for a channel is shown when it is added on its own."""
        use_plugin(monkeypatch, ForumPlugin(FORUM_CATEGORIES, warning="Mind the hashtags."))

        response = owner_client.post(channels_url, {"track_channel_id": "c/dev/2"})

        assert texts_of(response, "warning") == ["Mind the hashtags."]

    def test_an_unlisted_id_is_not_added(self, owner_client, forum, source, channels_url):
        """An id the provider does not list is not tracked."""
        owner_client.post(channels_url, {"track_channel_id": "c/made-up/99"})

        assert tracked(source) == set()


class TestPage:
    def test_untracked_channels_have_labelled_checkboxes(self, owner_client, forum, source, channels_url):
        """Each untracked channel has a labelled checkbox, next to the bulk add buttons."""
        Channel.objects.create(source=source, origin_id="c/dev/2", name="Developers")

        content = owner_client.get(channels_url).content.decode()

        assert 'name="track_channel_ids" value="c/events/6"' in content
        assert 'name="track_channel_ids" value="c/dev/2"' not in content
        assert "Select Events" in content
        assert 'name="track_selected"' in content
        assert 'name="track_all"' in content
        assert 'id="select_all_channels"' in content

    def test_add_all_shows_how_many_private_channels_it_leaves_out(self, owner_client, forum, source, channels_url):
        """The Add all button counts the channels it adds and the private ones it leaves out."""
        content = owner_client.get(channels_url).content.decode()

        assert "Add all (4)" in content
        assert "2 private not included" in content


def track(source, *names):
    return [Channel.objects.create(source=source, origin_id=f"c/{name}", name=name) for name in names]


def talk_in(channel, member, times):
    for n in range(times):
        Conversation.objects.create(
            community=channel.source.community,
            source=channel.source,
            channel=channel,
            origin_id=f"{channel.origin_id}/t{n}",
            speaker=member,
            content="Hello",
            timestamp=datetime.datetime.utcnow(),
        )


def remove_selected(*channels):
    return {"remove_selected": "1", "remove_channel_ids": [str(c.pk) for c in channels]}


def confirm_removal(*channels):
    return {"remove_confirm": "yes", "channel_ids": [str(c.pk) for c in channels]}


def remaining(source):
    return set(Channel.objects.filter(source=source).values_list("name", flat=True))


class TestRemoveSelected:
    def test_asks_before_removing(self, owner_client, acme, forum, source, channels_url):
        """Remove selected shows a confirmation page and removes nothing yet."""
        news, dev, events = track(source, "News", "Dev", "Events")
        talk_in(news, acme.member, 3)
        talk_in(dev, acme.member, 2)

        response = owner_client.post(channels_url, remove_selected(news, dev))

        assert response.status_code == 200
        assert remaining(source) == {"News", "Dev", "Events"}
        content = response.content.decode()
        assert "Remove 2 channels?" in content
        assert "<b>News</b>" in content and "<b>Dev</b>" in content
        assert "5 conversations" in content
        assert f'name="channel_ids" value="{news.pk}"' in content
        assert f'name="channel_ids" value="{events.pk}"' not in content

    def test_confirming_removes_the_channels_and_their_data(self, owner_client, acme, forum, source, channels_url):
        """Confirming removes the chosen channels, their conversations with them."""
        news, dev, events = track(source, "News", "Dev", "Events")
        talk_in(news, acme.member, 3)

        response = owner_client.post(channels_url, confirm_removal(news, dev))

        assert response.status_code == 302
        assert remaining(source) == {"Events"}
        assert not Conversation.objects.filter(origin_id__startswith="c/News/").exists()
        assert texts_of(response, "success") == ["Removed 2 channels: <b>Dev</b>, <b>News</b>"]

    def test_ignores_unknown_ids(self, owner_client, forum, source, channels_url):
        """Ids that are not tracked channels of this source are ignored."""
        news, dev = track(source, "News", "Dev")
        data = {"remove_confirm": "yes", "channel_ids": [str(news.pk), "999999", "9" * 30, "not-a-number", "", "²"]}

        response = owner_client.post(channels_url, data)

        assert remaining(source) == {"Dev"}
        assert texts_of(response, "success") == ["Removed <b>News</b>"]

    def test_only_this_sources_channels_are_listed_or_removed(self, owner_client, acme, forum, source, channels_url):
        """A channel of the community's other source is left alone."""
        (news,) = track(source, "News")

        page = owner_client.post(channels_url, {"remove_selected": "1", "remove_channel_ids": [str(news.pk), str(acme.channel.pk)]})
        assert "Remove <b>News</b>?" in page.content.decode()

        owner_client.post(channels_url, {"remove_confirm": "yes", "channel_ids": [str(news.pk), str(acme.channel.pk)]})

        assert remaining(source) == set()
        assert Channel.objects.filter(pk=acme.channel.pk).exists()

    def test_selecting_nothing_removes_nothing(self, owner_client, forum, source, channels_url):
        """With nothing ticked there is no confirmation page and nothing is removed."""
        track(source, "News")

        response = owner_client.post(channels_url, {"remove_selected": "1"})

        assert response.status_code == 302
        assert remaining(source) == {"News"}
        assert texts_of(response, "info") == ["No channels were removed."]


class TestRemoveAll:
    def test_asks_before_removing_every_tracked_channel(self, owner_client, forum, source, channels_url):
        """Remove all lists every tracked channel of the source for confirmation."""
        channels = track(source, "News", "Dev", "Events")

        response = owner_client.post(channels_url, {"remove_all": "1"})

        assert response.status_code == 200
        assert remaining(source) == {"News", "Dev", "Events"}
        content = response.content.decode()
        assert "Remove 3 channels?" in content
        for channel in channels:
            assert f'name="channel_ids" value="{channel.pk}"' in content

    def test_confirming_removes_them_all(self, owner_client, forum, source, channels_url):
        """Confirming Remove all removes every listed channel."""
        channels = track(source, "News", "Dev", "Events")

        response = owner_client.post(channels_url, confirm_removal(*channels))

        assert remaining(source) == set()
        assert texts_of(response, "success") == ["Removed 3 channels: <b>Dev</b>, <b>Events</b>, <b>News</b>"]

    def test_many_channels_are_counted_not_named(self, owner_client, forum, source, channels_url):
        """With many channels the confirmation page and the message give a count."""
        channels = track(source, *[f"Category {n:02}" for n in range(12)])

        page = owner_client.post(channels_url, {"remove_all": "1"}).content.decode()
        assert "Remove 12 channels?" in page
        assert "<b>Category 00</b>" not in page

        response = owner_client.post(channels_url, confirm_removal(*channels))
        assert texts_of(response, "success") == ["Removed 12 channels."]

    def test_with_nothing_tracked_removes_nothing(self, owner_client, forum, source, channels_url):
        """Remove all with no tracked channels goes straight back to the page."""
        response = owner_client.post(channels_url, {"remove_all": "1"})

        assert response.status_code == 302
        assert texts_of(response, "info") == ["No channels were removed."]


class TestRemoveLimits:
    def test_removes_at_most_the_cap(self, owner_client, monkeypatch, forum, source, channels_url):
        """One removal takes at most MAX_CHANNELS_PER_REMOVE channels and says so."""
        monkeypatch.setattr(Channels, "MAX_CHANNELS_PER_REMOVE", 2)
        channels = track(source, "A", "B", "C")

        page = owner_client.post(channels_url, {"remove_all": "1"}).content.decode()
        assert "Remove 2 channels?" in page
        assert "Only the first 2 will be removed - remove again for the rest." in page

        response = owner_client.post(channels_url, confirm_removal(*channels))

        assert remaining(source) == {"C"}
        assert "Removed the first 2 - remove again for the rest." in texts_of(response, "info")


class TestRemoveMessages:
    def test_names_are_shown_as_text(self, owner_client, forum, source, channels_url):
        """Channel names appear on the confirmation page and in messages as text, not markup."""
        (odd,) = track(source, "<i>Tips</i> & tricks")

        page = owner_client.post(channels_url, remove_selected(odd)).content.decode()
        response = owner_client.post(channels_url, confirm_removal(odd))

        assert "&lt;i&gt;Tips&lt;/i&gt; &amp; tricks" in page
        assert "<i>Tips</i>" not in page
        assert texts_of(response, "success") == ["Removed <b>&lt;i&gt;Tips&lt;/i&gt; &amp; tricks</b>"]


class TestRemoveOne:
    def test_the_remove_button_still_asks_then_removes(self, owner_client, forum, source, channels_url):
        """A row's Remove button still confirms first, then removes the channel."""
        news, dev = track(source, "News", "Dev")

        page = owner_client.post(channels_url, {"remove_channel": str(news.pk)})
        assert page.status_code == 200
        assert remaining(source) == {"News", "Dev"}

        owner_client.post(channels_url, {"delete_confirm": "yes", "object_id": str(news.pk)})

        assert remaining(source) == {"Dev"}


class TestRemovePage:
    def test_tracked_channels_have_labelled_checkboxes(self, owner_client, forum, source, channels_url):
        """Each tracked channel has a labelled checkbox, next to the bulk remove buttons."""
        (news,) = track(source, "News")

        content = owner_client.get(channels_url).content.decode()

        assert f'name="remove_channel_ids" value="{news.pk}"' in content
        assert "Select News for removal" in content
        assert 'name="remove_selected"' in content
        assert 'name="remove_all"' in content
        assert 'id="select_all_tracked"' in content
