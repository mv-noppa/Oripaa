from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0009_wikiitem_wikipedia_update_excluded")]

    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="wikidata_creation_failure_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
