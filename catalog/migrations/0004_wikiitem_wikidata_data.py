from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0003_wikiitem_references")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="wikidata_data",
            field=models.JSONField(blank=True, default=dict),
        )
    ]
