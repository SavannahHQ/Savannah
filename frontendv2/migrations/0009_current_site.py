from urllib.parse import urlparse

from django.conf import settings
from django.core.management.color import no_style
from django.db import migrations


def add_current_site(apps, schema_editor):
    """Add the site that SITE_ID names, if the table has no row with that id.

    Site domains are unique, so a host name another row already has is skipped,
    as is one too long for the domain column.
    """
    site_id = getattr(settings, "SITE_ID", None)
    if site_id is None:
        return
    Site = apps.get_model("sites", "Site")
    sites = Site.objects.using(schema_editor.connection.alias)
    if sites.filter(pk=site_id).exists():
        return
    taken = set(sites.values_list("domain", flat=True))
    candidates = [
        getattr(settings, "SITE_DOMAIN", ""),
        urlparse(getattr(settings, "SITE_ROOT", "")).hostname,
        "example.com",
    ]
    max_domain = Site._meta.get_field("domain").max_length
    domain = next(
        (
            candidate
            for candidate in candidates
            if candidate and len(candidate) <= max_domain and candidate not in taken
        ),
        f"site-{site_id}.example.com",
    )
    max_name = Site._meta.get_field("name").max_length
    name = (getattr(settings, "SITE_NAME", "") or domain)[:max_name]
    sites.create(pk=site_id, domain=domain, name=name)
    # The row was given its id, so move the id sequence past it, as
    # django.contrib.sites does when it adds example.com.
    connection = schema_editor.connection
    sequence_sql = connection.ops.sequence_reset_sql(no_style(), [Site])
    if sequence_sql:
        with connection.cursor() as cursor:
            for command in sequence_sql:
                cursor.execute(command)


class Migration(migrations.Migration):
    dependencies = [
        ("frontendv2", "0008_auto_20220303_1620"),
        ("sites", "0002_alter_domain_unique"),
    ]

    operations = [
        migrations.RunPython(add_current_site, migrations.RunPython.noop),
    ]
