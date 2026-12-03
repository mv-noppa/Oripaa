#!/usr/bin/env python3
"""Read all wikitable tables in a Wikipedia section into JSON."""

from __future__ import annotations

import argparse
import html as html_module
import json
import os
import re
import sys
import time
import unicodedata
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

os.environ["PYWIKIBOT_DIR"] = str(Path(__file__).resolve().parent)
os.environ.setdefault("PYWIKIBOT_NO_USER_CONFIG", "2")

import pywikibot
from bs4 import BeautifulSoup, Tag
from pywikibot.comms import http as pywikibot_http
from pywikibot.data import api as pywikibot_api
from pywikibot.exceptions import Error as PywikibotError


DEFAULT_URL = (
    "https://fi.wikipedia.org/wiki/"
    "Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4"
)
DEFAULT_SECTION = ""
DEFAULT_CATEGORY_URL = (
    "https://fi.wikipedia.org/wiki/Luokka:Luettelot_Suomen_julkisista_"
    "taideteoksista_ja_muistomerkeist%C3%A4"
)
GEOJSON_ENDPOINT = "https://fiwiki-tools-web.toolforge.org/public_art_to_geojson.php"
DEFAULT_GEOJSON_URL = (
    "https://fiwiki-tools-web.toolforge.org/public_art_to_geojson.php?"
    "page_title=Luettelo_Orip%25C3%25A4%25C3%25A4n_julkisista_taideteoksista_ja_"
    "muistomerkeist%25C3%25A4"
)
DEFAULT_STATS_URL = (
    "https://fi.wikipedia.org/wiki/K%C3%A4ytt%C3%A4j%C3%A4:Fiwiki-tools-bot/"
    "Luettelot_Suomen_julkisista_taideteoksista_ja_muistomerkeist%C3%A4_"
    "-tilasto_20260622"
)
BOT_USERNAME = "aurorakiitäjä"
PUBLIC_ART_USER_AGENT = (
    "publicArtBot/1.0 "
    "(contact: https://fi.wikipedia.org/wiki/"
    "K%C3%A4ytt%C3%A4j%C3%A4:aurorakiit%C3%A4j%C3%A4)"
)
USER_AGENT = PUBLIC_ART_USER_AGENT
_PYWIKIBOT_CONFIGURED = False
_ORIGINAL_REQUEST_ADD_DEFAULTS = pywikibot_api.Request._add_defaults
_ORIGINAL_REQUEST_JSON_LOADS = pywikibot_api.Request._json_loads
_ORIGINAL_REQUEST_SUBMIT = pywikibot_api.Request.submit

COLUMN_ALIASES = {
    "Julkinen teos": {
        "julkinen teos", "teos", "teoksen nimi", "kohde", "nimi", "name",
        "muistomerkki", "muistolaatta", "patsas", "veturi", "vaivaisukko",
        "veturin kutsumanimi ja/tai nimi",
    },
    "Paikka": {
        "paikka", "sijainti", "paikka, kaupunginosa", "paikka, alue",
        "aiempi sijainti", "nykyinen sijainti", "osoite",
    },
    "Alue": {
        "alue", "alue (kaup.osa)", "paikkakunta", "kaupunginosa", "kunta",
        "kunnan osa",
    },
    "Kartalla": {"kartalla", "koordinaatit", "koodinaatit", "coordinates", "kartta"},
    "Tekijä": {"tekijä", "tekijä/t", "taiteilija", "suunnittelija", "valmistaja"},
    "Paljastusvuosi": {
        "paljastusvuosi", "vuosi", "paljastettu", "valmistumisvuosi",
        "valmistunut",
        "muistomerkiksi",
    },
    "Kuva": {"kuva", "image"},
    "WD": {"wd", "wikidata"},
}


class DataDifferenceError(ValueError):
    """Raised when the table data and reference GeoJSON differ."""

    def __init__(self, report: dict[str, Any]):
        super().__init__("Wikipedia-taulukko ja GeoJSON-vertailuaineisto eroavat")
        self.report = report


class CountDifferenceError(ValueError):
    """Raised when current JSON counts are lower than the statistics page."""

    def __init__(self, report: dict[str, Any]):
        super().__init__("JSONin lukumäärät ovat tilastosivun lukumääriä pienemmät")
        self.report = report


class WikimediaRateLimitError(RuntimeError):
    """Wikimedia rate limit was encountered; retrying is intentionally disabled."""


class LoginRequiredError(RuntimeError):
    """The required Pywikibot login could not be established."""


class _MaxlagRetry(RuntimeError):
    def __init__(self, delay: int):
        self.delay = delay
        super().__init__(f"Retry maxlag after {delay} seconds")


def _submit_with_maxlag_retries(request: Any) -> dict[str, Any]:
    """Retry only rejected maxlag requests, with two console-only waits."""
    request._public_art_maxlag_responses = 0
    while True:
        try:
            return _ORIGINAL_REQUEST_SUBMIT(request)
        except _MaxlagRetry as retry:
            clock = datetime.now(ZoneInfo("Europe/Helsinki")).strftime("%H:%M:%S")
            print(f"hetkinen {retry.delay} sekuntia {clock}", flush=True)
            time.sleep(retry.delay)


