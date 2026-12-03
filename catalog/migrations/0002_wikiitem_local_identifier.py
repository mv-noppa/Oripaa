import uuid

from django.db import migrations, models


def assign_identifiers(apps, schema_editor):
    WikiItem = apps.get_model("catalog", "WikiItem")
    for item in WikiItem.objects.filter(local_identifier__isnull=True).iterator():
        item.local_identifier = uuid.uuid4()
        item.save(update_fields=["local_identifier"])


class Migration(migrations.Migration):
    dependencies = [("catalog", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="local_identifier",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.RunPython(assign_identifiers, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="wikiitem",
            name="local_identifier",
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
    ]
