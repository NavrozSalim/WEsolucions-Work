from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('discovery', '0006_listingexport'),
    ]

    operations = [
        migrations.AddField(
            model_name='listingexport',
            name='options',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
