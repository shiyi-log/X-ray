from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('subscriptions', '0006_subscriptionpool_and_subscription_pool'),
    ]

    operations = [
        migrations.AlterField(
            model_name='accessprofile',
            name='name',
            field=models.CharField(max_length=120),
        ),
        migrations.AddConstraint(
            model_name='accessprofile',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'ACTIVE')), fields=('name',), name='unique_active_profile_name'),
        ),
    ]
