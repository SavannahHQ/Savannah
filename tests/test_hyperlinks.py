import datetime

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from corm.models import Conversation, Hyperlink
from corm.plugins import MAX_LINK_LENGTH, PluginImporter

pytestmark = pytest.mark.django_db

LONG_PATH = "/files/" + "a" * 250 + "/report.pdf"
LONG_URL = (
    "https://docs.example.com" + LONG_PATH + "?utm_source=chat&token=" + "b" * 400
)


def import_message(tenant, content, origin_id="message-1", importer=None):
    importer = importer or PluginImporter(tenant.source)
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


def test_a_link_longer_than_the_limit_is_skipped(acme):
    huge = "https://example.com/" + "z" * MAX_LINK_LENGTH

    conversation = import_message(acme, f"Huge {huge} and https://example.org/ok")

    assert [link.url for link in conversation.links.all()] == ["https://example.org/ok"]
    assert not Hyperlink.objects.filter(host="example.com").exists()


def test_a_database_error_on_one_link_leaves_the_import_usable(acme, monkeypatch):
    """A failed statement for one link does not abort the import's transaction."""
    real_make_hyperlink = PluginImporter.make_hyperlink
    failed = []

    def fail_first_link(importer, link):
        if not failed:
            failed.append(link)
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")
        return real_make_hyperlink(importer, link)

    monkeypatch.setattr(PluginImporter, "make_hyperlink", fail_first_link)

    conversation = import_message(
        acme, "First https://example.com/one then https://example.org/two"
    )

    assert failed == ["https://example.com/one"]
    assert [link.url for link in conversation.links.all()] == [
        "https://example.org/two"
    ]
    assert Conversation.objects.filter(pk=conversation.pk).exists()


def test_a_link_that_failed_to_attach_is_recorded_on_the_next_message(
    acme, monkeypatch
):
    """The importer does not keep reusing a link that was rolled back."""
    manager = Conversation.links.related_manager_cls
    real_add = manager.add
    failed = []

    def fail_once(self, *objs, **kwargs):
        if not failed:
            failed.append(objs)
            raise DatabaseError("could not attach the link")
        return real_add(self, *objs, **kwargs)

    monkeypatch.setattr(manager, "add", fail_once)
    importer = PluginImporter(acme.source)
    url = "https://example.com/guide"

    first = import_message(acme, f"See {url}", "message-1", importer)
    second = import_message(acme, f"See {url}", "message-2", importer)

    assert failed
    assert not first.links.exists()
    link = second.links.get()
    assert link.url == url
    assert Hyperlink.objects.filter(pk=link.pk, url=url).exists()


def test_a_failed_link_is_reported_by_host_only(acme, capsys):
    importer = PluginImporter(acme.source)
    importer.verbosity = 1
    bad_host = "x" * 300 + ".example.com"

    import_message(
        acme, f"Broken http://{bad_host}/files/report.pdf?signature=abc123", importer=importer
    )

    output = capsys.readouterr().out
    assert f"Failed to record link to {bad_host}: DataError" in output
    assert "abc123" not in output


def test_a_link_that_cannot_be_recorded_does_not_stop_the_import(acme):
    bad_host = "x" * 300 + ".example.com"

    conversation = import_message(
        acme,
        f"Broken http://{bad_host}/page and working https://example.org/ok",
    )

    assert [link.url for link in conversation.links.all()] == ["https://example.org/ok"]


@pytest.mark.django_db(transaction=True)
def test_a_link_that_cannot_be_recorded_outside_a_transaction(acme):
    """Imports that run without a surrounding transaction behave the same way."""
    bad_host = "x" * 300 + ".example.com"

    conversation = import_message(
        acme,
        f"Broken http://{bad_host}/page and working https://example.org/ok",
    )

    assert [link.url for link in conversation.links.all()] == ["https://example.org/ok"]
    assert not Hyperlink.objects.filter(host=bad_host).exists()
    assert Conversation.objects.filter(pk=conversation.pk).exists()


@pytest.mark.django_db(transaction=True)
class TestLongLinksMigration:
    BEFORE = (("corm", "0158_deployment_choices"),)
    AFTER = (("corm", "0159_hyperlink_long_links"),)

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(list(targets))
        executor.loader.build_graph()
        return executor.loader.project_state(list(targets)).apps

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
        assert (unchanged.url, unchanged.path) == (
            "https://example.com/short",
            "/short",
        )