def _stop_on_api_rate_limit(request: Any) -> None:
    action = getattr(request, "action", "tuntematon")
    raise WikimediaRateLimitError(
        f"Wikimedian API-rate-limit saavutettiin (toiminto: {action}); ohjelma pysäytettiin"
    )


def _stop_on_http_rate_limit(response: Any, *args: Any, **kwargs: Any) -> None:
    if getattr(response, "status_code", None) == 429:
        retry_after = response.headers.get("retry-after")
        suffix = f", Retry-After: {retry_after} s" if retry_after else ""
        raise WikimediaRateLimitError(
            f"Wikimedia palautti HTTP 429 Too Many Requests{suffix}; ohjelma pysäytettiin"
        )


def _add_defaults_without_read_maxlag(request: Any) -> None:
    """Keep maxlag for writes but omit it from read-only API requests.

    Pywikibot otherwise retries a maxlag response with increasingly long
    sleeps even for userinfo and search queries. The request's ``write`` flag
    is set from its MediaWiki action before this method is called.
    """
    _ORIGINAL_REQUEST_ADD_DEFAULTS(request)
    if not request.write:
        request._params.pop("maxlag", None)


def _json_loads_stopping_on_third_maxlag(
    request: Any, response: Any
) -> dict[str, Any] | None:
    """Leave Pywikibot's lag-dependent sleep to our bounded retry loop."""
    result = _ORIGINAL_REQUEST_JSON_LOADS(request, response)
    error = result.get("error", {}) if isinstance(result, dict) else {}
    if error.get("code") == "maxlag":
        responses = getattr(request, "_public_art_maxlag_responses", 0) + 1
        request._public_art_maxlag_responses = responses
        if responses < 3:
            raise _MaxlagRetry(2 ** responses)
        lag = error.get("lag")
        suffix = f" (palvelimen viive: {lag} s)" if lag is not None else ""
        raise WikimediaRateLimitError(
            "Wikidata on tilapäisesti kuormittunut: kolmas maxlag-vastaus"
            f"{suffix}. Mitään ei tallennettu; yritä myöhemmin uudelleen."
        )
    return result


def configure_pywikibot() -> None:
    """Configure identity and fail-fast rate-limit handling once per process."""
    global _PYWIKIBOT_CONFIGURED
    if _PYWIKIBOT_CONFIGURED:
        return
    pywikibot.config.user_agent_format = PUBLIC_ART_USER_AGENT
    pywikibot.config.usernames["wikipedia"]["fi"] = BOT_USERNAME
    pywikibot.config.usernames["wikidata"]["wikidata"] = BOT_USERNAME

    # Read-only requests must not enter Pywikibot's escalating maxlag sleep.
    # Writes retain maxlag, while an explicit API/HTTP rate limit still stops
    # every request immediately. Pywikibot is pinned in requirements.txt
    # because these deliberately replace private handlers.
    pywikibot_api.Request._add_defaults = _add_defaults_without_read_maxlag
    pywikibot_api.Request._json_loads = _json_loads_stopping_on_third_maxlag
    pywikibot_api.Request.submit = _submit_with_maxlag_retries
    pywikibot_api.Request._ratelimited = _stop_on_api_rate_limit
    response_hooks = pywikibot_http.session.hooks.setdefault("response", [])
    if _stop_on_http_rate_limit not in response_hooks:
        response_hooks.append(_stop_on_http_rate_limit)
    _PYWIKIBOT_CONFIGURED = True


def normalized(text: str) -> str:
    """Normalize display text for reliable heading comparisons."""
    text = "".join(character for character in text if unicodedata.category(character) != "Cf")
    return re.sub(r"\s+", " ", text).strip().casefold()


def fetch_http_bytes(url: str, timeout: float = 30) -> bytes:
    """Fetch a non-Wikipedia HTTP resource (currently the Toolforge JSON)."""
    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read()
    except HTTPError as error:
        if error.code == 429:
            retry_after = error.headers.get("Retry-After")
            suffix = f", Retry-After: {retry_after} s" if retry_after else ""
            raise WikimediaRateLimitError(
                f"Wikimedia palautti HTTP 429 Too Many Requests{suffix}; ohjelma pysäytettiin"
            ) from error
        raise


def fetch_json(url: str, timeout: float = 30) -> Any:
    return json.loads(fetch_http_bytes(url, timeout=timeout))


def wikipedia_target(url: str) -> tuple[str, str]:
    """Return the Wikipedia language code and decoded page title from a URL."""
    parsed = urlparse(url)
    host_parts = (parsed.hostname or "").casefold().split(".")
    if len(host_parts) < 3 or host_parts[-2:] != ["wikipedia", "org"]:
        raise ValueError(f"URL ei ole Wikipedia-sivu: {url}")
    if not parsed.path.startswith("/wiki/"):
        raise ValueError(f"Wikipedia-URL ei sisällä /wiki/-sivupolkua: {url}")
    language = host_parts[0]
    title = unquote(parsed.path[len("/wiki/") :]).replace("_", " ")
    if not title:
        raise ValueError(f"Wikipedia-URLista puuttuu sivun nimi: {url}")
    return language, title


