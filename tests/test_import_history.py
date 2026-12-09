import datetime

import pytest

from corm.models import Channel, Source
from corm.plugins import PluginImporter

pytestmark = pytest.mark.django_db


class RecordingImporter(PluginImporter):
    """Imports nothing, but notes the window it was asked for and when it ran."""

    def __init__(self, source, fail=False):
        super().__init__(source)
        self.fail = fail
        self.windows = []
        self.started = None

    def import_channel(self, channel, from_date, full_import=False):
        self.started = datetime.datetime.utcnow()
        self.windows.append(from_date)
        if self.fail:
            raise RuntimeError("The service is not answering")


def add_channel(community, **fields):
    source = Source.objects.create(
        community=community,
        connector="corm.plugins.null",
        name="Forum",
        auth_secret="not-used",
    )
    return Channel.objects.create(
        source=source, name="general", origin_id="general", **fields
    )


def test_the_next_import_starts_from_when_this_one_started(acme):
    """Anything posted while an import runs is picked up by the one after it."""
    channel = add_channel(
        acme.community,
        first_import=datetime.datetime.utcnow() - datetime.timedelta(days=10),
        last_import=datetime.datetime.utcnow() - datetime.timedelta(hours=1),
    )
    importer = RecordingImporter(channel.source)

    importer.run()

    channel.refresh_from_db()
    assert channel.import_failed_message is None
    assert channel.last_import <= importer.started


def test_a_failed_first_import_is_retried_over_the_whole_history(acme, settings):
    """A first import that fails does not leave the next run to import only the last hour."""
    settings.MAX_IMPORT_HISTORY_DAYS = 45
    channel = add_channel(acme.community)

    RecordingImporter(channel.source, fail=True).run()
    retry = RecordingImporter(channel.source)
    retry.run()

    channel.refresh_from_db()
    assert channel.first_import is not None
    assert retry.windows[0] < datetime.datetime.utcnow() - datetime.timedelta(days=44)
    assert channel.oldest_import == retry.windows[0]


def test_a_failed_full_import_leaves_the_incremental_import_where_it_was(acme, monkeypatch):
    """A backfill that fails part way does not move the incremental import past what it missed."""
    monkeypatch.setattr("corm.plugins.sleep", lambda seconds: None)
    three_days_ago = datetime.datetime.utcnow() - datetime.timedelta(days=3)
    channel = add_channel(
        acme.community,
        first_import=datetime.datetime.utcnow() - datetime.timedelta(days=10),
        last_import=three_days_ago,
    )
    backfill = RecordingImporter(channel.source, fail=True)
    backfill.full_import = True

    backfill.run()

    channel.refresh_from_db()
    assert channel.import_failed_attempts == 1
    assert channel.last_import == three_days_ago
