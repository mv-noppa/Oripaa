from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from django.db import transaction

from wikipedia_tables_to_json import (
    BOT_USERNAME,
    DEFAULT_SECTION,
    DEFAULT_URL,
    WikimediaRateLimitError,
    configure_pywikibot,
    coordinates_from_record,
    extract,
    fetch_wikipedia_html,
    normalized,
)

from .models import WikiItem, WikiList


WIKIDATA_PROPERTY_ORDER = [
    "P31", "P170", "P571", "P276", "P131", "P186", "P180", "P195",
    "P625", "P2048", "P2049", "P217", "P18", "P373",
]
EXCLUDED_WIKIDATA_PROPERTIES = {"P2671", "P3711"}


def _first(mapping: dict[str, list[str]], key: str) -> str:
    values = mapping.get(key, [])
    return values[0] if values else ""


def _title_from_url(url: str) -> str:
    slug = unquote(urlparse(url).path.rsplit("/", 1)[-1]).replace("_", " ")
    return slug or "Wikiluettelo"


def _record_references(record: dict[str, Any]) -> list[dict[str, Any]]:
    references = record.get("_lähteet")
    if isinstance(references, list):
        return references

    # Older local JSON snapshots contain citation anchors but not yet the
    # rendered reference text. Preserve those links until the next live fetch.
    result = []
    seen = set()
    for urls in record.get("_linkit", {}).values():
        for link in urls:
            if urlparse(link).fragment.startswith("cite_note") and link not in seen:
                result.append({"teksti": "", "wikipedia_url": link, "linkit": []})
                seen.add(link)
    return result


def _record_values(record: dict[str, Any]) -> dict[str, Any]:
    links = record.get("_linkit", {})
    images = record.get("_kuvat", {})
    coordinates = coordinates_from_record(record)
    return {
        "table_number": int(record.get("_taulukko", 1)),
        "name": str(record.get("Julkinen teos") or record.get("Nimi") or record.get("Teos") or ""),
        "place": str(record.get("Paikka", "")),
        "area": str(record.get("Alue", "")),
        "artist": str(record.get("Tekijä", "")),
        "year": str(record.get("Paljastusvuosi") or record.get("Vuosi") or ""),
        "coordinates": str(record.get("Kartalla") or record.get("Koordinaatit") or ""),
        "longitude": coordinates[0] if coordinates else None,
        "latitude": coordinates[1] if coordinates else None,
        "article_url": _first(links, "Julkinen teos") or _first(links, "Nimi"),
        "wikidata_url": _first(links, "WD") or _first(links, "Wikidata"),
        "wikidata_data": record.get("_wikidata", {}),
        "image_url": _first(images, "Kuva"),
        "references": _record_references(record),
        "raw_data": record,
    }


def _text_similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, normalized(left), normalized(right)).ratio()


def _matching_score(values: dict[str, Any], old: WikiItem) -> float:
    """Score a new row against an old row; strong external IDs win outright."""
    if values["wikidata_url"] and values["wikidata_url"] == old.wikidata_url:
        return 1000.0
    if values["article_url"] and values["article_url"] == old.article_url:
        return 900.0

    coordinate_score = 0.0
    if None not in (values["latitude"], values["longitude"], old.latitude, old.longitude):
        distance = abs(values["latitude"] - old.latitude) + abs(values["longitude"] - old.longitude)
        if distance <= 0.0004:
            coordinate_score = 8.0 - min(distance / 0.0004, 1.0)

    weights = {"name": 4.0, "place": 3.0, "artist": 3.0, "area": 2.0, "year": 1.0}
    weighted = 0.0
    available = 0.0
    for field, weight in weights.items():
        new_value, old_value = str(values[field]), str(getattr(old, field))
        if new_value and old_value:
            weighted += _text_similarity(new_value, old_value) * weight
            available += weight
    text_score = weighted / available if available else 0.0
    name_score = _text_similarity(values["name"], old.name) if values["name"] and old.name else 0.0

    if coordinate_score and (name_score >= 0.45 or text_score >= 0.65):
        return 100.0 + coordinate_score + text_score
    if text_score >= 0.78 and name_score >= 0.60:
        return 50.0 + text_score
    return 0.0


def _preserved_item(values: dict[str, Any], available: list[WikiItem]):
    scored = [(_matching_score(values, item), item) for item in available]
    score, match = max(scored, default=(0.0, None), key=lambda pair: pair[0])
    if not match or score <= 0:
        return None
    available.remove(match)
    return match