def logged_in_site(language: str) -> pywikibot.site.APISite:
    """Return a Pywikibot site authenticated as the required account."""
    configure_pywikibot()
    site = pywikibot.Site(language, "wikipedia", user=BOT_USERNAME)
    try:
        site.login(user=BOT_USERNAME)
    except WikimediaRateLimitError:
        raise
    except (PywikibotError, EOFError) as error:
        raise LoginRequiredError(
            f"Pywikibot-kirjautuminen käyttäjänä {BOT_USERNAME!r} epäonnistui: {error}"
        ) from error
    expected_user = site.username()
    actual_user = site.user()
    if not site.logged_in() or not expected_user or actual_user != expected_user:
        raise LoginRequiredError(
            "Pywikibot ei ole kirjautunut vaadittuna käyttäjänä "
            f"{expected_user or BOT_USERNAME!r} (istunnon käyttäjä: {actual_user!r})"
        )
    return site


def fetch_wikipedia_html(url: str) -> str:
    """Read a Wikipedia page as parsed HTML through Pywikibot/MediaWiki API."""
    language, title = wikipedia_target(url)
    site = logged_in_site(language)
    page = pywikibot.Page(site, title)
    return page.get_parsed_page(force=True)


def find_section_heading(soup: BeautifulSoup, section: str) -> Tag:
    wanted = normalized(section)
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        headline = heading.select_one(".mw-headline")
        text = headline.get_text(" ", strip=True) if headline else heading.get_text(" ", strip=True)
        # Vector adds an edit link to the heading; an exact prefix is still stable.
        if normalized(text) == wanted or normalized(text).startswith(wanted + " "):
            return heading
    raise ValueError(f"Osiota ei löytynyt: {section!r}")


def section_tables(heading: Tag) -> Iterator[Tag]:
    """Yield wikitables after heading, stopping at the next peer/higher heading."""
    level = int(heading.name[1])
    for element in heading.find_all_next():
        if element is not heading and re.fullmatch(r"h[1-6]", element.name or ""):
            if int(element.name[1]) <= level:
                break
        if element.name == "table" and "wikitable" in element.get("class", []):
            yield element


def clean_cell(cell: Tag) -> str:
    clone = BeautifulSoup(str(cell), "html.parser")
    # Superscripts in these list tables are references, explanatory footnotes or
    # maintenance templates, not part of the actual field value.
    for unwanted in clone.select("sup, .sortkey, .mw-editsection"):
        unwanted.decompose()
    text = re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def unique_headers(headers: list[str]) -> list[str]:
    result: list[str] = []
    counts: dict[str, int] = {}
    for index, header in enumerate(headers, start=1):
        base = header or f"Sarake {index}"
        counts[base] = counts.get(base, 0) + 1
        result.append(base if counts[base] == 1 else f"{base} ({counts[base]})")
    return result


def expanded_rows(table: Tag) -> Iterator[tuple[list[str], list[Tag]]]:
    """Expand rowspans/colspans and return cell text plus source elements."""
    spans: dict[int, tuple[int, str, Tag]] = {}
    for tr in table.find_all("tr"):
        direct_cells = tr.find_all(["th", "td"], recursive=False)
        if not direct_cells:
            continue
        values: list[str] = []
        elements: list[Tag] = []
        column = 0

        def consume_spans() -> None:
            nonlocal column
            while column in spans:
                remaining, value, element = spans[column]
                values.append(value)
                elements.append(element)
                if remaining <= 1:
                    del spans[column]
                else:
                    spans[column] = (remaining - 1, value, element)
                column += 1

        for cell in direct_cells:
            consume_spans()
            value = clean_cell(cell)
            colspan = max(1, int(cell.get("colspan", 1)))
            rowspan = max(1, int(cell.get("rowspan", 1)))
            for _ in range(colspan):
                values.append(value)
                elements.append(cell)
                if rowspan > 1:
                    spans[column] = (rowspan - 1, value, cell)
                column += 1
        consume_spans()
        yield values, elements


def cell_extras(cell: Tag, base_url: str) -> tuple[list[str], list[str]]:
    links = []
    images = []
    for anchor in cell.find_all("a", href=True):
        href = urljoin(base_url, anchor["href"])
        if href not in links:
            links.append(href)
    for image in cell.find_all("img", src=True):
        src = urljoin(base_url, image["src"])
        if src not in images:
            images.append(src)
    return links, images


def parse_table(table: Tag, base_url: str, table_number: int) -> list[dict]:
    rows = list(expanded_rows(table))
    if not rows:
        return []

    # The first row containing TH cells is the table header. This avoids relying
    # on any fixed column order or Finnish column names.
    header_index = 0
    for index, (_, cells) in enumerate(rows):
        if cells and all(cell.name == "th" for cell in cells):
            header_index = index
            break
    headers = unique_headers(rows[header_index][0])
    records = []
    for values, cells in rows[header_index + 1 :]:
        if cells and all(cell.name == "th" for cell in cells):
            continue
        values += [""] * (len(headers) - len(values))
        record = {header: values[i] for i, header in enumerate(headers)}
        links_by_column: dict[str, list[str]] = {}
        images_by_column: dict[str, list[str]] = {}
        for i, header in enumerate(headers):
            if i >= len(cells):
                continue
            links, images = cell_extras(cells[i], base_url)
            if links:
                links_by_column[header] = links
            if images:
                images_by_column[header] = images
        record["_taulukko"] = table_number
        if links_by_column:
            record["_linkit"] = links_by_column
        if images_by_column:
            record["_kuvat"] = images_by_column
        records.append(record)
    return records


