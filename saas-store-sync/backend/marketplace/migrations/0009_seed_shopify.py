from django.db import migrations


def seed_shopify(apps, schema_editor):
    Marketplace = apps.get_model('marketplace', 'Marketplace')
    Marketplace.objects.get_or_create(code='shopify', defaults={'name': 'Shopify'})


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('marketplace', '0008_seed_temu'),
    ]

    operations = [
        migrations.RunPython(seed_shopify, noop),
    ]
