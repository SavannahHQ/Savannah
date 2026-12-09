from django.db import migrations, models
from django.db.models.functions import Length, Substr

OLD_URL_LENGTH = 200
OLD_PATH_LENGTH = 512


def shorten_long_links(apps, schema_editor):
    """Going back, cut links down to the old column sizes so the columns can shrink."""
    Hyperlink = apps.get_model('corm', 'Hyperlink')
    Hyperlink.objects.annotate(url_length=Length('url')).filter(
        url_length__gt=OLD_URL_LENGTH
    ).update(url=Substr('url', 1, OLD_URL_LENGTH))
    Hyperlink.objects.annotate(path_length=Length('path')).filter(
        path_length__gt=OLD_PATH_LENGTH
    ).update(path=Substr('path', 1, OLD_PATH_LENGTH))
    if schema_editor.connection.vendor == 'postgresql':
        # PostgreSQL won't alter a table with deferred checks still queued from the
        # updates above, so run them now.
        schema_editor.execute('SET CONSTRAINTS ALL IMMEDIATE')


class Migration(migrations.Migration):

    dependencies = [
        ('corm', '0158_deployment_choices'),
    ]

    # Changing varchar to text in PostgreSQL keeps the existing rows as they are,
    # without rewriting the table.
    operations = [
        migrations.AlterField(
            model_name='hyperlink',
            name='url',
            field=models.TextField(),
        ),
        migrations.AlterField(
            model_name='hyperlink',
            name='path',
            field=models.TextField(),
        ),
        # Last in the list, so that going back it runs before the columns shrink.
        migrations.RunPython(migrations.RunPython.noop, shorten_long_links),
    ]