def canonical_column(header: str) -> str | None:
    wanted = normalized(header)
    for canonical, aliases in COLUMN_ALIASES.items():
        if wanted in aliases:
            return canonical
    return None


def art_table_headers(table: Tag) -> list[str]:
    for values, cells in expanded_rows(table):
        if cells and all(cell.name == "th" for cell in cells):
            return unique_headers(values)
    return []


def is_art_table(table: Tag) -> bool:
    canonical = {canonical_column(header) for header in art_table_headers(table)}
    canonical.discard(None)
    return "Julkinen teos" in canonical and len(canonical) >= 2


def extract_all_art_tables(html: bytes | str, url: str) -> dict[str, Any]:
    """Extract every public-art table on a list page, including removed works."""
    soup = BeautifulSoup(html, "html.parser")
    tables = [table for table in soup.select("table.wikitable") if is_art_table(table)]
    items = [
        record
        for number, table in enumerate(tables, start=1)
        for record in parse_table(table, url, number)
    ]
    attach_references(soup, items, url)
    return {"lähde": url, "taulukoita": len(tables), "rivejä": len(items), "kohteet": items}


def attach_references(soup: BeautifulSoup, records: list[dict], base_url: str) -> None:
    """Attach Wikipedia citation details to the rows whose cells cite them."""
    for record in records:
        citation_urls = []
        for urls in record.get("_linkit", {}).values():
            for link in urls:
                fragment = urlparse(link).fragment
                if fragment.startswith("cite_note") and link not in citation_urls:
                    citation_urls.append(link)

        references = []
        for citation_url in citation_urls:
            fragment = unquote(urlparse(citation_url).fragment)
            reference = soup.find(id=fragment)
            if reference:
                clone = BeautifulSoup(str(reference), "html.parser")
                for unwanted in clone.select(".mw-cite-backlink, .mw-cite-backlink-error"):
                    unwanted.decompose()
                text = re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()
                external_links = []
                for anchor in reference.select("a.external[href], .reference-text a[href]"):
                    href = urljoin(base_url, anchor["href"])
                    if href != citation_url and href not in external_links:
                        external_links.append(href)
            else:
                text = ""
                external_links = []
            references.append(
                {
                    "teksti": text,
                    "wikipedia_url": citation_url,
                    "linkit": external_links,
                }
            )
        if references:
            record["_lähteet"] = references


def extract(html: bytes | str, url: str, section: str) -> dict:
    if not section.strip():
        data = extract_all_art_tables(html, url)
        data["osio"] = ""
        if not data["taulukoita"]:
            raise ValueError("Sivulta ei löytynyt julkisen taiteen taulukkoa")
        return data
    soup = BeautifulSoup(html, "html.parser")
    heading = find_section_heading(soup, section)
    tables = list(section_tables(heading))
    if not tables:
        raise ValueError(f"Osiosta {section!r} ei löytynyt wikitable-taulukoita")
    items = [
        record
        for number, table in enumerate(tables, start=1)
        for record in parse_table(table, url, number)
    ]
    attach_references(soup, items, url)
    return {
        "lähde": url,
        "osio": section,
        "taulukoita": len(tables),
        "rivejä": len(items),
        "kohteet": items,
    }


def coordinates_from_record(record: dict[str, Any]) -> tuple[float, float] | None:
    """Return (longitude, latitude), preferring precise GeoHack URL values."""
    for urls in record.get("_linkit", {}).values():
        for raw_url in urls:
            # BeautifulSoup has already decoded HTML attributes. Calling
            # html.unescape() here would interpret '&params' as the legacy
            # '&para' entity and corrupt the GeoHack query string.
            url = raw_url.replace("&amp;", "&")
            params = parse_qs(urlparse(url).query).get("params", [])
            if params:
                match = re.match(
                    r"^(-?\d+(?:\.\d+)?)_([NS])_(-?\d+(?:\.\d+)?)_([EW])(?:_|$)",
                    params[0],
                    flags=re.IGNORECASE,
                )
                if match:
                    latitude = float(match.group(1)) * (-1 if match.group(2).upper() == "S" else 1)
                    longitude = float(match.group(3)) * (-1 if match.group(4).upper() == "W" else 1)
                    return longitude, latitude

    # Fallback for tables whose coordinate cell has no GeoHack link.
    for header, value in record.items():
        if normalized(header) not in {"kartalla", "koordinaatit", "coordinates"}:
            continue
        match = re.search(
            r"(-?\d+(?:[.,]\d+)?)\s*°?\s*([NS])\D+"
            r"(-?\d+(?:[.,]\d+)?)\s*°?\s*([EW])",
            str(value),
            flags=re.IGNORECASE,
        )
        if match:
            latitude = float(match.group(1).replace(",", "."))
            longitude = float(match.group(3).replace(",", "."))
            latitude *= -1 if match.group(2).upper() == "S" else 1
            longitude *= -1 if match.group(4).upper() == "W" else 1
            return longitude, latitude
    return None


