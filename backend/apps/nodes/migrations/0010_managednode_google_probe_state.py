from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("nodes", "0009_managednode_usage_sync_lease")]

    operations = [
        migrations.AddField(
            model_name="managednode",
            name="google_probe_state",
            field=models.JSONField(default=dict, db_default={}, blank=True),
        ),
    ]
