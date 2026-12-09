import datetime

import pytest

from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from corm.models import Conversation, Hyperlink
from corm.plugins import PluginImporter

pytestmark = pytest.mark.django_db

LONG_PATH = "/files/" + "a" * 250 + "/report.pdf"
LONG_URL = (
    "https://docs.example.com"
    + LONG_PATH
    + "?utm_source=chat&token="
    + "b" * 400
)


def import_message(tenant, content, origin_id="message-1"):
    importer = PluginImporter(tenant.source)
    return importer.make_conversation(
        origin_id=origin_id,
        channel=tenant.channel,
        speaker=tenant.member,
        content=content,
        tstamp=datetime.datetime.utcnow(),
    )


def test_a_very_long_link_is_recorded_with_its_message(acme):
    """A link longer than a usual URL is kept in full, not dropped."""
    assert len(LONG_PATH) > 200 and len(LONG_URL) > 500

    conversation = import_message(acme, f"The report is at {LONG_URL} for everyone")

    link = conversation.links.get()
    assert link.url == LONG_URL
    assert link.path == LONG_PATH
    assert link.host == "docs.example.com"
    assert link.content_type == "Document"
    assert Conversation.objects.filter(origin_id="message-1").exists()


def test_a_normal_link_is_recorded_as_before(acme):
    conversation = import_message(
        acme, "See https://www.example.com/guide/start.html and have fun"
    )

    link = conversation.links.get()
    assert (link.url, link.host, link.path, link.content_type) == (
        "https://www.example.com/guide/start.html",
        "example.com",
        "/guide/start.html",
        "Webpage",
    )


def test_the_same_link_in_two_messages_is_recorded_once(acme):
    first = import_message(acme, f"Read {LONG_URL}", origin_id="message-1")
    second = import_message(acme, f"Again: {LONG_URL}", origin_id="message-2")

    assert first.links.get() == second.links.get()
    assert Hyperlink.objects.filter(community=acme.community).count() == 1


def test_a_link_that_cannot_be_recorded_does_not_stop_the_import(acme):
    """The message, its other links and later database work all carry on."""
    bad_host = "x" * 300 + ".example.com"

    conversation = import_message(
        acme,
        f"Broken http://{bad_host}/page and working https://example.org/ok",
    )

    assert [link.url for link in conversation.links.all()] == [
        "https://example.org/ok"
    ]
    assert Conversation.objects.filter(pk=conversation.pk).exists()
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")


@pytest.mark.django_db(transaction=True)
class TestLongLinksMigration:
    BEFORE = [("corm", "0158_deployment_choices")]
    AFTER = [("corm", "0159_hyperlink_long_links")]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        executor.loader.build_graph()
        return executor.loader.project_state(targets).apps

    @pytest.fixture(autouse=True)
    def back_to_the_latest_migrations(self):
        yield
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_links_are_kept_when_the_columns_widen(self, acme):
        old_apps = self.migrate(self.BEFORE)
        OldHyperlink = old_apps.get_model("corm", "Hyperlink")
        link = OldHyperlink.objects.create(
            community_id=acme.community.id,
            url="https://example.com/guide/start.html",
            host="example.com",
            path="/guide/start.html",
            content_type="Webpage",
        )

        self.migrate(self.AFTER)

        kept = Hyperlink.objects.get(pk=link.pk)
        assert (kept.url, kept.host, kept.path, kept.content_type) == (
            "https://example.com/guide/start.html",
            "example.com",
            "/guide/start.html",
            "Webpage",
        )
        kept.url, kept.path = LONG_URL, LONG_PATH
        kept.save()
        assert Hyperlink.objects.get(pk=link.pk).url == LONG_URL

    def test_going_back_shortens_links_to_fit_the_old_columns(self, acme):
        long_path = "/" + "p" * 600
        long_link = Hyperlink.objects.create(
            community=acme.community,
            url="https://example.com" + long_path,
            host="example.com",
            path=long_path,
        )
        short_link = Hyperlink.objects.create(
            community=acme.community,
            url="https://example.com/short",
            host="example.com",
            path="/short",
        )

        old_apps = self.migrate(self.BEFORE)

        OldHyperlink = old_apps.get_model("corm", "Hyperlink")
        shortened = OldHyperlink.objects.get(pk=long_link.pk)
        assert shortened.url == ("https://example.com" + long_path)[:200]
        assert shortened.path == long_path[:512]
        unchanged = OldHyperlink.objects.get(pk=short_link.pk)
        assert (unchanged.url, unchanged.path) == ("https://example.com/short", "/short")