def record_name(record: dict[str, Any]) -> str:
    headers = {normalized(key): key for key in record if not key.startswith("_")}
    for candidate in COLUMN_ALIASES["Julkinen teos"]:
        key = headers.get(candidate)
        if key and str(record[key]).strip():
            return str(record[key]).strip()
    return ""


def comparable_name(value: str) -> str:
    """Remove presentation-only differences used by Wikipedia/Toolforge."""
    for _ in range(3):
        unescaped = html_module.unescape(value)
        if unescaped == value:
            break
        value = unescaped
    value = re.sub(r"\[[a-z]+\]\s*$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"tarvitaan\s+parempi\s+lähde", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\s+([.,;:!?])", r"\1", value)
    # Toolforge's HTML-to-text conversion joins or separates inline nodes
    # differently and may omit typographic punctuation. Compare semantic name
    # characters while coordinates and duplicate multiplicity remain separate.
    return "".join(character for character in normalized(value) if character.isalnum())


def geojson_features(data: Any) -> list[dict[str, Any]]:
    """Accept a FeatureCollection or Toolforge's list of collections."""
    collections = data if isinstance(data, list) else [data]
    features: list[dict[str, Any]] = []
    for collection in collections:
        if not isinstance(collection, dict) or collection.get("type") != "FeatureCollection":
            raise ValueError("GeoJSON ei ole FeatureCollection eikä lista FeatureCollectioneita")
        current = collection.get("features")
        if not isinstance(current, list):
            raise ValueError("GeoJSON FeatureCollectionilta puuttuu features-lista")
        features.extend(feature for feature in current if isinstance(feature, dict))
    return features


def compare_with_geojson(
    table_data: dict[str, Any], geojson_data: Any, tolerance: float = 0.000001
) -> dict[str, Any]:
    """Compare the shared structured fields: artwork name and Point coordinates."""
    table_points: list[dict[str, Any]] = []
    for record in table_data["kohteet"]:
        coordinates = coordinates_from_record(record)
        if coordinates is not None:
            table_points.append({"name": record_name(record), "coordinates": coordinates})

    reference_points: list[dict[str, Any]] = []
    invalid_features: list[int] = []
    for index, feature in enumerate(geojson_features(geojson_data), start=1):
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates")
        name = str((feature.get("properties") or {}).get("name", "")).strip()
        if (
            geometry.get("type") != "Point"
            or not isinstance(coordinates, list)
            or len(coordinates) < 2
            or not all(isinstance(value, (int, float)) for value in coordinates[:2])
            or not name
        ):
            invalid_features.append(index)
            continue
        reference_points.append(
            {"name": name, "coordinates": (float(coordinates[0]), float(coordinates[1]))}
        )

    by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for point in reference_points:
        by_name[comparable_name(point["name"])].append(point)

    missing: list[dict[str, Any]] = []
    coordinate_differences: list[dict[str, Any]] = []
    compared = 0
    for point in table_points:
        candidates = by_name[comparable_name(point["name"])]
        if not candidates:
            missing.append(point)
            continue
        expected_lon, expected_lat = point["coordinates"]
        best = min(
            candidates,
            key=lambda item: abs(item["coordinates"][0] - expected_lon)
            + abs(item["coordinates"][1] - expected_lat),
        )
        candidates.remove(best)
        compared += 1
        actual_lon, actual_lat = best["coordinates"]
        if abs(actual_lon - expected_lon) > tolerance or abs(actual_lat - expected_lat) > tolerance:
            coordinate_differences.append(
                {
                    "name": point["name"],
                    "taulukko": [expected_lon, expected_lat],
                    "geojson": [actual_lon, actual_lat],
                }
            )

    extra = [point for points in by_name.values() for point in points]
    report = {
        "ok": not (missing or extra or coordinate_differences or invalid_features),
        "taulukon_koordinaattirivejä": len(table_points),
        "geojson_pisteitä": len(reference_points),
        "verrattuja": compared,
        "koordinaattitoleranssi": tolerance,
        "puuttuu_geojsonista": missing,
        "ylimääräiset_geojsonissa": extra,
        "koordinaattierot": coordinate_differences,
        "virheelliset_geojson_kohteet": invalid_features,
    }
    return report


