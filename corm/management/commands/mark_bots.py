from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.db.models.functions import Lower, Trim

from corm.bots import bot_contact_filter
from corm.models import Community, Contact, Member


class Command(BaseCommand):
    help = (
        "Mark as bots the community members whose identities show they are bots, "
        "or who are in their community's known bots list. Members are updated in "
        "bulk, so no Member.updated webhooks are sent (imports still send them)"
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
                raise CommandError(f"There is no community {community_id}")
        else:
            communities = Community.objects.filter(status=Community.ACTIVE)

        total = 0
        for community in communities:
            candidates = self.candidates(community)
            for member_id, name in candidates:
                verb = "Would mark" if dry_run else "Marking"
                self.stdout.write(
                    f"{verb} {name} (member {member_id}) in {community.name} as a bot"
                )
            if dry_run:
                total += len(candidates)
            else:
                # Only members still in the Community role with detection on are
                # changed, whatever an import or a manager did since they were found.
                total += Member.objects.filter(
                    pk__in=[member_id for member_id, _ in candidates],
                    role=Member.COMMUNITY,
                    auto_update_role=True,
                ).update(role=Member.BOT)
        verb = "Would mark" if dry_run else "Marked"
        self.stdout.write(f"{verb} {total} member(s) as bots")

    def candidates(self, community):
        """The ids and names of the members of a community to mark as bots."""
        known_bots = community.known_bot_names
        contacts = Contact.objects.filter(member__community=community).annotate(
            known=Lower(Trim("detail"))
        )
        bot_contacts = contacts.filter(
            bot_contact_filter() | Q(known__in=known_bots)
        ).values("member_id")
        members = (
            Member.objects.filter(
                community=community, role=Member.COMMUNITY, auto_update_role=True
            )
            .annotate(known=Lower(Trim("name")))
            .filter(Q(id__in=bot_contacts) | Q(known__in=known_bots))
            .order_by("id")
        )
        return list(members.values_list("id", "name"))
