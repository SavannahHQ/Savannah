from django.core.management.base import BaseCommand, CommandError

from corm.bots import apply_bot_role, contact_is_bot, is_known_bot
from corm.models import Community, Member


class Command(BaseCommand):
    help = (
        "Mark as bots the community members whose identities show they are bots, "
        "or who are in their community's known bots list"
    )

    def add_arguments(self, parser):
        parser.add_argument("--community", dest="community_id", type=int)
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the members that would be marked, without changing them",
        )

    def handle(self, *args, **options):
        community_id = options.get("community_id")
        dry_run = options.get("dry_run")
        if community_id:
            communities = Community.objects.filter(id=community_id)
            if not communities.exists():
                raise CommandError("There is no community %s" % community_id)
        else:
            communities = Community.objects.filter(status=Community.ACTIVE)

        verb = "Would mark" if dry_run else "Marked"
        total = 0
        for community in communities:
            known_bots = community.known_bot_names
            members = (
                Member.objects.filter(
                    community=community,
                    role=Member.COMMUNITY,
                    auto_update_role=True,
                )
                .prefetch_related("contact_set__source")
                .order_by("id")
            )
            for member in members:
                contacts = list(member.contact_set.all())
                if not (
                    any(contact_is_bot(contact) for contact in contacts)
                    or is_known_bot(
                        known_bots,
                        member.name,
                        *(contact.detail for contact in contacts),
                    )
                ):
                    continue
                if not dry_run:
                    apply_bot_role(member)
                total += 1
                self.stdout.write(
                    "%s %s (member %s) in %s as a bot"
                    % (verb, member.name, member.id, community.name)
                )
        self.stdout.write("%s %s member(s) as bots" % (verb, total))