def extract_statistics_row(
    html: bytes | str, target_page_url: str, target_page_title: str | None = None
) -> dict[str, int]:
    """Find a page row in any statistics table, regardless of column order."""
    soup = BeautifulSoup(html, "html.parser")
    target_path = unquote(urlparse(target_page_url).path)
    target_title = comparable_name(target_page_title or target_path.rsplit("/", 1)[-1].replace("_", " "))

    for table in soup.select("table"):
        rows = list(expanded_rows(table))
        if not rows:
            continue
        header_index = next(
            (i for i, (_, cells) in enumerate(rows) if cells and all(c.name == "th" for c in cells)),
            None,
        )
        if header_index is None:
            continue
        headers = unique_headers(rows[header_index][0])
        page_index = next(
            (i for i, header in enumerate(headers) if normalized(header) in {"sivu", "page"}),
            None,
        )
        if page_index is None:
            continue
        for values, cells in rows[header_index + 1 :]:
            if page_index >= len(cells) or page_index >= len(values):
                continue
            page_text = values[page_index]
            hrefs = [
                urljoin(target_page_url, a["href"])
                for a in cells[page_index].find_all("a", href=True)
            ]
            path_match = any(unquote(urlparse(href).path) == target_path for href in hrefs)
            if not path_match and comparable_name(page_text) != target_title:
                continue
            statistics: dict[str, int] = {}
            for index, header in enumerate(headers):
                if index >= len(values):
                    continue
                raw_value = values[index].replace("\xa0", " ").strip()
                if re.fullmatch(r"\d+", raw_value):
                    statistics[header] = int(raw_value)
            if statistics:
                return statistics
    raise ValueError(f"Tilastosivulta ei löytynyt luettelosivun riviä: {target_page_url}")


def extract_statistics_rows(html: bytes | str) -> dict[str, dict[str, int]]:
    """Index every list-page row on the statistics page by normalized title."""
    soup = BeautifulSoup(html, "html.parser")
    result: dict[str, dict[str, int]] = {}
    for table in soup.select("table"):
        rows = list(expanded_rows(table))
        if not rows:
            continue
        header_index = next(
            (i for i, (_, cells) in enumerate(rows) if cells and all(c.name == "th" for c in cells)),
            None,
        )
        if header_index is None:
            continue
        headers = unique_headers(rows[header_index][0])
        page_index = next(
            (i for i, header in enumerate(headers) if normalized(header) in {"sivu", "page"}),
            None,
        )
        if page_index is None:
            continue
        for values, _ in rows[header_index + 1 :]:
            if page_index >= len(values) or not values[page_index]:
                continue
            statistics = {
                header: int(values[index].replace("\xa0", " ").strip())
                for index, header in enumerate(headers)
                if index < len(values)
                and re.fullmatch(r"\d+", values[index].replace("\xa0", " ").strip())
            }
            if statistics:
                result[comparable_name(values[page_index])] = statistics
    return result


def populated_count(records: list[dict[str, Any]], header: str) -> int:
    """Count values, treating image/link-only Wikipedia cells as populated."""
    aliases = COLUMN_ALIASES.get(header, {normalized(header)})
    count = 0
    for record in records:
        keys = {normalized(key): key for key in record if not key.startswith("_")}
        key = next((keys[alias] for alias in aliases if alias in keys), None)
        text_present = bool(key and str(record.get(key, "")).strip())
        links_present = bool(key and record.get("_linkit", {}).get(key))
        images_present = bool(key and record.get("_kuvat", {}).get(key))
        if text_present or links_present or images_present:
            count += 1
    return count


def compare_with_statistics(
    table_data: dict[str, Any], statistics: dict[str, int], adjust_section_scope: bool = True
) -> dict[str, Any]:
    """Require applicable current counts to be at least the older statistics counts."""
    records = table_data["kohteet"]
    aliases = {
        "julkinen teos": "Julkinen teos",
        "paikka": "Paikka",
        "alue": "Alue",
        "kartalla": "Kartalla",
        "tekijä": "Tekijä",
        "paljastusvuosi": "Paljastusvuosi",
        "kuva": "Kuva",
        "wikidata": "WD",
        "wd": "WD",
    }
    json_counts: dict[str, int] = {}
    reference_counts: dict[str, int] = {}
    minimum_counts: dict[str, int] = {}
    differences: list[dict[str, Any]] = []
    statistics_by_normalized_header = {normalized(key): value for key, value in statistics.items()}
    total_count = statistics_by_normalized_header.get("julkinen teos", 0)
    coordinate_count = statistics_by_normalized_header.get("kartalla", total_count)
    outside_selected_scope = (
        max(0, total_count - coordinate_count) if adjust_section_scope else 0
    )
    for stats_header, minimum in statistics.items():
        json_header = aliases.get(normalized(stats_header))
        if not json_header:
            continue
        current = populated_count(records, json_header)
        adjusted_minimum = (
            minimum
            if normalized(stats_header) == "kartalla"
            else max(0, minimum - outside_selected_scope)
        )
        json_counts[stats_header] = current
        reference_counts[stats_header] = minimum
        minimum_counts[stats_header] = adjusted_minimum
        if current < adjusted_minimum:
            differences.append(
                {
                    "kenttä": stats_header,
                    "json": current,
                    "tilastosivu": minimum,
                    "rajaukseen_sovitettu_vähimmäismäärä": adjusted_minimum,
                    "puuttuu_vähintään": adjusted_minimum - current,
                }
            )

    if not reference_counts:
        raise ValueError("Tilastorivillä ei ollut tunnistettuja lukumääräkenttiä")
    return {
        "ok": not differences,
        "vertailusääntö": "json >= rajaukseen sovitettu tilastosivun vähimmäismäärä",
        "tilaston_valitun_osion_ulkopuolisia_kohteita": outside_selected_scope,
        "json_lukumäärät": json_counts,
        "tilastosivun_lukumäärät": reference_counts,
        "rajaukseen_sovitetut_vähimmäismäärät": minimum_counts,
        "erot": differences,
        "rajaushuomautus": (
            "Tilaston koko sivun ja koordinaattikohteiden määrän erotus vähennetään "
            "muiden kenttien vähimmäismäärästä konservatiivisena rajauskorjauksena."
            if adjust_section_scope
            else "Koko sivun kaikki taidetaulukot ovat mukana; rajauskorjausta ei tehdä."
        ),
    }


