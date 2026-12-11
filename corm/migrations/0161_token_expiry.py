from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("corm", "0160_source_auth_alerted"),
    ]

    operations = [
        migrations.AddField(
            model_name="source",
            name="auth_refresh",
            field=models.CharField(blank=True, max_length=1024, null=True),
        ),
        migrations.AddField(
            model_name="source",
            name="auth_expires",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="userauthcredentials",
            name="auth_expires",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