@transaction.atomic
def import_wikilist(data: dict[str, Any]) -> WikiList:
    """Replace one list snapshot atomically with parsed Wikipedia data."""
    source_url = str(data["lähde"])
    records = data.get("kohteet")
    if not isinstance(records, list):
        raise ValueError("Aineistosta puuttuu kohteet-lista")

    wiki_list, _ = WikiList.objects.update_or_create(
        source_url=source_url,
        defaults={
            "title": _title_from_url(source_url),
            "section": str(data.get("osio", "")),
            "table_count": int(data.get("taulukoita", 0)),
            "item_count": len(records),
            "checks": {
                key: value
                for key, value in data.items()
                if key.endswith("_tarkistus")
            },
        },
    )
    existing_items = list(wiki_list.items.all())
    items = []
    for index, record in enumerate(records, start=1):
        values = _record_values(record)
        preserved = _preserved_item(values, existing_items)
        # A locally created Wikidata item is not present in the Wikipedia
        # table until somebody adds its Q link there. Do not lose that link on
        # the next list refresh.
        if preserved and not values["wikidata_url"]:
            values["wikidata_url"] = preserved.wikidata_url
        if preserved and not values["wikidata_data"]:
            values["wikidata_data"] = preserved.wikidata_data
        if preserved:
            values["wikidata_created_locally"] = preserved.wikidata_created_locally
            values["wikidata_creation_failure_count"] = (
                preserved.wikidata_creation_failure_count
            )
            values["wikipedia_update_excluded"] = (
                preserved.wikipedia_update_excluded
            )
            values["source_review"] = preserved.source_review
        items.append(
            WikiItem(
                wiki_list=wiki_list,
                **({"local_identifier": preserved.local_identifier} if preserved else {}),
                source_index=index,
                **values,
            )
        )
    wiki_list.items.all().delete()
    WikiItem.objects.bulk_create(items, batch_size=250)
    return wiki_list


def import_json_file(path: Path) -> WikiList:
    wiki_list = import_wikilist(json.loads(path.read_text(encoding="utf-8")))
    _initialize_source_audit(wiki_list)
    return wiki_list


def _initialize_source_audit(wiki_list: WikiList) -> None:
    """Initialize missing audit data after the database import has committed."""
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from .source_review import SOURCE_AUDIT_FILE, _comparable_url

    if (
        _comparable_url(wiki_list.source_url) != _comparable_url(DEFAULT_URL)
        or not wiki_list.item_count
        or SOURCE_AUDIT_FILE.exists()
    ):
        return
    try:
        call_command("build_source_audit", output=SOURCE_AUDIT_FILE)
        call_command("check_source_urls", audit_file=SOURCE_AUDIT_FILE)
    except (OSError, CommandError) as error:
        # The list is already imported. Keep it usable if initializing the
        # separate audit file fails, and show actionable feedback to the user.
        wiki_list.source_audit_warning = (
            f"Luettelo tuotiin, mutta lähdeauditoinnin alustus epäonnistui: {error}. "
            "Suorita build_source_audit, jos auditointitiedosto puuttuu, "
            "ja sen jälkeen check_source_urls."
        )


def _entity_label(entity: dict[str, Any]) -> str:
    labels = entity.get("labels", {})
    return str((labels.get("fi") or labels.get("en") or {}).get("value", ""))


def _claim_value(datavalue: dict[str, Any], labels: dict[str, str]) -> str:
    value = datavalue.get("value")
    value_type = datavalue.get("type")
    if value_type == "wikibase-entityid" and isinstance(value, dict):
        entity_id = value.get("id") or f"Q{value.get('numeric-id', '')}"
        return labels.get(entity_id, entity_id)
    if value_type == "time" and isinstance(value, dict):
        raw = str(value.get("time", "")).lstrip("+")
        precision = int(value.get("precision", 0))
        if precision <= 9:
            return raw[:4]
        if precision == 10:
            return raw[:7]
        return raw[:10]
    if value_type == "globecoordinate" and isinstance(value, dict):
        return f"{value.get('latitude')}°, {value.get('longitude')}°"
    if value_type == "quantity" and isinstance(value, dict):
        amount = str(value.get("amount", "")).lstrip("+")
        unit_id = str(value.get("unit", "")).rsplit("/", 1)[-1]
        return f"{amount} {labels.get(unit_id, '')}".strip()
    if value_type == "monolingualtext" and isinstance(value, dict):
        return str(value.get("text", ""))
    if isinstance(value, (str, int, float)):
        return str(value)
    return ""


def _simplify_entity(entity: dict[str, Any], labels: dict[str, str]) -> dict[str, Any]:
    qid = str(entity.get("id", ""))
    description_values = entity.get("descriptions", {})
    description = str(
        (description_values.get("fi") or description_values.get("en") or {}).get("value", "")
    )
    claims = entity.get("claims", {})
    ordered_properties = sorted(
        claims,
        key=lambda prop: (
            WIKIDATA_PROPERTY_ORDER.index(prop)
            if prop in WIKIDATA_PROPERTY_ORDER
            else len(WIKIDATA_PROPERTY_ORDER),
            labels.get(prop, prop),
        ),
    )
    properties = []
    for property_id in ordered_properties:
        if property_id in EXCLUDED_WIKIDATA_PROPERTIES:
            continue
        values = []
        for claim in claims[property_id]:
            if claim.get("rank") == "deprecated":
                continue
            mainsnak = claim.get("mainsnak", {})
            if mainsnak.get("snaktype") != "value":
                continue
            text = _claim_value(mainsnak.get("datavalue", {}), labels)
            if text and text not in values:
                values.append(text)
        if values:
            properties.append(
                {"id": property_id, "label": labels.get(property_id, property_id), "values": values}
            )
    return {
        "id": qid,
        "label": _entity_label(entity) or qid,
        "description": description,
        "url": f"https://www.wikidata.org/wiki/{qid}",
        "properties": properties,
    }


