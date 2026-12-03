from django.db import migrations


EXCLUDED_PROPERTIES = {"P2671", "P3711"}


def remove_properties(apps, schema_editor):
    WikiItem = apps.get_model("catalog", "WikiItem")
    for item in WikiItem.objects.exclude(wikidata_data={}):
        data = item.wikidata_data
        properties = data.get("properties", [])
        filtered = [prop for prop in properties if prop.get("id") not in EXCLUDED_PROPERTIES]
        if len(filtered) != len(properties):
            data["properties"] = filtered
            item.wikidata_data = data
            item.save(update_fields=["wikidata_data"])


class Migration(migrations.Migration):
    dependencies = [("catalog", "0004_wikiitem_wikidata_data")]
    operations = [migrations.RunPython(remove_properties, migrations.RunPython.noop)]
