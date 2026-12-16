from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('nodes', '0010_managednode_google_probe_state'),
    ]

    operations = [
        migrations.AddField(
            model_name='managednode',
            name='bt_probe_state',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
