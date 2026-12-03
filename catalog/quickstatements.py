from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote


QUICKSTATEMENTS_URL = "https://quickstatements.toolforge.org/#/v1="


class QuickStatementsError(RuntimeError):
    pass


def _quoted(value: Any) -> str:
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    text = " ".join(text.splitlines())
    return f'"{text}"'


def _quickstatements_value(datavalue: dict[str, Any]) -> str:
    value_type = datavalue.get("type")
    value = datavalue.get("value")
    if value_type == "wikibase-entityid" and isinstance(value, dict):
        qid = str(value.get("id") or f"Q{value.get('numeric-id', '')}")
        if re.fullmatch(r"Q\d+", qid):
            return qid
    if value_type == "time" and isinstance(value, dict):
        raw_time = str(value.get("time", ""))
        precision = int(value.get("precision", 11))
        if raw_time:
            return f"{raw_time}/{precision}"
    if value_type == "globecoordinate" and isinstance(value, dict):
        return f"@{value['latitude']}/{value['longitude']}"
    if value_type == "monolingualtext" and isinstance(value, dict):
        return f"{value.get('language', 'fi')}:{_quoted(value.get('text', ''))}"
    if value_type == "quantity" and isinstance(value, dict):
        amount = str(value.get("amount", ""))
        unit = str(value.get("unit", "1")).rsplit("/", 1)[-1]
        if amount:
            return amount if unit == "1" else f"{amount}U{unit}"
    if value_type == "string":
        return _quoted(value)
    raise QuickStatementsError(f"QuickStatements ei tue payloadin arvoa: {datavalue!r}")


def _reference_parts(statement: dict[str, Any]) -> list[str]:
    parts = []
    for reference in statement.get("references", []):
        snaks = reference.get("snaks", {})
        order = reference.get("snaks-order", list(snaks))
        for property_id in order:
            for snak in snaks.get(property_id, []):
                if snak.get("snaktype") != "value":
                    continue
                parts.extend(
                    [
                        f"S{property_id.removeprefix('P')}",
                        _quickstatements_value(snak.get("datavalue", {})),
                    ]
                )
    return parts


def build_quickstatements_commands(payload: dict[str, Any]) -> str:
    """Convert the supported one-item Wikibase payload to V1 commands."""
    rows = [["CREATE"]]
    for language, label in payload.get("labels", {}).items():
        rows.append(["LAST", f"L{language}", _quoted(label.get("value", ""))])
    for language, description in payload.get("descriptions", {}).items():
        rows.append(
            ["LAST", f"D{language}", _quoted(description.get("value", ""))]
        )
    for property_id, statements in payload.get("claims", {}).items():
        for statement in statements:
            mainsnak = statement.get("mainsnak", {})
            if mainsnak.get("snaktype") != "value":
                raise QuickStatementsError(
                    f"QuickStatements-varatallennus ei tue snaktype-arvoa {mainsnak.get('snaktype')!r}."
                )
            rows.append(
                [
                    "LAST",
                    property_id,
                    _quickstatements_value(mainsnak.get("datavalue", {})),
                    *_reference_parts(statement),
                ]
            )
    return "\n".join("\t".join(row) for row in rows)


def quickstatements_prefill_url(commands: str) -> str:
    v1_url_commands = commands.replace("\t", "|").replace("\n", "||")
    return QUICKSTATEMENTS_URL + quote(v1_url_commands, safe="")


def _normalized_value(datavalue: dict[str, Any]) -> Any:
    value_type = datavalue.get("type")
    value = datavalue.get("value")
    if value_type == "wikibase-entityid" and isinstance(value, dict):
        return value_type, str(value.get("id") or f"Q{value.get('numeric-id', '')}")
    if value_type == "time" and isinstance(value, dict):
        return value_type, str(value.get("time", "")), int(value.get("precision", 0))
    if value_type == "globecoordinate" and isinstance(value, dict):
        return (
            value_type,
            round(float(value.get("latitude", 0)), 7),
            round(float(value.get("longitude", 0)), 7),
        )
    if value_type == "monolingualtext" and isinstance(value, dict):
        return value_type, value.get("language"), value.get("text")
    if value_type == "quantity" and isinstance(value, dict):
        return value_type, value.get("amount"), value.get("unit")
    return value_type, value


def entity_matches_payload(entity: dict[str, Any], payload: dict[str, Any]) -> bool:
    if entity.get("missing") is not None:
        return False
    for language, expected in payload.get("labels", {}).items():
        if entity.get("labels", {}).get(language, {}).get("value") != expected.get("value"):
            return False
    for language, expected in payload.get("descriptions", {}).items():
        if (
            entity.get("descriptions", {}).get(language, {}).get("value")
            != expected.get("value")
        ):
            return False
    actual_claims = entity.get("claims", {})
    for property_id, expected_statements in payload.get("claims", {}).items():
        actual_values = {
            _normalized_value(statement.get("mainsnak", {}).get("datavalue", {}))
            for statement in actual_claims.get(property_id, [])
            if statement.get("mainsnak", {}).get("snaktype") == "value"
        }
        for statement in expected_statements:
            expected_value = _normalized_value(
                statement.get("mainsnak", {}).get("datavalue", {})
            )
            if expected_value not in actual_values:
                return False
    return True


def recent_created_entities(
    repo: Any,
    username: str,
    start: datetime,
) -> dict[str, dict[str, Any]]:
    """Read entities for up to 50 recent creations by the given user."""
    now = datetime.now(timezone.utc)
    contributions = repo.simple_request(
        action="query",
        list="usercontribs",
        ucuser=username,
        ucnamespace=0,
        ucshow="new",
        ucprop="ids|title|timestamp|comment|flags",
        ucstart=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ucend=start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        uclimit=50,
    ).submit().get("query", {}).get("usercontribs", [])
    qids = list(
        dict.fromkeys(
            str(edit.get("title", "")).upper()
            for edit in contributions
            if re.fullmatch(r"Q\d+", str(edit.get("title", "")), re.IGNORECASE)
        )
    )
    if not qids:
        return {}
    entities = repo.simple_request(
        action="wbgetentities",
        ids="|".join(qids),
        props="labels|descriptions|claims|info",
    ).submit().get("entities", {})
    return {qid: entities[qid] for qid in qids if qid in entities}


def find_recent_quickstatements_item(
    repo: Any,
    username: str,
    started_at: str,
    expected_payload: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Find and verify a newly created matching item in a user's contributions."""
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise QuickStatementsError("QuickStatements-aloitusaika on virheellinen.") from error
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    entities = recent_created_entities(repo, username, start)
    if not entities:
        raise QuickStatementsError(
            "Käyttäjän tuoreista muokkauksista ei löytynyt uutta Wikidata-kohdetta. "
            "Odota hetki ja yritä tarkistusta uudelleen."
        )
    matches = [
        (qid, entity)
        for qid, entity in entities.items()
        if entity_matches_payload(entity, expected_payload)
    ]
    if not matches:
        raise QuickStatementsError(
            "Tuoreista kohteista ei löytynyt esikatselun nimeä, kuvauksia ja väitteitä vastaavaa kohdetta."
        )
    if len(matches) > 1:
        raise QuickStatementsError(
            "Tuoreista muokkauksista löytyi useita saman payloadin täyttäviä kohteita; "
            "Q-tunnistetta ei voida valita turvallisesti automaattisesti."
        )
    return matches[0]
