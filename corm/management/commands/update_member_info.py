from django.core.management.base import BaseCommand, CommandError
import datetime
import re
import string
from corm.models import Contact, Community, Source, ConnectionManager
from corm.plugins import AuthCheckInconclusive, AuthenticationFailed

class Command(BaseCommand):
    help = 'Import Identity details from their Source'

    def add_arguments(self, parser):
        parser.add_argument('--community', dest='community_id', type=int)
        parser.add_argument('--source', dest='source_id', type=int)
        parser.add_argument('--connector', dest='connector', type=str)

    def handle(self, *args, **options):

      identities = Contact.objects.filter(source__enabled=True, source__community__status=Community.ACTIVE)
      verbosity = options.get('verbosity')

      community_id = options.get('community_id')
      source_id = options.get('source_id')
      connector = options.get('connector')

      if community_id:
          community = Community.objects.get(id=community_id)
          print("Using Community: %s" % community.name)
          identities = identities.filter(source__community=community)

      if source_id:
          source = Source.objects.get(id=source_id)
          print("Using Source: %s" % source.name)
          identities = identities.filter(source=source)

      if connector:
          print("Using Connector: %s" % ConnectionManager.display_name(connector))
          identities = identities.filter(source__connector=connector)

      print("Updating info from %s identities" % identities.count())
      importer_cache = {}
      signed_out = set()
      for ident in identities:
          if ident.source.connector not in ConnectionManager.CONNECTOR_PLUGINS:
            continue
          if ident.source_id in signed_out:
            continue

          importer = importer_cache.get(ident.source.id)
          plugin = ConnectionManager.CONNECTOR_PLUGINS[ident.source.connector]
          try:
              if importer is None:
                  importer = plugin.get_source_importer(ident.source)
                  importer.verbosity = verbosity
                  importer_cache[ident.source.id] = importer
              importer.update_identity(ident)
              # Connector code may have caught the refusal and carried on.
              importer.raise_auth_failure()
          except AuthenticationFailed as e:
              # The rest of this source's identities would be refused too.
              signed_out.add(ident.source_id)
              ident.source.record_auth(Source.AUTH_FAILING, e.message)
              print(f"Stopped updating identities from {ident.source}: {e}")
          except AuthCheckInconclusive as e:
              # The sign-in could not be renewed just now; the next run tries again.
              signed_out.add(ident.source_id)
              print(f"Skipped updating identities from {ident.source}: {e}")