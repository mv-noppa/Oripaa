from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0006_wikiitem_wikidata_created_locally")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="source_review",
            field=models.JSONField(blank=True, default=dict),
        )
    ]
