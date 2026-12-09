"""Adding several of a source's channels to the tracker at once."""
import pytest

from django.contrib.messages import constants, get_messages
from django.urls import reverse

from corm.connectors import ConnectionManager
from corm.models import Channel, Source
from corm.plugins import BasePlugin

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


@pytest.fixture
def forum(monkeypatch):
    plugin = ForumPlugin(FORUM_CATEGORIES)
    monkeypatch.setitem(ConnectionManager.CONNECTOR_PLUGINS, CONNECTOR, plugin)
    return plugin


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


class TestAddSelected:
    def test_adds_every_selected_channel(self, owner_client, forum, source, channels_url):
        response = owner_client.post(
            channels_url,
            {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/events/6"]},
        )

        assert response.status_code == 302
        assert tracked(source) == {"c/dev/2", "c/events/6"}
        names = dict(Channel.objects.filter(source=source).values_list("origin_id", "name"))
        assert names["c/dev/2"] == "Developers"

    def test_ignores_ids_the_provider_does_not_list(self, owner_client, forum, source, channels_url):
        owner_client.post(
            channels_url,
            {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/made-up/99"]},
        )

        assert tracked(source) == {"c/dev/2"}

    def test_skips_channels_already_tracked(self, owner_client, forum, source, channels_url):
        Channel.objects.create(source=source, origin_id="c/dev/2", name="Developers (renamed)")

        response = owner_client.post(
            channels_url,
            {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/events/6"]},
        )

        assert Channel.objects.filter(source=source, origin_id="c/dev/2").count() == 1
        assert tracked(source) == {"c/dev/2", "c/events/6"}
        success = texts_of(response, "success")
        assert len(success) == 1
        assert "Events" in success[0]
        assert "Developers" not in success[0]

    def test_adding_the_same_channels_again_changes_nothing(self, owner_client, forum, source, channels_url):
        data = {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/events/6"]}
        owner_client.post(channels_url, data, follow=True)
        response = owner_client.post(channels_url, data)

        assert Channel.objects.filter(source=source).count() == 2
        assert texts_of(response, "success") == []
        assert texts_of(response, "info") == ["No new channels were added."]

    def test_selecting_nothing_adds_nothing(self, owner_client, forum, source, channels_url):
        response = owner_client.post(channels_url, {"track_selected": "1"})

        assert response.status_code == 302
        assert tracked(source) == set()


class TestAddAll:
    def test_adds_every_listed_channel(self, owner_client, forum, source, channels_url):
        response = owner_client.post(channels_url, {"track_all": "1", "search_channels": ""})

        assert response.status_code == 302
        assert tracked(source) == {channel["id"] for channel in FORUM_CATEGORIES}

    def test_with_a_search_adds_only_matching_channels(self, owner_client, forum, source, channels_url):
        owner_client.post(channels_url, {"track_all": "1", "search_channels": "Developer"})

        assert tracked(source) == {"c/dev/2", "c/dev-help/3"}

    def test_with_the_search_remembered_from_the_page(self, owner_client, forum, source, channels_url):
        owner_client.get(channels_url, {"search_channels": "Developer"})
        page = owner_client.get(channels_url)
        assert 'name="search_channels" value="Developer"' in page.content.decode()

        owner_client.post(channels_url, {"track_all": "1", "search_channels": "Developer"})

        assert tracked(source) == {"c/dev/2", "c/dev-help/3"}

    def test_skips_channels_already_tracked(self, owner_client, forum, source, channels_url):
        Channel.objects.create(source=source, origin_id="c/staff/4", name="Staff")

        owner_client.post(channels_url, {"track_all": "1"})

        assert Channel.objects.filter(source=source, origin_id="c/staff/4").count() == 1
        assert len(tracked(source)) == len(FORUM_CATEGORIES)


class TestProviderRequests:
    @pytest.mark.parametrize(
        "data",
        [
            {"track_all": "1"},
            {"track_all": "1", "search_channels": "Dev"},
            {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/events/6", "c/staff/4"]},
            {"track_channel_id": "c/dev/2"},
        ],
        ids=["all", "all-matching", "selected", "single"],
    )
    def test_the_channel_list_is_fetched_once(self, owner_client, forum, source, channels_url, data):
        owner_client.post(channels_url, data)

        assert forum.get_channels_calls == 1


class TestMessages:
    def test_one_message_names_a_few_added_channels(self, owner_client, forum, source, channels_url):
        response = owner_client.post(
            channels_url,
            {"track_selected": "1", "track_channel_ids": ["c/dev/2", "c/events/6"]},
        )

        success = texts_of(response, "success")
        assert success == [
            "2 channels have been added to your community tracker, and will appear in the "
            "next import: <b>Developers</b>, <b>Events</b>"
        ]

    def test_one_message_counts_many_added_channels(self, owner_client, monkeypatch, source, channels_url):
        many = [{"id": f"c/{n}", "name": f"Category {n}", "topic": "", "count": n} for n in range(12)]
        monkeypatch.setitem(ConnectionManager.CONNECTOR_PLUGINS, CONNECTOR, ForumPlugin(many))

        response = owner_client.post(channels_url, {"track_all": "1"})

        success = texts_of(response, "success")
        assert success == [
            "12 channels have been added to your community tracker, and will appear in the next import."
        ]

    def test_one_warning_lists_every_private_channel(self, owner_client, forum, source, channels_url):
        response = owner_client.post(channels_url, {"track_all": "1"})

        warnings = texts_of(response, "warning")
        assert len(warnings) == 1
        assert "<b>Staff</b>" in warnings[0]
        assert "<b>Moderators</b>" in warnings[0]
        assert "Announcements" not in warnings[0]
        assert len(texts_of(response, "success")) == 1

    def test_identical_plugin_warnings_are_shown_once(self, owner_client, monkeypatch, source, channels_url):
        plugin = ForumPlugin(FORUM_CATEGORIES[:3], warning="Only track categories that belong to your community.")
        monkeypatch.setitem(ConnectionManager.CONNECTOR_PLUGINS, CONNECTOR, plugin)

        response = owner_client.post(channels_url, {"track_all": "1"})

        assert texts_of(response, "warning") == ["Only track categories that belong to your community."]

    def test_names_are_shown_as_text(self, owner_client, monkeypatch, source, channels_url):
        odd = [
            {"id": "c/1", "name": "<i>Tips</i> & tricks", "topic": "", "count": 2},
            {"id": "c/2", "name": "<b>Secret</b>", "topic": "", "count": 1, "is_private": True},
        ]
        monkeypatch.setitem(ConnectionManager.CONNECTOR_PLUGINS, CONNECTOR, ForumPlugin(odd))

        response = owner_client.post(channels_url, {"track_all": "1"})

        everything = " ".join(text for _, text in messages_of(response))
        assert "&lt;i&gt;Tips&lt;/i&gt; &amp; tricks" in everything
        assert "&lt;b&gt;Secret&lt;/b&gt;" in everything
        assert "<i>Tips</i>" not in everything
        assert "<b>Secret</b>" not in everything


class TestAddOne:
    def test_the_add_button_still_adds_one_channel(self, owner_client, forum, source, channels_url):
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
        response = owner_client.post(channels_url, {"track_channel_id": "c/staff/4"})

        assert tracked(source) == {"c/staff/4"}
        warnings = texts_of(response, "warning")
        assert len(warnings) == 1
        assert "<b>Staff</b> is a private channel" in warnings[0]

    def test_an_unlisted_id_is_not_added(self, owner_client, forum, source, channels_url):
        owner_client.post(channels_url, {"track_channel_id": "c/made-up/99"})

        assert tracked(source) == set()


class TestPage:
    def test_untracked_channels_have_labelled_checkboxes(self, owner_client, forum, source, channels_url):
        Channel.objects.create(source=source, origin_id="c/dev/2", name="Developers")

        content = owner_client.get(channels_url).content.decode()

        assert 'name="track_channel_ids" value="c/events/6"' in content
        assert 'name="track_channel_ids" value="c/dev/2"' not in content
        assert "Select Events" in content
        assert 'name="track_selected"' in content
        assert 'name="track_all"' in content
        assert 'id="select_all_channels"' in content
