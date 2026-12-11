from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("corm", "0159_source_auth_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="source",
            name="auth_alerted",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
