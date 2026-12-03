import re
import uuid

from django.db import models


class WikiList(models.Model):
    title = models.CharField(max_length=300)
    source_url = models.URLField(max_length=1000, unique=True)
    section = models.CharField(max_length=300, blank=True)
    table_count = models.PositiveIntegerField(default=0)
    item_count = models.PositiveIntegerField(default=0)
    imported_at = models.DateTimeField(auto_now=True)
    checks = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class WikiItem(models.Model):
    wiki_list = models.ForeignKey(WikiList, on_delete=models.CASCADE, related_name="items")
    local_identifier = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    source_index = models.PositiveIntegerField()
    table_number = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=500, blank=True, db_index=True)
    place = models.CharField(max_length=500, blank=True)
    area = models.CharField(max_length=300, blank=True, db_index=True)
    artist = models.CharField(max_length=500, blank=True)
    year = models.CharField(max_length=100, blank=True)
    coordinates = models.CharField(max_length=200, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    article_url = models.URLField(max_length=1000, blank=True)
    wikidata_url = models.URLField(max_length=1000, blank=True)
    wikidata_data = models.JSONField(default=dict, blank=True)
    wikidata_created_locally = models.BooleanField(default=False)
    wikidata_creation_failure_count = models.PositiveSmallIntegerField(default=0)
    wikipedia_update_excluded = models.BooleanField(default=False)
    source_review = models.JSONField(default=dict, blank=True)
    image_url = models.URLField(max_length=1000, blank=True)
    references = models.JSONField(default=list, blank=True)
    raw_data = models.JSONField(default=dict)

    class Meta:
        ordering = ["source_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["wiki_list", "source_index"], name="unique_item_source_index"
            )
        ]

    def __str__(self):
        return self.name or f"Rivi {self.source_index}"

    @property
    def wikidata_qid(self):
        """Return the Wikidata identifier stored for this artwork."""
        qid = str(self.wikidata_data.get("id", ""))
        if re.fullmatch(r"Q\d+", qid, re.IGNORECASE):
            return qid.upper()
        match = re.search(
            r"(?:/wiki/|Special:EntityData/)(Q\d+)", self.wikidata_url, re.IGNORECASE
        )
        return match.group(1).upper() if match else ""

    @property
    def wikipedia_wikidata_qid(self):
        for key in ("WD", "Wikidata"):
            for url in self.raw_data.get("_linkit", {}).get(key, []):
                match = re.search(r"(?:/wiki/|Special:EntityData/)(Q\d+)", url, re.IGNORECASE)
                if match:
                    return match.group(1).upper()
        return ""

    @property
    def wikidata_missing_from_wikipedia(self):
        return bool(
            self.wikidata_created_locally
            and self.wikidata_qid
            and self.wikipedia_wikidata_qid != self.wikidata_qid
        )
