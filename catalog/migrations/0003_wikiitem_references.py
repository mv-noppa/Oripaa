from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_wikiitem_local_identifier")]
    operations = [
        migrations.AddField(
            model_name="wikiitem",
            name="references",
            field=models.JSONField(blank=True, default=list),
        )
    ]
