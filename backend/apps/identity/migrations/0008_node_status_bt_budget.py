from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('identity', '0007_dailyrestartsuccesscursor'),
    ]

    operations = [
        migrations.AddField(
            model_name='nodestatussyncsetting',
            name='bt_budget',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
