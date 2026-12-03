from __future__ import annotations

import logging
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import requests
from bs4 import BeautifulSoup
from django.conf import settings
from django.utils import timezone

from .artwork_storage import artwork_directory, safe_artwork_name


ARTWORK_EXPORT_DIR = settings.BASE_DIR / "taideteoskuvat"
WIKIPEDIA_API_URL = "https://fi.wikipedia.org/w/api.php"
WIKIPEDIA_USER_AGENT = (
    "publicArtBot/1.0 "
    "(contact: https://fi.wikipedia.org/wiki/K%C3%A4ytt%C3%A4j%C3%A4:aurorakiit%C3%A4j%C3%A4)"
)
logger = logging.getLogger("catalog.images")


class ArtworkTextExportError(RuntimeError):
    pass


_safe_filename_part = safe_artwork_name

def _file_page_title(item: Any) -> str:
    links = getattr(item, "raw_data", {}).get("_linkit", {}).get("Kuva", [])
    for url in links:
        parsed = urlparse(str(url))
        if (parsed.hostname or "").casefold() != "fi.wikipedia.org":
            continue
        path = unquote(parsed.path)
        if not path.startswith("/wiki/"):
            continue
        title = path.removeprefix("/wiki/").replace("_", " ")
        if title.casefold().startswith(("tiedosto:", "file:")):
            return title
    return ""


def photo_credit_from_html(html: str) -> str:
    """Extract the displayed photographer and source from a file info table."""
    table = BeautifulSoup(html, "html.parser").select_one("table.file-information")
    if table is None:
        return ""

    photographer = ""
    source = ""
    for row in table.select("tr"):
        heading = row.find("th")
        value = row.find("td")
        if heading is None or value is None:
            continue
        field = " ".join(heading.get_text(" ", strip=True).split()).casefold()
        text = " ".join(value.get_text(" ", strip=True).split())
        if field == "lähde":
            source = text
        elif field in {"tekijä", "tekijä(t)"}:
            candidates = value.select("li") or [value]
            for candidate in candidates:
                candidate_text = " ".join(
                    candidate.get_text(" ", strip=True).split()
                )
                match = re.search(r"(?:^|\s)Valokuva\s*:\s*(.+)$", candidate_text, re.I)
                if match:
                    photographer = match.group(1).strip()
                    break

    if not photographer:
        return ""
    return f"{photographer} - {source}" if source else photographer


def _metadata_value(metadata: dict[str, Any], key: str) -> str:
    value = metadata.get(key, {})
    return str(value.get("value", "")) if isinstance(value, dict) else ""


def _photographer_from_html(html: str) -> str:
    content = BeautifulSoup(html, "html.parser")
    candidates = content.select("li") or [content]
    for candidate in candidates:
        text = " ".join(candidate.get_text(" ", strip=True).split())
        match = re.search(r"(?:^|\s)Valokuva\s*:\s*(.+)$", text, re.I)
        if match:
            return match.group(1).strip()
    for anchor in content.select("a[href], a[title]"):
        href = unquote(str(anchor.get("href", "")))
        title = str(anchor.get("title", ""))
        if re.search(r"(?:^|/)User:", href, re.I) or re.match(
            r"^User:", title, re.I
        ):
            photographer = " ".join(anchor.get_text(" ", strip=True).split())
            if photographer:
                return re.sub(r"^User:\s*", "", photographer, flags=re.I)
    first_line = next(
        (
            " ".join(line.split())
            for line in content.get_text("\n", strip=True).splitlines()
            if line.strip()
        ),
        "",
    )
    user_match = re.search(r"\bUser:\s*(.+)$", first_line, re.I)
    if user_match:
        return user_match.group(1).strip()
    if re.fullmatch(r".+\s+-\s+Oma teos", first_line, re.I):
        return first_line
    return ""


def _finnish_photo_date(value: str) -> str:
    raw_value = value.strip()
    if re.fullmatch(r"\d{4}", raw_value):
        return raw_value
    match = re.match(r"^(\d{4})[-:](\d{2})[-:](\d{2})", raw_value)
    if not match:
        finnish_match = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", raw_value)
        if not finnish_match:
            numeric_date = re.search(r"(?<!\d)(\d{6,8})(?!\d)", raw_value)
            return numeric_date.group(1) if numeric_date else ""
        day, month, year = (int(part) for part in finnish_match.groups())
    else:
        year, month, day = (int(part) for part in match.groups())
    month_names = (
        "tammikuuta",
        "helmikuuta",
        "maaliskuuta",
        "huhtikuuta",
        "toukokuuta",
        "kesäkuuta",
        "heinäkuuta",
        "elokuuta",
        "syyskuuta",
        "lokakuuta",
        "marraskuuta",
        "joulukuuta",
    )
    try:
        datetime(year, month, day)
    except ValueError:
        return ""
    return f"{day}. {month_names[month - 1]} {year}"


def _camera_from_metadata(metadata: list[dict[str, Any]]) -> str:
    values = {
        str(row.get("name", "")).casefold(): " ".join(
            BeautifulSoup(str(row.get("value", "")), "html.parser")
            .get_text(" ", strip=True)
            .split()
        )
        for row in metadata
        if isinstance(row, dict)
    }
    make = values.get("make", "")
    model = values.get("model", "")
    if make and model:
        return model if model.casefold().startswith(make.casefold()) else f"{make} {model}"
    return make or model


