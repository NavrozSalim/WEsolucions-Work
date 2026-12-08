from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('listings', '0024_ordervendorpo_ordervendorpo_unique_order_vendor_po'),
    ]

    operations = [
        migrations.AddField(
            model_name='ordervendorpo',
            name='vendor_reference',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AddField(
            model_name='ordervendorpo',
            name='tracking_number',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AddField(
            model_name='ordervendorpo',
            name='carrier',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
    ]
