from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0008_enable_sqlite_wal")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="wikipedia_update_excluded",
            field=models.BooleanField(default=False),
        )
    ]
