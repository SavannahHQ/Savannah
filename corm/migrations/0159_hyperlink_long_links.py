from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('corm', '0158_deployment_choices'),
    ]

    # Changing varchar to text in PostgreSQL keeps the existing rows as they are,
    # without rewriting the table. Going back, the cast to varchar(n) cuts longer
    # values down to the old sizes.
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
    ]
