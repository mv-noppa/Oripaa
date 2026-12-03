from django.db import migrations


def enable_sqlite_wal(apps, schema_editor):
    if schema_editor.connection.vendor != "sqlite":
        return
    with schema_editor.connection.cursor() as cursor:
        # WAL lets readers and one writer proceed concurrently. This matters
        # because Wikidata previews perform slow network reads while another
        # browser tab may save a local source review.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("catalog", "0007_wikiitem_source_review")]
    operations = [migrations.RunPython(enable_sqlite_wal, migrations.RunPython.noop)]
