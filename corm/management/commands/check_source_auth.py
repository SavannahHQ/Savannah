import argparse
import math
import time

from django.core.management.base import BaseCommand, CommandError

from corm.email import one_line
from corm.models import Community, Source
from corm.plugins import (
    AUTH_KIND_KEY,
    AUTH_KIND_OAUTH,
    CHECK_INCONCLUSIVE,
    check_source_auth,
)

SIGNED_IN_KINDS = (AUTH_KIND_OAUTH, AUTH_KIND_KEY)


def pause_seconds(value):
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a number of seconds"
        ) from None
    if not (math.isfinite(seconds) and seconds >= 0):
        raise argparse.ArgumentTypeError("the pause must be zero or more seconds")
    return seconds


class Command(BaseCommand):
    help = (
        "Check that every enabled source can still sign in to its service, with one "
        "request each, and tell the managers about any that has started failing."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--community",
            dest="community_id",
            type=int,
            help="Only check this community's sources.",
        )
        parser.add_argument(
            "--source", dest="source_id", type=int, help="Only check this source."
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the sources that would be checked, without checking them.",
        )
        parser.add_argument(
            "--pause",
            type=pause_seconds,
            default=1.0,
            help="Seconds to wait between sources (default 1).",
        )

    def handle(self, *args, **options):
        sources = (
            Source.objects.filter(enabled=True, community__status=Community.ACTIVE)
            .select_related("community")
            .order_by("pk")
        )
        if options["community_id"]:
            sources = sources.filter(community_id=options["community_id"])
        if options["source_id"]:
            sources = sources.filter(pk=options["source_id"])

        checked = errors = 0
        for source in sources:
            if source.plugin is None or source.auth_kind not in SIGNED_IN_KINDS:
                continue
            label = (
                f"{one_line(source.name)} ({source.connector_name}, source {source.pk})"
            )
            if options["dry_run"]:
                self.stdout.write(f"Would check {label}")
                continue
            if checked:
                time.sleep(options["pause"])
            checked += 1
            try:
                outcome, _reason = check_source_auth(source)
            except Exception as e:  # noqa: BLE001 - report it and go on to the next source
                errors += 1
                self.stderr.write(f"Could not check {label}: {type(e).__name__}")
                continue
            if outcome == Source.AUTH_OK:
                result = "working"
            elif outcome == Source.AUTH_FAILING:
                result = "failing"
            elif outcome == CHECK_INCONCLUSIVE:
                result = "could not tell"
            else:
                result = outcome
            self.stdout.write(f"{label}: {result}")

        if errors:
            raise CommandError(f"{errors} source(s) could not be checked")
