from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0007_active_profile_name")]

    operations = [
        migrations.AddField(
            model_name="subscriptiontoken",
            name="encrypted_token",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
