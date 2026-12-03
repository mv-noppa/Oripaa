from __future__ import annotations

import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

import mwparserfromhell
from django.core import signing

from wikipedia_tables_to_json import logged_in_site, normalized, wikipedia_target

from .models import WikiItem, WikiList


SIGNING_SALT = "catalog.wikipedia-wikidata-update.v1"
EDIT_SUMMARY = "Lisätään puuttuvat Wikidata-tunnisteet julkisen taiteen luetteloon"


class WikipediaUpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class CellReplacement:
    start: int
    end: int
    item_id: str
    name: str
    qid: str


def pending_wikipedia_items(wiki_list: WikiList):
    return [
        item
        for item in wiki_list.items.all()
        if item.wikidata_missing_from_wikipedia
        and not item.wikipedia_update_excluded
    ]


def excluded_wikipedia_items(wiki_list: WikiList):
    return [
        item
        for item in wiki_list.items.all()
        if item.wikidata_missing_from_wikipedia
        and item.wikipedia_update_excluded
    ]


def _live_qids_by_name(text: str) -> dict[str, str]:
    """Read artwork-name/QID pairs from every table containing a WD column."""
    result = {}
    table_pattern = re.compile(r"(?ms)^\{\|.*?^\|\}\s*$")
    row_pattern = re.compile(r"(?ms)^\|-[^\n]*\n(.*?)(?=^\|-[^\n]*$|^\|\})")
    cell_pattern = re.compile(r"(?m)^\|(?![-}])")
    for table_match in table_pattern.finditer(text):
        table = table_match.group(0)
        wd_index = _wd_column_index(table)
        if wd_index is None:
            continue
        for row in row_pattern.finditer(table):
            body = row.group(1)
            cells = list(cell_pattern.finditer(body))
            if not cells or len(cells) <= wd_index:
                continue
            first_start = cells[0].end()
            first_end = cells[1].start() if len(cells) > 1 else len(body)
            name = _plain_cell_text(body[first_start:first_end])
            wd_cell = cells[wd_index]
            wd_start = wd_cell.end()
            wd_end = cells[wd_index + 1].start() if wd_index + 1 < len(cells) else len(body)
            match = re.search(
                r"(?:link\s*=\s*:d:|(?:www\.)?wikidata\.org/wiki/)(Q\d+)",
                body[wd_start:wd_end],
                re.I,
            )
            if name and match:
                result[name] = match.group(1).upper()
    return result


def synchronize_wikipedia_qids(wiki_list: WikiList, text: str) -> int:
    """Remember matching QIDs that were added directly to Wikipedia.

    Conflicting QIDs are intentionally left untouched so the diff builder can
    report the conflict instead of silently accepting the wrong entity.
    """
    live_qids = _live_qids_by_name(text)
    updated = 0
    for item in wiki_list.items.filter(wikidata_created_locally=True):
        qid = item.wikidata_qid
        if not qid or live_qids.get(normalized(item.name)) != qid:
            continue
        if item.wikipedia_wikidata_qid == qid:
            continue
        raw = json.loads(json.dumps(item.raw_data))
        raw.setdefault("_linkit", {})["WD"] = [
            f"https://www.wikidata.org/wiki/{qid}"
        ]
        item.raw_data = raw
        item.save(update_fields=["raw_data"])
        updated += 1
    return updated


def fetch_and_synchronize_wikipedia_qids(
    wiki_list: WikiList,
) -> tuple[list[WikiItem], int]:
    """Fetch the current list and return the freshly reconciled pending rows."""
    language, title = wikipedia_target(wiki_list.source_url)
    site = logged_in_site(language)
    import pywikibot

    text = pywikibot.Page(site, title).get(force=True)
    updated = synchronize_wikipedia_qids(wiki_list, text)
    return pending_wikipedia_items(wiki_list), updated


def _plain_cell_text(value: str) -> str:
    value = re.sub(r"(?is)<ref\b[^>]*>.*?</ref\s*>", "", value)
    value = re.sub(r"(?is)<ref\b[^>]*/\s*>", "", value)
    return normalized(mwparserfromhell.parse(value).strip_code(normalize=True, collapse=True))


def _wd_column_index(table: str) -> int | None:
    prefix = table.split("|-", 1)[0]
    headers = []
    for line in prefix.splitlines():
        if not line.startswith("!"):
            continue
        headers.extend(part.strip() for part in line[1:].split("!!"))
    for index, header in enumerate(headers):
        if normalized(header) in {"wd", "wikidata"}:
            return index
    return None