def _wikidata_request(site, ids: list[str], props: str) -> dict[str, Any]:
    entities = {}
    for start in range(0, len(ids), 50):
        response = site.simple_request(
            action="wbgetentities",
            ids="|".join(ids[start : start + 50]),
            props=props,
            languages="fi|en",
            languagefallback=1,
        ).submit()
        entities.update(response.get("entities", {}))
    return entities


def fetch_wikidata_data(qids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch and simplify Wikidata entities in batches through Pywikibot."""
    import pywikibot

    unique_qids = list(dict.fromkeys(qids))
    if not unique_qids:
        return {}
    configure_pywikibot()
    site = pywikibot.Site("wikidata", "wikidata")
    entities = _wikidata_request(site, unique_qids, "labels|descriptions|claims")

    label_ids = set()
    for entity in entities.values():
        for property_id, claims in entity.get("claims", {}).items():
            label_ids.add(property_id)
            for claim in claims:
                datavalue = claim.get("mainsnak", {}).get("datavalue", {})
                value = datavalue.get("value")
                if datavalue.get("type") == "wikibase-entityid" and isinstance(value, dict):
                    label_ids.add(value.get("id") or f"Q{value.get('numeric-id', '')}")
                if datavalue.get("type") == "quantity" and isinstance(value, dict):
                    unit_id = str(value.get("unit", "")).rsplit("/", 1)[-1]
                    if re.fullmatch(r"Q\d+", unit_id):
                        label_ids.add(unit_id)
    label_entities = _wikidata_request(site, sorted(label_ids), "labels") if label_ids else {}
    labels = {entity_id: _entity_label(entity) or entity_id for entity_id, entity in label_entities.items()}
    return {
        qid: _simplify_entity(entity, labels)
        for qid, entity in entities.items()
        if not entity.get("missing")
    }


def attach_wikidata(records: list[dict[str, Any]]) -> None:
    qids_by_record = []
    for record in records:
        wikidata_url = _first(record.get("_linkit", {}), "WD") or _first(
            record.get("_linkit", {}), "Wikidata"
        )
        match = re.search(r"/wiki/(Q\d+)", wikidata_url)
        qids_by_record.append(match.group(1) if match else "")
    entities = fetch_wikidata_data([qid for qid in qids_by_record if qid])
    for record, qid in zip(records, qids_by_record):
        if qid in entities:
            record["_wikidata"] = entities[qid]


def fetch_and_import(url: str = DEFAULT_URL, section: str = DEFAULT_SECTION) -> WikiList:
    html = fetch_wikipedia_html(url)
    data = extract(html, url, section)
    attach_wikidata(data["kohteet"])
    wiki_list = import_wikilist(data)
    _initialize_source_audit(wiki_list)
    return wiki_list


def pywikibot_login_status() -> dict[str, Any]:
    """Check the existing cookie without starting an interactive login prompt."""
    import pywikibot

    configure_pywikibot()
    try:
        site = pywikibot.Site("fi", "wikipedia", user=BOT_USERNAME)
        expected = site.username() or BOT_USERNAME
        actual = site.user()
        valid = bool(site.logged_in() and actual and actual.casefold() == expected.casefold())
        return {"ok": valid, "expected_user": expected, "actual_user": actual or ""}
    except WikimediaRateLimitError:
        raise
    except Exception as error:
        return {"ok": False, "expected_user": BOT_USERNAME, "actual_user": "", "error": str(error)}


def wikidata_login_status() -> dict[str, Any]:
    """Check the Wikidata cookie without triggering an interactive prompt."""
    import pywikibot

    configure_pywikibot()
    try:
        site = pywikibot.Site("wikidata", "wikidata", user=BOT_USERNAME)
        expected = site.username() or BOT_USERNAME
        actual = site.user()
        valid = bool(site.logged_in() and actual and actual.casefold() == expected.casefold())
        return {
            "ok": valid,
            "expected_user": expected,
            "actual_user": actual or "",
        }
    except WikimediaRateLimitError:
        raise
    except Exception as error:
        return {
            "ok": False,
            "expected_user": BOT_USERNAME,
            "actual_user": "",
            "error": str(error),
        }
