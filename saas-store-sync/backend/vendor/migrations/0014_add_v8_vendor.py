from django.db import migrations


def seed_v8(apps, schema_editor):
    Vendor = apps.get_model("vendor", "Vendor")
    Vendor.objects.get_or_create(code="v8", defaults={"name": "V8"})


def unseed_v8(apps, schema_editor):
    Vendor = apps.get_model("vendor", "Vendor")
    Product = apps.get_model("products", "Product")
    vendor_qs = Vendor.objects.filter(code="v8")
    for vendor in vendor_qs:
        attached = Product.objects.filter(vendor_id=vendor.id).count()
        if attached:
            raise RuntimeError(
                f"Cannot remove Vendor 'V8' ({vendor.id}): {attached} product(s) still attached."
            )
    vendor_qs.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("vendor", "0013_add_wallkoala_vendor"),
        ("products", "0009_store_orphan_retention"),
    ]

    operations = [
        migrations.RunPython(seed_v8, unseed_v8),
    ]
