from django.db import migrations, models


def mark_existing_local_creations(apps, schema_editor):
    WikiItem = apps.get_model("catalog", "WikiItem")
    for item in WikiItem.objects.exclude(wikidata_url=""):
        links = item.raw_data.get("_linkit", {}) if isinstance(item.raw_data, dict) else {}
        if not links.get("WD") and not links.get("Wikidata"):
            item.wikidata_created_locally = True
            item.save(update_fields=["wikidata_created_locally"])


class Migration(migrations.Migration):
    dependencies = [("catalog", "0005_remove_unwanted_wikidata_properties")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="wikidata_created_locally",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_existing_local_creations, migrations.RunPython.noop),
    ]
