from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="WikiList",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=300)),
                ("source_url", models.URLField(max_length=1000, unique=True)),
                ("section", models.CharField(blank=True, max_length=300)),
                ("table_count", models.PositiveIntegerField(default=0)),
                ("item_count", models.PositiveIntegerField(default=0)),
                ("imported_at", models.DateTimeField(auto_now=True)),
                ("checks", models.JSONField(blank=True, default=dict)),
            ],
            options={"ordering": ["title"]},
        ),
        migrations.CreateModel(
            name="WikiItem",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source_index", models.PositiveIntegerField()),
                ("table_number", models.PositiveIntegerField(default=1)),
                ("name", models.CharField(blank=True, db_index=True, max_length=500)),
                ("place", models.CharField(blank=True, max_length=500)),
                ("area", models.CharField(blank=True, db_index=True, max_length=300)),
                ("artist", models.CharField(blank=True, max_length=500)),
                ("year", models.CharField(blank=True, max_length=100)),
                ("coordinates", models.CharField(blank=True, max_length=200)),
                ("latitude", models.FloatField(blank=True, null=True)),
                ("longitude", models.FloatField(blank=True, null=True)),
                ("article_url", models.URLField(blank=True, max_length=1000)),
                ("wikidata_url", models.URLField(blank=True, max_length=1000)),
                ("image_url", models.URLField(blank=True, max_length=1000)),
                ("raw_data", models.JSONField(default=dict)),
                ("wiki_list", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="items", to="catalog.wikilist")),
            ],
            options={
                "ordering": ["source_index"],
                "constraints": [models.UniqueConstraint(fields=("wiki_list", "source_index"), name="unique_item_source_index")],
            },
        ),
    ]
