import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('stores', '0045_auto_buy_vendor_schedule'),
        ('catalog', '0034_scrape_run_per_vendor'),
    ]

    operations = [
        migrations.CreateModel(
            name='TemporaryOfsUpload',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('original_filename', models.CharField(blank=True, default='', max_length=255)),
                ('source_file', models.FileField(max_length=500, upload_to='temporary_ofs/%Y/%m/')),
                ('uploaded_at', models.DateTimeField(auto_now=True)),
                ('store', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='temporary_ofs_upload', to='stores.store')),
                ('user', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'catalog_temporaryofsupload',
            },
        ),
        migrations.CreateModel(
            name='TemporaryOfsSku',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('sku_key', models.CharField(max_length=255)),
                ('sku', models.CharField(max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('store', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='temporary_ofs_skus', to='stores.store')),
            ],
            options={
                'db_table': 'catalog_temporaryofssku',
                'indexes': [models.Index(fields=['store', 'sku_key'], name='cat_ofs_store_sku')],
            },
        ),
        migrations.AddConstraint(
            model_name='temporaryofssku',
            constraint=models.UniqueConstraint(fields=('store', 'sku_key'), name='uq_ofs_store_sku'),
        ),
    ]
