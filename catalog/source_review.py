from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from django.conf import settings

from wikipedia_tables_to_json import DEFAULT_URL, normalized

from .models import WikiItem


SOURCE_AUDIT_FILE = (
    settings.BASE_DIR / "oripaa_taideteokset_sijainti_vuosi_tekija_lahteet.json"
)
FIELDS = ("sijainti", "luonti_tai_paljastusvuosi", "tekijä")
VERIFICATION_LABELS = {
    "vahvistettu_luotettavasta_lähteestä": "Vahvistettu luotettavasta lähteestä",
    "vain_toissijainen_tai_epäsuora_lähde": "Vain toissijainen tai epäsuora lähde",
    "tieto_puuttuu_luettelosta": "Tieto puuttuu luettelosta",
}


class SourceReviewError(RuntimeError):
    pass


def _comparable_url(url: str) -> str:
    from urllib.parse import unquote

    return unquote(url or "").rstrip("/").casefold()


def _source_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _is_wikipedia_url(url: str) -> bool:
    hostname = (urlparse(url).hostname or "").casefold()
    return hostname == "wikipedia.org" or hostname.endswith(".wikipedia.org")


def _fingerprint(record: dict[str, Any]) -> str:
    relevant = {
        "numero": record.get("numero"),
        "teos": record.get("teos"),
        "fields": {field: record.get(field) for field in FIELDS},
        "lähteet": record.get("lähteet", []),
    }
    value = json.dumps(relevant, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def source_record(item: WikiItem, path: Path = SOURCE_AUDIT_FILE) -> dict[str, Any]:
    if _comparable_url(item.wiki_list.source_url) != _comparable_url(DEFAULT_URL):
        raise SourceReviewError("Tälle Wikipedia-luettelolle ei ole paikallista lähdeauditointia.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SourceReviewError(f"Lähde-JSONia ei voitu lukea: {error}") from error
    rows = data.get("teokset", [])
    candidates = [row for row in rows if row.get("numero") == item.source_index]
    candidates.extend(
        row
        for row in rows
        if row not in candidates
        and normalized(str(row.get("teos", ""))) == normalized(item.name)
    )
    record = next(
        (
            row
            for row in candidates
            if normalized(str(row.get("teos", ""))) == normalized(item.name)
        ),
        None,
    )
    if record is None:
        raise SourceReviewError(f"Teokselle {item.name!r} ei löytynyt lähde-JSON-riviä.")
    record_fingerprint = _fingerprint(record)
    for field in FIELDS:
        field_data = record.get(field)
        if isinstance(field_data, dict):
            verification = str(field_data.get("varmennus", ""))
            field_data["varmennus_label"] = VERIFICATION_LABELS.get(
                verification, verification.replace("_", " ").capitalize()
            )
    sources = []
    for source in record.get("lähteet", []):
        url = str(source.get("url", ""))
        if not url:
            continue
        sources.append(
            {
                **source,
                "id": _source_id(url),
                "is_import_url": _is_wikipedia_url(url),
            }
        )
    if not sources:
        raise SourceReviewError("Teoksella ei ole tarkistettavia lähteitä lähde-JSONissa.")
    return {
        "created": str(data.get("luotu", "")),
        "method": str(data.get("menetelmä", "")),
        "work": record,
        "sources": sources,
        "fingerprint": record_fingerprint,
    }


def source_review_state(item: WikiItem) -> dict[str, Any]:
    audit = source_record(item)
    stored = item.source_review if isinstance(item.source_review, dict) else {}
    review_is_current = bool(stored.get("reviewed_at")) and (
        stored.get("fingerprint") == audit["fingerprint"]
    )
    decisions = stored.get("decisions", {}) if review_is_current else {}
    for source in audit["sources"]:
        source["decision"] = (
            "import_only" if source["is_import_url"] else decisions.get(source["id"])
        )
    reviewable_sources = [source for source in audit["sources"] if not source["is_import_url"]]
    complete = review_is_current and all(
        source["decision"] in {"approved", "rejected"} for source in audit["sources"]
        if not source["is_import_url"]
    )
    approved = [source for source in reviewable_sources if source["decision"] == "approved"]
    return {
        **audit,
        "complete": complete,
        "approved": approved,
        "reviewable_sources": reviewable_sources,
        "decisions": decisions,
    }


def save_source_review(item: WikiItem, submitted: dict[str, str]) -> dict[str, Any]:
    audit = source_record(item)
    decisions = {}
    for source in audit["sources"]:
        if source["is_import_url"]:
            continue
        decision = submitted.get(source["id"])
        if decision not in {"approved", "rejected"}:
            raise SourceReviewError("Jokainen lähde pitää hyväksyä tai hylätä.")
        decisions[source["id"]] = decision
    item.source_review = {
        "fingerprint": audit["fingerprint"],
        "decisions": decisions,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
    }
    item.save(update_fields=["source_review"])
    return source_review_state(item)


def approved_sources_by_field(item: WikiItem) -> dict[str, list[str]]:
    state = source_review_state(item)
    if not state["complete"]:
        raise SourceReviewError("Lähteitä ei ole vielä tarkistettu.")
    result = {field: [] for field in FIELDS}
    result["all"] = []
    result["import_urls"] = list(
        dict.fromkeys(
            [item.wiki_list.source_url]
            + [
                str(source["url"])
                for source in state["sources"]
                if source["is_import_url"]
            ]
        )
    )
    coverage_to_field = {
        "sijainti": "sijainti",
        "luonti- tai paljastusvuosi": "luonti_tai_paljastusvuosi",
        "tekijä": "tekijä",
    }
    for source in state["approved"]:
        url = str(source["url"])
        result["all"].append(url)
        for coverage in source.get("kattaa", []):
            field = coverage_to_field.get(coverage)
            if field and url not in result[field]:
                result[field].append(url)
    # Wikipedia is not a reliable source. Its declared coverage can still
    # enable imported fields, but the import URL is recorded only once on P131
    # and never turned into a P854 reference.
    for source in state["sources"]:
        if not source["is_import_url"]:
            continue
        url = str(source["url"])
        if url not in result["all"]:
            result["all"].append(url)
        for coverage in source.get("kattaa", []):
            field = coverage_to_field.get(coverage)
            if field and url not in result[field]:
                result[field].append(url)
    return result