def geojson_url_for_title(title: str) -> str:
    """Build Toolforge's expected double-encoded page_title query value."""
    once_encoded = quote(title.replace(" ", "_"), safe="_")
    return f"{GEOJSON_ENDPOINT}?page_title={quote(once_encoded, safe='_')}"


def category_page_url(site: pywikibot.site.APISite, title: str) -> str:
    return site.base_url("wiki/" + quote(title.replace(" ", "_"), safe="_:()"))


def process_category(args: argparse.Namespace, output: Path) -> tuple[dict[str, Any], int]:
    language, category_title = wikipedia_target(args.category_url)
    site = logged_in_site(language)
    category = pywikibot.Category(site, category_title)
    members = list(category.members())
    pages = [page for page in members if int(page.namespace()) != 10]
    skipped = [
        {"otsikko": page.title(), "syy": "Mallinesivu ei ole aineistoluettelo"}
        for page in members
        if int(page.namespace()) == 10
    ]

    stats_html = (
        args.stats_file.read_bytes() if args.stats_file else fetch_wikipedia_html(args.stats_url)
    )
    statistics_by_title = extract_statistics_rows(stats_html)
    page_results: list[dict[str, Any]] = []
    failed_pages = 0
    total_rows = 0
    completed_by_title: dict[str, dict[str, Any]] = {}
    if output.exists():
        try:
            checkpoint = json.loads(output.read_text(encoding="utf-8"))
            if checkpoint.get("luokka") == args.category_url:
                completed_by_title = {
                    item["otsikko"]: item
                    for item in checkpoint.get("sivut", [])
                    if isinstance(item, dict)
                    and item.get("otsikko")
                    and (not checkpoint.get("valmis") or not item.get("virheet"))
                }
                print(
                    f"Käytetään aiempia hyväksyttyjä tuloksia: "
                    f"{len(completed_by_title)} sivua; muut tarkistetaan uudelleen",
                    flush=True,
                )
        except (OSError, json.JSONDecodeError):
            completed_by_title = {}

    for index, page in enumerate(pages, start=1):
        title = page.title()
        if title in completed_by_title:
            result = completed_by_title[title]
            page_results.append(result)
            total_rows += int(result.get("rivejä", 0))
            failed_pages += bool(result.get("virheet"))
            continue
        url = category_page_url(site, title)
        result: dict[str, Any] = {"otsikko": title, "lähde": url, "virheet": []}
        try:
            parsed_page = page
            seen_redirects = set()
            while parsed_page.isRedirectPage():
                if parsed_page.title() in seen_redirects:
                    raise ValueError(f"Uudelleenohjaussilmukka: {parsed_page.title()}")
                seen_redirects.add(parsed_page.title())
                parsed_page = parsed_page.getRedirectTarget()
            parsed_url = category_page_url(site, parsed_page.title())
            if parsed_page.title() != title:
                result["uudelleenohjattu_sivulle"] = parsed_page.title()
            parsed = extract_all_art_tables(
                parsed_page.get_parsed_page(force=True), parsed_url
            )
            result.update(parsed)
            total_rows += parsed["rivejä"]

            if not args.skip_geojson_check:
                geo_url = geojson_url_for_title(title)
                geo_report = compare_with_geojson(
                    parsed, fetch_json(geo_url), args.coordinate_tolerance
                )
                result["geojson_tarkistus"] = {"lähde": geo_url, **geo_report}
                if not geo_report["ok"]:
                    result["virheet"].append("GeoJSON-aineisto eroaa")

            if not args.skip_stats_check:
                statistics = statistics_by_title.get(comparable_name(title)) or statistics_by_title.get(
                    comparable_name(parsed_page.title())
                )
                if statistics is None:
                    result["virheet"].append("Sivua ei löydy tilastosivulta")
                else:
                    stats_report = compare_with_statistics(
                        parsed, statistics, adjust_section_scope=False
                    )
                    result["tilastosivun_tarkistus"] = {
                        "lähde": args.stats_url,
                        **stats_report,
                    }
                    if not stats_report["ok"]:
                        result["virheet"].append("Lukumäärä alittaa tilastosivun arvon")
        except WikimediaRateLimitError:
            raise
        except (OSError, HTTPError, URLError, json.JSONDecodeError, PywikibotError, ValueError) as error:
            result["virheet"].append(f"Käsittelyvirhe: {error}")

        if result["virheet"]:
            failed_pages += 1
        page_results.append(result)
        status = "OK" if not result["virheet"] else "VIRHE"
        print(
            f"[{index}/{len(pages)}] {status}: {title} "
            f"({result.get('rivejä', 0)} riviä)",
            flush=True,
        )
        if index % 10 == 0:
            checkpoint = {
                "luokka": args.category_url,
                "valmis": False,
                "käsiteltyjä_sivuja": index,
                "sivuja_yhteensä": len(pages),
                "rivejä": total_rows,
                "sivut": page_results,
            }
            output.write_text(
                json.dumps(checkpoint, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

    data = {
        "luokka": args.category_url,
        "valmis": True,
        "luokan_jäseniä": len(members),
        "käsiteltyjä_sivuja": len(pages),
        "ohitettuja_jäseniä": skipped,
        "rivejä": total_rows,
        "tarkistuksissa_epäonnistuneita_sivuja": failed_pages,
        "sivut": page_results,
    }
    return data, failed_pages


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help="Wikipedia-sivun URL")
    parser.add_argument(
        "--category-url",
        help="Käsittele kaikki luokan luettelosivut yhden --url-sivun sijasta",
    )
    parser.add_argument("--section", default=DEFAULT_SECTION, help="Luettavan osion otsikko")
    parser.add_argument("--output", type=Path, help="Tulostiedosto")
    parser.add_argument("--html-file", type=Path, help="Lue HTML paikallisesta tiedostosta")
    parser.add_argument("--geojson-url", default=DEFAULT_GEOJSON_URL, help="Vertailuaineiston URL")
    parser.add_argument("--geojson-file", type=Path, help="Lue vertailu-GeoJSON tiedostosta")
    parser.add_argument(
        "--skip-geojson-check", action="store_true", help="Ohita GeoJSON-ristiintarkistus"
    )
    parser.add_argument(
        "--coordinate-tolerance",
        type=float,
        default=0.000001,
        help="Sallittu koordinaattiero asteina (oletus: 0.000001)",
    )
    parser.add_argument("--stats-url", default=DEFAULT_STATS_URL, help="Tilastosivun URL")
    parser.add_argument("--stats-file", type=Path, help="Lue tilastosivu paikallisesta HTML-tiedostosta")
    parser.add_argument(
        "--skip-stats-check", action="store_true", help="Ohita tilastosivun lukumäärätarkistus"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output = args.output or Path(
        "suomen_julkiset_taideteokset.json"
        if args.category_url
        else "oripaa_taideteokset.json"
    )
    try:
        if args.category_url:
            if args.html_file or args.geojson_file:
                raise ValueError(
                    "--html-file ja --geojson-file eivät sovellu koko luokan käsittelyyn"
                )
            data, failed_pages = process_category(args, output)
            output.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            if failed_pages:
                print(
                    f"Virhe: {failed_pages} sivun tarkistus epäonnistui; raportti: {output}",
                    file=sys.stderr,
                )
                return 6
            print(
                f"Tallennettu {data['rivejä']} riviä {data['käsiteltyjä_sivuja']} "
                f"sivulta: {output}"
            )
            return 0

        html = args.html_file.read_bytes() if args.html_file else fetch_wikipedia_html(args.url)
        data = extract(html, args.url, args.section)
        if not args.skip_geojson_check:
            geojson = (
                json.loads(args.geojson_file.read_text(encoding="utf-8"))
                if args.geojson_file
                else fetch_json(args.geojson_url)
            )
            report = compare_with_geojson(data, geojson, args.coordinate_tolerance)
            if not report["ok"]:
                raise DataDifferenceError(report)
            data["geojson_tarkistus"] = {
                "lähde": str(args.geojson_file or args.geojson_url),
                **report,
            }
        if not args.skip_stats_check:
            stats_html = (
                args.stats_file.read_bytes()
                if args.stats_file
                else fetch_wikipedia_html(args.stats_url)
            )
            statistics = extract_statistics_row(stats_html, args.url)
            stats_report = compare_with_statistics(data, statistics)
            if not stats_report["ok"]:
                raise CountDifferenceError(stats_report)
            data["tilastosivun_tarkistus"] = {
                "lähde": str(args.stats_file or args.stats_url),
                **stats_report,
            }
        output.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except DataDifferenceError as error:
        print(f"Virhe: {error}", file=sys.stderr)
        print(json.dumps(error.report, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    except CountDifferenceError as error:
        print(f"Virhe: {error}", file=sys.stderr)
        print(json.dumps(error.report, ensure_ascii=False, indent=2), file=sys.stderr)
        return 3
    except WikimediaRateLimitError as error:
        print(f"Virhe: {error}", file=sys.stderr)
        return 4
    except LoginRequiredError as error:
        print(f"Virhe: {error}", file=sys.stderr)
        return 5
    except (
        OSError,
        HTTPError,
        URLError,
        json.JSONDecodeError,
        PywikibotError,
        ValueError,
    ) as error:
        print(f"Virhe: {error}", file=sys.stderr)
        return 1
    print(
        f"Tallennettu {data['rivejä']} riviä {data['taulukoita']} taulukosta: {output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