def _row_replacements(table: str, table_offset: int, items: list[WikiItem]) -> list[CellReplacement]:
    wd_index = _wd_column_index(table)
    if wd_index is None:
        return []
    wanted = {normalized(item.name): item for item in items}
    result = []
    row_pattern = re.compile(r"(?ms)^\|-[^\n]*\n(.*?)(?=^\|-[^\n]*$|^\|\})")
    cell_pattern = re.compile(r"(?m)^\|(?![-}])")
    for row in row_pattern.finditer(table):
        body = row.group(1)
        cells = list(cell_pattern.finditer(body))
        if len(cells) <= wd_index:
            continue
        first_start = cells[0].end()
        first_end = cells[1].start() if len(cells) > 1 else len(body)
        item = wanted.get(_plain_cell_text(body[first_start:first_end]))
        if item is None:
            continue
        wd_cell = cells[wd_index]
        cell_start = wd_cell.end()
        cell_end = cells[wd_index + 1].start() if wd_index + 1 < len(cells) else len(body)
        current = body[cell_start:cell_end]
        existing = re.search(r"(?:link\s*=\s*:d:|/wiki/)(Q\d+)", current, re.I)
        if existing:
            if existing.group(1).upper() == item.wikidata_qid:
                continue
            raise WikipediaUpdateError(
                f"Teoksen {item.name!r} WD-solussa on eri tunniste {existing.group(1).upper()}."
            )
        if _plain_cell_text(current):
            raise WikipediaUpdateError(
                f"Teoksen {item.name!r} WD-solu ei ole tyhjä eikä sisällä tunnistettavaa Q-koodia."
            )
        absolute_start = table_offset + row.start(1) + cell_start
        absolute_end = table_offset + row.start(1) + cell_end
        result.append(
            CellReplacement(
                start=absolute_start,
                end=absolute_end,
                item_id=str(item.local_identifier),
                name=item.name,
                qid=item.wikidata_qid,
            )
        )
    return result


def add_qids_to_wikitext(text: str, items: list[WikiItem]) -> tuple[str, list[CellReplacement]]:
    """Add Q links to empty WD cells while preserving all other wikitext exactly."""
    replacements = []
    table_pattern = re.compile(r"(?ms)^\{\|.*?^\|\}\s*$")
    for table in table_pattern.finditer(text):
        replacements.extend(_row_replacements(table.group(0), table.start(), items))

    found_ids = {replacement.item_id for replacement in replacements}
    missing = [item.name for item in items if str(item.local_identifier) not in found_ids]
    if missing:
        raise WikipediaUpdateError(
            "Seuraaville kohteille ei löytynyt yksiselitteistä tyhjää WD-solua: "
            + ", ".join(missing)
        )
    updated = text
    for replacement in sorted(replacements, key=lambda value: value.start, reverse=True):
        value = f" [[Tiedosto:Wikidata-logo.svg|40px|link=:d:{replacement.qid}]]\n"
        updated = updated[: replacement.start] + value + updated[replacement.end :]
    return updated, replacements


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def build_wikipedia_update_preview(wiki_list: WikiList) -> dict[str, Any]:
    language, title = wikipedia_target(wiki_list.source_url)
    site = logged_in_site(language)
    import pywikibot

    page = pywikibot.Page(site, title)
    old_text = page.get(force=True)
    revision_id = page.latest_revision_id
    synchronize_wikipedia_qids(wiki_list, old_text)
    items = pending_wikipedia_items(wiki_list)
    if not items:
        raise WikipediaUpdateError("Wikipedia-luetteloon ei ole lisättäviä Q-tunnisteita.")
    new_text, replacements = add_qids_to_wikitext(old_text, items)
    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"{title} (nykyinen)",
            tofile=f"{title} (muutoksen jälkeen)",
            n=3,
        )
    )
    signed_data = {
        "list": wiki_list.pk,
        "title": title,
        "revision": revision_id,
        "old": _digest(old_text),
        "new": _digest(new_text),
        "items": [replacement.item_id for replacement in replacements],
    }
    return {
        "title": title,
        "revision_id": revision_id,
        "old_text": old_text,
        "new_text": new_text,
        "diff": diff,
        "changes": replacements,
        "summary": EDIT_SUMMARY,
        "token": signing.dumps(signed_data, salt=SIGNING_SALT, compress=True),
    }


def save_wikipedia_update(wiki_list: WikiList, token: str) -> list[CellReplacement]:
    try:
        signed = signing.loads(token, salt=SIGNING_SALT, max_age=1800)
    except signing.BadSignature as error:
        raise WikipediaUpdateError("Diffin vahvistus on virheellinen tai vanhentunut.") from error
    if signed.get("list") != wiki_list.pk:
        raise WikipediaUpdateError("Diffi ei kuulu tälle Wikipedia-luettelolle.")

    language, title = wikipedia_target(wiki_list.source_url)
    site = logged_in_site(language)
    import pywikibot

    page = pywikibot.Page(site, title)
    old_text = page.get(force=True)
    synchronize_wikipedia_qids(wiki_list, old_text)
    items = pending_wikipedia_items(wiki_list)
    new_text, replacements = add_qids_to_wikitext(old_text, items)
    current = {
        "list": wiki_list.pk,
        "title": title,
        "revision": page.latest_revision_id,
        "old": _digest(old_text),
        "new": _digest(new_text),
        "items": [replacement.item_id for replacement in replacements],
    }
    if current != signed:
        raise WikipediaUpdateError(
            "Wikipedia-sivu tai paikalliset Q-tunnukset muuttuivat diffiin jälkeen. Muodosta uusi diffi."
        )
    page.text = new_text
    page.save(summary=EDIT_SUMMARY, minor=False, botflag=True)

    by_id = {str(item.local_identifier): item for item in items}
    for replacement in replacements:
        item = by_id[replacement.item_id]
        raw = json.loads(json.dumps(item.raw_data))
        links = raw.setdefault("_linkit", {})
        links["WD"] = [f"https://www.wikidata.org/wiki/{replacement.qid}"]
        item.raw_data = raw
        item.save(update_fields=["raw_data"])
    return replacements