def photo_details_from_metadata(
    metadata: dict[str, Any], camera_metadata: list[dict[str, Any]] | None = None
) -> dict[str, str]:
    photographer = _photographer_from_html(_metadata_value(metadata, "Artist"))
    source = " ".join(
        BeautifulSoup(_metadata_value(metadata, "Credit"), "html.parser")
        .get_text(" ", strip=True)
        .split()
    )
    source_is_already_in_credit = (
        photographer.casefold().endswith(source.casefold())
        if photographer and source
        else False
    )
    credit = (
        photographer
        if source_is_already_in_credit
        else f"{photographer} - {source}"
        if photographer and source
        else photographer
    )
    return {
        "credit": credit,
        "camera": _camera_from_metadata(camera_metadata or []),
        "created_at": _finnish_photo_date(
            _metadata_value(metadata, "DateTimeOriginal")
        ),
        "license": " ".join(
            BeautifulSoup(
                _metadata_value(metadata, "LicenseShortName"), "html.parser"
            )
            .get_text(" ", strip=True)
            .split()
        ),
    }


def photo_details_from_wikipedia(item: Any) -> dict[str, str]:
    title = _file_page_title(item)
    if not title:
        return {"credit": "", "camera": "", "created_at": "", "license": ""}
    try:
        response = requests.get(
            WIKIPEDIA_API_URL,
            params={
                "action": "query",
                "titles": title,
                "prop": "imageinfo",
                "iiprop": "extmetadata|metadata",
                "format": "json",
                "formatversion": 2,
            },
            headers={"User-Agent": WIKIPEDIA_USER_AGENT},
            timeout=(5, 30),
        )
        response.raise_for_status()
        pages = response.json().get("query", {}).get("pages", [])
        image_info = pages[0].get("imageinfo", []) if pages else []
        info = image_info[0] if image_info else {}
        metadata = info.get("extmetadata", {})
        camera_metadata = info.get("metadata", [])
    except (requests.RequestException, ValueError, AttributeError) as error:
        logger.warning(
            "Valokuvaajatietoa ei voitu lukea: local_identifier=%s error=%s",
            getattr(item, "local_identifier", ""),
            error,
        )
        return {"credit": "", "camera": "", "created_at": "", "license": ""}
    return photo_details_from_metadata(metadata, camera_metadata)


def photo_credit_from_wikipedia(item: Any) -> str:
    return photo_details_from_wikipedia(item)["credit"]


def dry_run_text(
    draft: dict[str, Any],
    saved_at: datetime,
    photo_credit: str = "",
    photo_created_at: str = "",
    photo_license: str = "",
    photo_location: str = "",
    photo_camera: str = "",
) -> str:
    lines = [
        f"Tallennettu: {saved_at.isoformat(timespec='seconds')}",
        "",
        "NIMET JA KUVAUKSET",
    ]
    for language, label in draft.get("payload", {}).get("labels", {}).items():
        lines.append(f"{language} · nimi: {label.get('value', '')}")
    for language, description in draft.get("descriptions", {}).items():
        lines.append(f"{language} · kuvaus: {description}")
    lines.extend(["", "VÄITTEET"])
    statements = draft.get("statements", [])
    if statements:
        for statement in statements:
            lines.append(
                f"{statement.get('property', '')} · {statement.get('label', '')}: "
                f"{statement.get('value', '')}"
            )
    else:
        lines.append("Ei väitteitä.")
    lines.extend(
        [
            "",
            "VALOKUVAN TIEDOT",
            f"Valokuvaaja: {photo_credit}".rstrip(),
            f"Kamera: {photo_camera}".rstrip(),
            f"Ajankohta: {photo_created_at}".rstrip(),
            f"Kuvan julkaisulupa: {photo_license}".rstrip(),
            f"Kuvauspaikka: {photo_location}".rstrip(),
        ]
    )
    return "\n".join(lines) + "\n"


def save_dry_run_text(item: Any, draft: dict[str, Any]) -> Path:
    saved_at = timezone.localtime(timezone.now())
    timestamp = saved_at.strftime("%Y-%m-%d_%H-%M-%S-%f")
    filename = f"{_safe_filename_part(item.name)}_{timestamp}.txt"
    directory = artwork_directory(item, ARTWORK_EXPORT_DIR)
    target = directory / filename
    temporary = target.with_name(f"{target.name}.tmp")
    photo_details = photo_details_from_wikipedia(item)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            dry_run_text(
                draft,
                saved_at,
                photo_details["credit"],
                photo_details["created_at"],
                photo_details["license"],
                str(getattr(item, "place", "")),
                photo_details["camera"],
            ),
            encoding="utf-8",
        )
        temporary.replace(target)
    except OSError as error:
        raise ArtworkTextExportError(f"Dry-run-tekstitallennus epäonnistui: {error}") from error
    return target


def save_simple_draft_json(item: Any, draft: dict[str, Any]) -> Path:
    """Keep the exact source-free entity separately from all earlier exports."""
    timestamp = timezone.localtime(timezone.now()).strftime("%Y-%m-%d_%H-%M-%S-%f")
    directory = artwork_directory(item, ARTWORK_EXPORT_DIR)
    target = directory / f"{_safe_filename_part(item.name)}_ilman_lahteita_{timestamp}.json"
    temporary = target.with_name(target.name + ".tmp")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(draft["payload"], ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(target)
    except OSError as error:
        raise ArtworkTextExportError(f"Lähteettömän varatiedoston tallennus epäonnistui: {error}") from error
    return target
