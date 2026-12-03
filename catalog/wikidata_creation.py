from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from django.core import signing
from django.conf import settings

from wikipedia_tables_to_json import (
    BOT_USERNAME,
    DEFAULT_URL,
    configure_pywikibot,
    coordinates_from_record,
    normalized,
)

from .models import WikiItem
from .services import fetch_wikidata_data, wikidata_login_status


WORK_OF_ART_QID = "Q838948"
PUBLIC_ART_QID = "Q557141"
FINLAND_QID = "Q33"
ORIPAA_QID = "Q582140"
ORIPAA_LOCATION_QIDS: dict[str, str] = {}
LOCAL_ART_TYPES_FILE = settings.BASE_DIR / "oripaa_taideteokset_lajityypit.json"
VERIFIED_CREATORS_FILE = settings.BASE_DIR / "oripaa_taideteokset_tekijat_wikidata.json"
EDIT_SUMMARY = "Lisätään julkinen taideteos fi-wikipedian luettelon perusteella"
SIGNING_SALT = "catalog.wikidata-creation.v1"
wikidata_logger = logging.getLogger("catalog.wikidata")

PROPERTY_LABELS = {
    "P31": "esiintymä kohteesta",
    "P136": "lajityyppi",
    "P170": "tekijä",
    "P571": "valmistumisajankohta",
    "P625": "koordinaatit",
    "P276": "sijainti",
    "P131": "sijaitsee hallinnollisessa alueyksikössä",
    "P17": "valtio",
}

ART_TYPE_ITEMS = {
    "veistos": ("Q860861", "veistos"),
    "rintakuva": ("Q241045", "rintakuva"),
    "muraali": ("Q219423", "seinämaalaus"),
    "lasimaalaus": ("Q1473346", "lasimaalaus"),
    "reliefi": ("Q245117", "kohokuva"),
    "monumentti": ("Q4989906", "monumentti"),
    "luonnonmuistomerkki": ("Q23790", "luonnonmuistomerkki"),
    "muinaisjäännös": ("Q839954", "muinaisjäännös"),
    "taidekäytävä": ("Q2740415", "paikkasidonnainen taide"),
    "valoinstallaatio": ("Q1823448", "valoinstallaatio"),
    "kalliopiirros": ("Q214334", "kalliopiirros"),
    "taruolento": ("Q2239243", "taruolento"),
    "mosaiikki": ("Q133067", "mosaiikki"),
    "graafinen betoni": ("Q11860606", "graafinen betoni"),
    "car art": ("Q662712", "car art"),
    "graffiti": ("Q17516", "katutaide"),
    "pop-taide": ("Q134147", "pop-taide"),
    "poliittinen taide": ("Q7251595", "poliittinen taide"),
    "sankarimuistomerkki": ("Q575759", "sankarimuistomerkki"),
    "muistomerkki": ("Q5003624", "muistomerkki"),
    "muistokivi": ("Q11734477", "muistokivi"),
    "muistolaatta": ("Q721747", "muistolaatta"),
    "obeliski": ("Q170980", "obeliski"),
    "ympäristötaideteos": ("Q21042249", "ympäristötaideteos"),
    "installaatio": ("Q20437094", "installaatio"),
    "valoteos": ("Q29885984", "valoteos"),
}
ART_TYPE_TERMS = {
    "veistos": {"fi": "veistos", "sv": "skulptur", "en": "sculpture"},
    "obeliski": {"fi": "obeliski", "sv": "obelisk", "en": "obelisk"},
    "rintakuva": {"fi": "rintakuva", "sv": "byst", "en": "bust"},
    "muraali": {"fi": "seinämaalaus", "sv": "muralmålning", "en": "mural"},
    "lasimaalaus": {
        "fi": "lasimaalaus",
        "sv": "glasmålning",
        "en": "stained glass",
    },
    "reliefi": {"fi": "kohokuva", "sv": "relief", "en": "relief sculpture"},
    "monumentti": {"fi": "monumentti", "sv": "monument", "en": "monument"},
    "luonnonmuistomerkki": {
        "fi": "luonnonmuistomerkki",
        "sv": "naturminne",
        "en": "natural monument",
    },
    "muinaisjäännös": {
        "fi": "muinaisjäännös",
        "sv": "fornlämning",
        "en": "ancient monument",
    },
    "taidekäytävä": {
        "fi": "paikkasidonnainen taideteos",
        "sv": "platsspecifikt konstverk",
        "en": "site-specific artwork",
    },
    "valoinstallaatio": {
        "fi": "valoinstallaatio",
        "sv": "ljusinstallation",
        "en": "light installation",
    },
    "kalliopiirros": {
        "fi": "kalliopiirros",
        "sv": "grottmålning",
        "en": "cave painting",
    },
    "taruolento": {
        "fi": "taruolento",
        "sv": "mytologisk varelse",
        "en": "mythical creature",
    },
    "mosaiikki": {
        "fi": "mosaiikki",
        "sv": "mosaik",
        "en": "mosaic",
    },
    "graafinen betoni": {
        "fi": "graafinen betoni",
        "sv": "grafisk betong",
        "en": "graphic concrete",
    },
    "car art": {
        "fi": "autotaide",
        "sv": "bilkonst",
        "en": "car art",
    },
    "graffiti": {
        "fi": "katutaideteos",
        "sv": "gatukonstverk",
        "en": "street artwork",
    },
    "pop-taide": {
        "fi": "pop-taideteos",
        "sv": "popkonstverk",
        "en": "pop artwork",
    },
    "poliittinen taide": {
        "fi": "poliittinen taideteos",
        "sv": "politiskt konstverk",
        "en": "political artwork",
    },
    "sankarimuistomerkki": {
        "fi": "sankarimuistomerkki",
        "sv": "krigsmonument",
        "en": "war memorial",
    },
    "muistomerkki": {"fi": "muistomerkki", "sv": "minnesmärke", "en": "memorial"},
    "muistokivi": {"fi": "muistokivi", "sv": "minnessten", "en": "memorial stone"},
    "muistolaatta": {"fi": "muistolaatta", "sv": "minnestavla", "en": "commemorative plaque"},
    "ympäristötaideteos": {
        "fi": "ympäristötaideteos",
        "sv": "miljökonstverk",
        "en": "environmental artwork",
    },
    "installaatio": {
        "fi": "installaatio",
        "sv": "installation",
        "en": "installation artwork",
    },
    "valoteos": {"fi": "valoteos", "sv": "ljuskonstverk", "en": "light sculpture"},
    "": {"fi": "taideteos", "sv": "konstverk", "en": "work of art"},
}
FINNISH_LOCATION_FORMS = {
    "lahti": "Lahdessa",
    "nastola": "Nastolassa",
    "mukkula": "Mukkulassa",
    "koski tl": "Koski Tl:ssä",
    "jyväskylä": "Jyväskylässä",
    "oripää": "Oripäässä",
}


class WikidataCreationError(RuntimeError):
    pass


def _qid_from_url(url: str) -> str:
    match = re.search(r"(?:/wiki/|Special:EntityData/)(Q\d+)", url or "", re.I)
    return match.group(1).upper() if match else ""


def item_existing_qid(item: WikiItem) -> str:
    qid = _qid_from_url(item.wikidata_url)
    if qid:
        return qid
    for key in ("WD", "Wikidata"):
        for url in item.raw_data.get("_linkit", {}).get(key, []):
            qid = _qid_from_url(url)
            if qid:
                return qid
    return ""


def _wikipedia_title(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname != "fi.wikipedia.org" or not parsed.path.startswith("/wiki/"):
        return ""
    title = unquote(parsed.path[len("/wiki/") :]).replace("_", " ").split("#", 1)[0]
    return title if title and ":" not in title else ""


def _linked_qids(repo: Any, urls: list[str]) -> list[str]:
    import pywikibot
    from pywikibot.exceptions import NoPageError, NoWikibaseEntityError

    wikipedia = pywikibot.Site("fi", "wikipedia", user=BOT_USERNAME)
    result = []
    for url in urls:
        title = _wikipedia_title(url)
        if not title:
            continue
        try:
            qid = pywikibot.Page(wikipedia, title).data_item().id
        except (NoPageError, NoWikibaseEntityError):
            continue
        if qid not in result:
            result.append(qid)
    return result


def _entity_label(repo: Any, qid: str) -> str:
    import pywikibot

    entity = pywikibot.ItemPage(repo, qid)
    entity.get(get_redirect=True)
    return entity.labels.get("fi") or entity.labels.get("en") or qid


def _entity_labels(repo: Any, qid: str) -> dict[str, str]:
    import pywikibot

    entity = pywikibot.ItemPage(repo, qid)
    entity.get(get_redirect=True)
    fallback = entity.labels.get("fi") or entity.labels.get("en") or qid
    return {
        language: entity.labels.get(language) or fallback
        for language in ("fi", "sv", "en")
    }


def _location_from_item(item: WikiItem, repo: Any) -> tuple[str, dict[str, str]]:
    """Resolve a linked village or other specific location from Alue."""
    links = item.raw_data.get("_linkit", {})
    area_qids = _linked_qids(repo, list(links.get("Alue", [])))
    if area_qids:
        location_qid = area_qids[0]
        return location_qid, _entity_labels(repo, location_qid)

    if _comparable_url(item.wiki_list.source_url) == _comparable_url(DEFAULT_URL):
        location_qid = ORIPAA_LOCATION_QIDS.get(normalized(item.area), "")
        if location_qid:
            return location_qid, _entity_labels(repo, location_qid)

        # A linked landmark is more precise than an unresolved red-linked area.
        place_qids = _linked_qids(repo, list(links.get("Paikka", [])))
        if place_qids:
            location_qid = place_qids[0]
            return location_qid, _entity_labels(repo, location_qid)
    return "", {}


def _administrative_area_from_item(item: WikiItem, repo: Any) -> tuple[str, dict[str, str]]:
    """Resolve P131, using Oripää for every row in the Oripää list."""
    import pywikibot
    from pywikibot.exceptions import NoPageError

    if _comparable_url(item.wiki_list.source_url) == _comparable_url(DEFAULT_URL):
        return ORIPAA_QID, _entity_labels(repo, ORIPAA_QID)

    links = item.raw_data.get("_linkit", {})
    location_qid, location_labels = _location_from_item(item, repo)
    if location_qid:
        return location_qid, location_labels

    for linked_qid in _linked_qids(repo, list(links.get("Paikka", []))):
        try:
            linked_item = pywikibot.ItemPage(repo, linked_qid)
            linked_item.get(get_redirect=True)
        except NoPageError:
            continue
        for claim in linked_item.claims.get("P131", []):
            target = claim.getTarget()
            target_qid = getattr(target, "id", "")
            if target_qid:
                return target_qid, _entity_labels(repo, target_qid)
    return "", {}


def _description_values(
    art_type: str, area_labels: dict[str, str]
) -> dict[str, str]:
    terms = ART_TYPE_TERMS.get(art_type, ART_TYPE_TERMS[""])
    fi_name = area_labels.get("fi", "")
    sv_name = area_labels.get("sv", "") or fi_name
    en_name = area_labels.get("en", "") or fi_name
    if fi_name:
        fi_location = FINNISH_LOCATION_FORMS.get(
            fi_name.casefold(), f"Suomessa; sijaintialue {fi_name}"
        )
        fi = f"julkinen {terms['fi']} {fi_location}"
    else:
        fi = f"julkinen {terms['fi']} Suomessa"
    sv = (
        f"{terms['sv']} i offentlig miljö i {sv_name}, Finland"
        if sv_name
        else f"{terms['sv']} i offentlig miljö i Finland"
    )
    en = (
        f"public {terms['en']} in {en_name}, Finland"
        if en_name
        else f"public {terms['en']} in Finland"
    )
    return {"fi": fi, "sv": sv, "en": en}


def list_finnish_description(item: WikiItem) -> str:
    art_type = _art_type(item).get("value", "")
    return _description_values(art_type, {"fi": "Oripää"})["fi"]


def _entity_value(qid: str) -> dict[str, Any]:
    return {"entity-type": "item", "numeric-id": int(qid[1:]), "id": qid}


def _snak(property_id: str, datatype: str, value: Any, value_type: str) -> dict[str, Any]:
    return {
        "snaktype": "value",
        "property": property_id,
        "datavalue": {"value": value, "type": value_type},
        "datatype": datatype,
    }


def _reference(source_url: str | list[str], retrieved: date) -> dict[str, Any]:
    source_urls = [source_url] if isinstance(source_url, str) else source_url
    source_urls = list(dict.fromkeys(url for url in source_urls if url))
    wikimedia_urls = []
    external_urls = []
    for url in source_urls:
        hostname = (urlparse(url).hostname or "").casefold()
        if hostname.endswith(".wikipedia.org") or hostname.endswith(".wikimedia.org"):
            wikimedia_urls.append(url)
        else:
            external_urls.append(url)
    snaks = {
        "P813": [
            _snak(
                "P813",
                "time",
                {
                    "time": f"+{retrieved:%Y-%m-%d}T00:00:00Z",
                    "timezone": 0,
                    "before": 0,
                    "after": 0,
                    "precision": 11,
                    "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
                },
                "time",
            )
        ],
    }
    if wikimedia_urls:
        snaks["P4656"] = [
            _snak("P4656", "url", url, "string") for url in wikimedia_urls
        ]
    if external_urls:
        snaks["P854"] = [
            _snak("P854", "url", url, "string") for url in external_urls
        ]
    order = [
        property_id
        for property_id in ("P4656", "P854", "P813")
        if property_id in snaks
    ]
    return {"snaks": snaks, "snaks-order": order}


def _wikidata_utc_date() -> date:
    """Use Wikidata's UTC calendar day for retrieved dates."""
    return datetime.now(timezone.utc).date()


def _statement(property_id: str, datatype: str, value: Any, value_type: str, source_url: str | list[str]) -> dict[str, Any]:
    statement = {
        "mainsnak": _snak(property_id, datatype, value, value_type),
        "type": "statement",
        "rank": "normal",
    }
    source_urls = [source_url] if isinstance(source_url, str) else source_url
    if any(source_urls):
        statement["references"] = [_reference(source_urls, _wikidata_utc_date())]
    return statement


def _add_entity_claim(
    claims: dict[str, list[dict[str, Any]]],
    property_id: str,
    qid: str,
    source_url: str | list[str],
) -> None:
    claims.setdefault(property_id, []).append(
        _statement(property_id, "wikibase-item", _entity_value(qid), "wikibase-entityid", source_url)
    )


def _display_claim(property_id: str, value: str) -> dict[str, str]:
    return {"property": property_id, "label": PROPERTY_LABELS[property_id], "value": value}


def _comparable_url(url: str) -> str:
    return unquote(url or "").rstrip("/").casefold()


def _usable_reference_url(url: str) -> bool:
    parsed = urlparse(url or "")
    query = parse_qs(parsed.query)
    return bool(
        parsed.scheme in {"http", "https"}
        and parsed.netloc
        and query.get("action") != ["edit"]
        and query.get("redlink") != ["1"]
    )


def _local_art_type(item: WikiItem, path: Any = LOCAL_ART_TYPES_FILE) -> dict[str, str]:
    """Find the row's curated art type in the local enriched JSON snapshot."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError, AttributeError) as error:
        raise WikidataCreationError(f"Paikallista teostyyppitiedostoa ei voitu lukea: {error}") from error
    if _comparable_url(data.get("lähde", "")) != _comparable_url(item.wiki_list.source_url):
        return {}
    records = data.get("kohteet", [])
    if not isinstance(records, list):
        raise WikidataCreationError("Paikallisen teostyyppitiedoston kohteet ei ole lista.")

    candidates = []
    index = item.source_index - 1
    if 0 <= index < len(records):
        candidates.append(records[index])
    candidates.extend(
        record
        for record in records
        if record not in candidates
        and normalized(str(record.get("Julkinen teos", ""))) == normalized(item.name)
    )
    for record in candidates:
        if normalized(str(record.get("Julkinen teos", ""))) != normalized(item.name):
            continue
        coordinates = coordinates_from_record(record)
        if coordinates and item.latitude is not None and item.longitude is not None:
            # Display coordinates may be rounded compared with the GeoHack
            # values stored by the parser; about 10 metres is still the same row.
            if abs(coordinates[0] - item.longitude) > 0.0001 or abs(coordinates[1] - item.latitude) > 0.0001:
                continue
        art_type = normalized(str(record.get("lajityyppi", "")))
        if art_type:
            return {
                "value": art_type,
                "detail": str(record.get("lajityypin_tarkenne", "")),
                "basis": str(record.get("lajityypin_peruste", "")),
                "confidence": str(record.get("lajityypin_varmuus", "")),
                "sources": [
                    str(url)
                    for url in data.get("lajityyppiluokitus", {}).get("lähteet", [])
                    if url
                ],
            }
    return {}


def _art_type(item: WikiItem) -> dict[str, str]:
    return _name_based_art_type(item.name) or _local_art_type(item)


def _name_based_art_type(name: str) -> dict[str, str]:
    """Infer explicit art types from whole words in the work's name."""
    comparable_name = normalized(name)
    if re.search(r"\bobeliski\b", comparable_name):
        return {
            "value": "obeliski",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\brintakuva\b", comparable_name):
        return {
            "value": "rintakuva",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bsankarimuistomerkki\b", comparable_name):
        return {
            "value": "sankarimuistomerkki",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(
        r"\b(?:jääkärimuistomerkki|hautamuistoristi|hautamuistomerkki|muistoristi|risti)\b",
        comparable_name,
    ):
        return {
            "value": "muistomerkki",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bsankaripatsas\b", comparable_name):
        return {
            "value": "veistos",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bsijaintipaikan\s+laatta\b", comparable_name):
        return {
            "value": "muistolaatta",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:muistotaulu|muistolaatta|minnesplakett)\b", comparable_name):
        return {
            "value": "muistolaatta",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:muistokivi|veteraanikivi|minnessten)\b", comparable_name):
        return {
            "value": "muistokivi",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:muistomerkki|muistolle|minnesmärke|muistoteksti)\b", comparable_name):
        return {
            "value": "muistomerkki",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bmonumentti\b", comparable_name):
        return {
            "value": "monumentti",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bluonnonmuistomerkki\b", comparable_name):
        return {
            "value": "luonnonmuistomerkki",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bmuinaisjäännös\b", comparable_name):
        return {
            "value": "muinaisjäännös",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bkalmisto\b", comparable_name):
        return {
            "value": "muinaisjäännös",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\btaidekäytävä\b", comparable_name):
        return {
            "value": "taidekäytävä",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bvaloinstallaatio\b", comparable_name):
        return {
            "value": "valoinstallaatio",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bkalliopiirros\b", comparable_name):
        return {
            "value": "kalliopiirros",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\btaruolento\b", comparable_name):
        return {
            "value": "taruolento",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:mosaiikkilintu|mosaiikki)\b", comparable_name):
        return {
            "value": "mosaiikki",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bgraafinen\s+betoni\b", comparable_name):
        return {
            "value": "graafinen betoni",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:car\s+art|art\s+car)\b", comparable_name):
        return {
            "value": "car art",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bgraffiti\b", comparable_name):
        return {
            "value": "graffiti",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bpop(?:-|\s+)taide\b", comparable_name):
        return {
            "value": "pop-taide",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bpoliittinen\s+taide\b", comparable_name):
        return {
            "value": "poliittinen taide",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:tilateos|ympäristötaideteos)\b", comparable_name):
        return {
            "value": "ympäristötaideteos",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\bpuuveistos\w*\b", comparable_name):
        return {
            "value": "veistos",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:patsas|veistos)\b", comparable_name):
        return {
            "value": "veistos",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\breliefi\b", comparable_name):
        return {
            "value": "reliefi",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\b(?:muraali|ulkoseinämaalaus)\b", comparable_name):
        return {
            "value": "muraali",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    if re.search(r"\blasimaalaus\b", comparable_name):
        return {
            "value": "lasimaalaus",
            "basis": "teoksen nimi",
            "confidence": "korkea",
        }
    return {}


def _verified_creators(
    item: WikiItem, path: Any = VERIFIED_CREATORS_FILE
) -> dict[str, Any]:
    """Read explicitly verified creator QIDs for this work from the local audit."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"matched": False, "creators": [], "unresolved": []}
    except (OSError, json.JSONDecodeError, AttributeError) as error:
        raise WikidataCreationError(
            f"Paikallista varmennettujen tekijöiden tiedostoa ei voitu lukea: {error}"
        ) from error
    rows = data.get("teokset", [])
    if not isinstance(rows, list):
        raise WikidataCreationError("Tekijätiedoston teokset ei ole lista.")
    if _comparable_url(item.wiki_list.source_url) != _comparable_url(DEFAULT_URL):
        return {"matched": False, "creators": [], "unresolved": []}

    candidates = [row for row in rows if row.get("numero") == item.source_index]
    candidates.extend(
        row
        for row in rows
        if row not in candidates
        and normalized(str(row.get("teos", ""))) == normalized(item.name)
        and normalized(str(row.get("tekijätieto_luettelossa", ""))) == normalized(item.artist)
    )
    row = next(
        (
            candidate
            for candidate in candidates
            if normalized(str(candidate.get("teos", ""))) == normalized(item.name)
            and normalized(str(candidate.get("tekijätieto_luettelossa", "")))
            == normalized(item.artist)
        ),
        None,
    )
    if row is None:
        return {"matched": False, "creators": [], "unresolved": []}

    work_sources = [
        str(source.get("url", ""))
        for source in row.get("teoslähte", [])
        if source.get("url") and _usable_reference_url(str(source["url"]))
    ]
    creators = []
    unresolved = []
    for creator in row.get("tekijät", []):
        qid = str(creator.get("qid") or "").upper()
        verified = creator.get("Wikidata-kohde_löytyi") is True and bool(
            re.fullmatch(r"Q\d+", qid)
        )
        if not verified:
            name = str(creator.get("nimi_luettelossa", ""))
            if name:
                unresolved.append(name)
            continue
        direct_sources = [
            str(source.get("url", ""))
            for source in creator.get("lähteet", [])
            if source.get("url")
            and _usable_reference_url(str(source["url"]))
            and source.get("tyyppi")
            in {"luettelon tekijä-wikilinkki", "tekijän Wikipedia-artikkeli"}
        ]
        creators.append(
            {
                "qid": qid,
                "name": str(
                    creator.get("wikidata_nimi")
                    or creator.get("nimi_luettelossa")
                    or qid
                ),
                "listed_name": str(creator.get("nimi_luettelossa", "")),
                "temporal_status": str(creator.get("ajallinen_mahdollisuus", "")),
                "temporal_explanation": str(
                    creator.get("ajallisen_tarkistuksen_selite", "")
                ),
                "sources": list(dict.fromkeys(work_sources + direct_sources)),
            }
        )
    return {
        "matched": True,
        "creators": creators,
        "unresolved": unresolved,
        "checked": str(data.get("tarkistettu", "")),
    }


def build_wikidata_draft(
    item: WikiItem,
    repo: Any | None = None,
    approved_sources: dict[str, list[str]] | None = None,
    *,
    include_references: bool = True,
) -> dict[str, Any]:
    """Build the exact one-edit entity payload and a human-readable preview."""
    import pywikibot

    existing_qid = item_existing_qid(item)
    if existing_qid:
        raise WikidataCreationError(f"Kohteella on jo Wikidata-tunniste {existing_qid}; luonti ohitetaan.")
    if not item.name.strip():
        raise WikidataCreationError("Nimetöntä kohdetta ei voi luoda Wikidataan.")
    if approved_sources is None:
        from .source_review import approved_sources_by_field

        approved_sources = approved_sources_by_field(item)

    configure_pywikibot()
    repo = repo or pywikibot.Site("wikidata", "wikidata", user=BOT_USERNAME)
    links = item.raw_data.get("_linkit", {})
    creator_audit = _verified_creators(item)
    if creator_audit["matched"]:
        verified_creators = creator_audit["creators"]
    else:
        # Other municipalities do not yet have a local creator audit. Keep the
        # conservative Wikipedia-sitelink resolver as their fallback.
        verified_creators = [
            {
                "qid": qid,
                "name": _entity_label(repo, qid),
                "listed_name": item.artist,
                "temporal_status": "",
                "temporal_explanation": "",
                "sources": approved_sources["tekijä"],
            }
            for qid in _linked_qids(repo, list(links.get("Tekijä", [])))
        ]
    administrative_area_qid, administrative_area_labels = _administrative_area_from_item(
        item, repo
    )
    if _comparable_url(item.wiki_list.source_url) == _comparable_url(DEFAULT_URL):
        location_qid, location_labels = _location_from_item(item, repo)
    else:
        location_qid, location_labels = "", {}
    administrative_area_name = administrative_area_labels.get("fi", "")
    location_sources = approved_sources["sijainti"]
    year_sources = approved_sources["luonti_tai_paljastusvuosi"]
    creator_sources = approved_sources["tekijä"]
    general_sources = approved_sources["all"]
    import_urls = approved_sources["import_urls"]

    def reference_urls(
        reliable_sources: list[str], *, include_import_url: bool = False
    ) -> list[str]:
        if not include_references:
            return []

        def is_wikimedia_url(url: str) -> bool:
            hostname = (urlparse(url).hostname or "").casefold()
            return hostname in {"wikipedia.org", "wikimedia.org"} or hostname.endswith(
                (".wikipedia.org", ".wikimedia.org")
            )

        external_urls = [
            url for url in reliable_sources if not is_wikimedia_url(url)
        ]
        urls = (import_urls[:1] if include_import_url else []) + external_urls
        return list(dict.fromkeys(urls))

    display_area_labels = administrative_area_labels if location_sources else {}
    local_art_type = _art_type(item)
    mapped_art_type = ART_TYPE_ITEMS.get(local_art_type.get("value", ""))
    description_art_type = local_art_type.get("value", "") if mapped_art_type else ""

    label = item.name.strip()
    labels = {"fi": {"language": "fi", "value": label}}
    description_values = _description_values(
        description_art_type, display_area_labels
    )
    descriptions = {
        language: {"language": language, "value": value}
        for language, value in description_values.items()
    }

    claims: dict[str, list[dict[str, Any]]] = {}
    display = []
    warnings = []
    if mapped_art_type:
        type_qid, type_label = mapped_art_type
        _add_entity_claim(
            claims,
            "P31",
            type_qid,
            reference_urls(general_sources),
        )
        display.append(_display_claim("P31", f"{type_label} ({type_qid})"))
    else:
        _add_entity_claim(
            claims, "P31", WORK_OF_ART_QID, reference_urls(general_sources)
        )
        display.append(_display_claim("P31", "taideteos (Q838948)"))
        if local_art_type:
            warnings.append(
                f"Paikallista teostyyppiä {local_art_type['value']!r} ei tunneta; P31-arvoksi lisätään yleinen taideteos."
            )
        else:
            warnings.append(
                "Teostyyppiä ei löytynyt paikallisesta JSON-tiedostosta; P31-arvoksi lisätään yleinen taideteos."
            )
    _add_entity_claim(
        claims, "P136", PUBLIC_ART_QID, reference_urls(general_sources)
    )
    display.append(_display_claim("P136", "julkinen taide (Q557141)"))
    for creator in verified_creators if creator_sources else []:
        _add_entity_claim(
            claims,
            "P170",
            creator["qid"],
            reference_urls(creator_sources),
        )
        display.append(
            _display_claim("P170", f"{creator['name']} ({creator['qid']})")
        )
    if verified_creators and not creator_sources:
        warnings.append(
            "Tekijää ei lisätty, koska yksikään hyväksytty lähde ei kata tekijätietoa."
        )
    elif creator_audit["matched"] and creator_audit["unresolved"]:
        warnings.append(
            "Seuraavia tekijöitä ei lisätty, koska tekijäauditissa ei ole "
            f"varmennettua Q-tunnusta: {', '.join(creator_audit['unresolved'])}."
        )
    elif item.artist and not verified_creators:
        warnings.append(
            "Tekijää ei lisätty, koska varmennettua Q-tunnusta ei löytynyt."
        )

    year_match = re.fullmatch(r"\s*(\d{4})\s*", item.year)
    if year_match and year_sources:
        year = int(year_match.group(1))
        time_value = {
            "time": f"+{year:04d}-00-00T00:00:00Z",
            "timezone": 0,
            "before": 0,
            "after": 0,
            "precision": 9,
            "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
        }
        claims["P571"] = [
            _statement(
                "P571", "time", time_value, "time", reference_urls(year_sources)
            )
        ]
        display.append(_display_claim("P571", str(year)))
    elif year_match:
        warnings.append(
            "Vuotta ei lisätty, koska yksikään hyväksytty lähde ei kata vuosilukua."
        )
    elif item.year:
        warnings.append(f"Vuotta {item.year!r} ei lisätty, koska arvo ei ole yksi yksiselitteinen vuosiluku.")

    if item.latitude is not None and item.longitude is not None and location_sources:
        coordinate = {
            "latitude": item.latitude,
            "longitude": item.longitude,
            "altitude": None,
            "precision": 0.0001,
            "globe": "http://www.wikidata.org/entity/Q2",
        }
        claims["P625"] = [
            _statement(
                "P625",
                "globe-coordinate",
                coordinate,
                "globecoordinate",
                reference_urls(location_sources),
            )
        ]
        display.append(_display_claim("P625", f"{item.latitude}, {item.longitude}"))
    elif item.latitude is not None and item.longitude is not None:
        warnings.append(
            "Koordinaatteja ei lisätty, koska yksikään hyväksytty lähde ei kata sijaintia."
        )
    else:
        warnings.append("Koordinaatteja ei lisätty, koska niitä ei ole lähdetaulukossa.")

    if administrative_area_qid and location_sources:
        _add_entity_claim(
            claims,
            "P131",
            administrative_area_qid,
            reference_urls(location_sources, include_import_url=True),
        )
        display.append(
            _display_claim(
                "P131",
                f"{administrative_area_name} ({administrative_area_qid})",
            )
        )
    elif not administrative_area_qid:
        warnings.append("Hallinnollista aluetta ei lisätty, koska kunnan Q-tunnusta ei voitu ratkaista linkeistä.")
    else:
        warnings.append(
            "Hallinnollista aluetta ei lisätty, koska yksikään hyväksytty lähde ei kata sijaintia."
        )
    if location_qid and location_sources:
        location_name = location_labels.get("fi", "") or location_qid
        _add_entity_claim(
            claims,
            "P276",
            location_qid,
            reference_urls(location_sources),
        )
        display.append(_display_claim("P276", f"{location_name} ({location_qid})"))
    elif item.area and location_sources and (
        _comparable_url(item.wiki_list.source_url) == _comparable_url(DEFAULT_URL)
    ):
        warnings.append(
            f"Sijaintia {item.area!r} ei lisätty P276-arvoksi, koska alueelle "
            "ei voitu ratkaista Wikidata-kohdetta."
        )
    if location_sources:
        _add_entity_claim(
            claims, "P17", FINLAND_QID, reference_urls(location_sources)
        )
        display.append(_display_claim("P17", "Suomi (Q33)"))

    payload = {"labels": labels, "descriptions": descriptions, "claims": claims}
    return {
        "payload": payload,
        "payload_json": json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        "label": label,
        "descriptions": {key: value["value"] for key, value in descriptions.items()},
        "statements": display,
        "warnings": warnings,
        "art_type": local_art_type,
        "verified_creators": verified_creators,
        "creator_audit": creator_audit,
        "approved_sources": approved_sources,
        "summary": EDIT_SUMMARY,
    }


def _fingerprint(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_draft(item: WikiItem, draft: dict[str, Any]) -> str:
    return signing.dumps(
        {"item": str(item.local_identifier), "fingerprint": _fingerprint(draft["payload"])},
        salt=SIGNING_SALT,
        compress=True,
    )


def verify_draft_signature(item: WikiItem, draft: dict[str, Any], token: str) -> None:
    try:
        signed = signing.loads(token, salt=SIGNING_SALT, max_age=1800)
    except signing.BadSignature as error:
        raise WikidataCreationError("Esikatselun vahvistus on virheellinen tai vanhentunut.") from error
    if signed != {"item": str(item.local_identifier), "fingerprint": _fingerprint(draft["payload"])}:
        raise WikidataCreationError("Lähdetiedot muuttuivat esikatselun jälkeen. Tee uusi esikatselu.")


def validate_and_simulate(draft: dict[str, Any], repo: Any) -> dict[str, Any]:
    """Validate payload structure/server targets and perform Pywikibot's no-write simulation."""
    import pywikibot

    # Round-trip every statement through Pywikibot's parser. This catches an
    # invalid Wikibase JSON structure before any write is attempted.
    for statements in draft["payload"]["claims"].values():
        for statement in statements:
            pywikibot.Claim.fromJSON(repo, statement)

    entity_qids = set()
    for statements in draft["payload"]["claims"].values():
        for statement in statements:
            value = statement["mainsnak"]["datavalue"]["value"]
            if isinstance(value, dict) and value.get("id"):
                entity_qids.add(value["id"])
    entities = repo.simple_request(
        action="wbgetentities", ids="|".join(sorted(entity_qids)), props="info"
    ).submit().get("entities", {})
    missing = sorted(qid for qid in entity_qids if entities.get(qid, {}).get("missing") is not None)
    if missing:
        raise WikidataCreationError(f"Wikidatasta puuttuvat viitatut kohteet: {', '.join(missing)}")

    login = wikidata_login_status()
    if not login["ok"]:
        raise WikidataCreationError(
            "Wikidatan Pywikibot-kirjautuminen ei ole voimassa; dry-runia tai tallennusta ei voi tehdä."
        )
    old_simulate = pywikibot.config.simulate
    try:
        pywikibot.config.simulate = True
        pywikibot.ItemPage(repo, "-1").editEntity(draft["payload"], summary=draft["summary"])
    finally:
        pywikibot.config.simulate = old_simulate
    return {
        "ok": True,
        "local": "Wikibase-JSON jäsentyi Pywikibotilla.",
        "server": "Kaikki väitteissä käytetyt Q-tunnukset löytyvät Wikidatasta.",
        "simulation": "Pywikibotin simulate-tila esti wbeditentity-kirjoituspyynnön.",
        "limitation": "Simulaatio ei lähetä wbeditentity-pyyntöä palvelimelle, joten lopullinen palvelinvalidointi tapahtuu vasta vahvistetussa tallennuksessa.",
    }


def find_duplicate_candidates(repo: Any, labels: list[str]) -> list[dict[str, str]]:
    candidates = []
    seen = set()
    for label in dict.fromkeys(value for value in labels if value):
        for result in repo.search_entities(label, language="fi", total=10):
            qid = result.get("id", "")
            if not qid or qid in seen:
                continue
            seen.add(qid)
            candidates.append(
                {
                    "id": qid,
                    "label": result.get("label", qid),
                    "description": result.get("description", ""),
                    "url": f"https://www.wikidata.org/wiki/{qid}",
                }
            )
    return candidates


def create_wikidata_item(item: WikiItem, draft: dict[str, Any], repo: Any) -> str:
    """Create one item with exactly one wbeditentity call through Pywikibot."""
    if item_existing_qid(item):
        raise WikidataCreationError("Kohteella on jo Q-tunnus; tallennus ohitettiin.")
    login = wikidata_login_status()
    wikidata_logger.debug(
        "Wikidata-kirjautumistila tarkistettu: ok=%s",
        bool(login.get("ok")),
    )
    if not login["ok"]:
        raise WikidataCreationError("Wikidatan Pywikibot-kirjautuminen ei ole voimassa.")
    wikidata_logger.info(
        "Lähetetään wbeditentity-pyyntö: local_identifier=%s name=%r summary=%r bot=True",
        item.local_identifier,
        item.name,
        draft["summary"],
    )
    wikidata_logger.debug(
        "wbeditentity-payload=%s",
        json.dumps(draft["payload"], ensure_ascii=False, indent=2, sort_keys=True),
    )
    response = repo.editEntity({}, draft["payload"], summary=draft["summary"], bot=True)
    wikidata_logger.debug(
        "wbeditentity-vastaus=%s",
        json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True, default=str),
    )
    qid = response.get("entity", {}).get("id", "")
    if not re.fullmatch(r"Q\d+", qid):
        raise WikidataCreationError("Wikidata ei palauttanut luodulle kohteelle Q-tunnusta.")
    item.wikidata_url = f"https://www.wikidata.org/wiki/{qid}"
    # Persist the returned QID before the optional display-data refresh. Once
    # wbeditentity has succeeded, a later read failure must not make the UI
    # offer a second creation path and risk a duplicate item.
    item.wikidata_data = {"id": qid, "url": item.wikidata_url}
    item.wikidata_created_locally = True
    item.wikidata_creation_failure_count = 0
    item.save(
        update_fields=[
            "wikidata_url",
            "wikidata_data",
            "wikidata_created_locally",
            "wikidata_creation_failure_count",
        ]
    )
    try:
        wikidata_data = fetch_wikidata_data([qid]).get(qid)
    except Exception as error:  # The write already succeeded; enrichment is non-critical.
        wikidata_logger.exception(
            "Luodun Wikidata-kohteen näyttötietojen haku epäonnistui: qid=%s error=%s",
            qid,
            error,
        )
    else:
        if wikidata_data:
            item.wikidata_data = wikidata_data
            item.save(update_fields=["wikidata_data"])
    wikidata_logger.debug(
        "Paikallinen tietokanta päivitetty: local_identifier=%s qid=%s",
        item.local_identifier,
        qid,
    )
    return qid


def build_simple_wikidata_draft(item: WikiItem, repo: Any | None = None) -> dict[str, Any]:
    """Build a separate list-based draft with no Wikidata references."""
    fields = ("sijainti", "luonti_tai_paljastusvuosi", "tekijä", "all", "import_urls")
    imported_fields = {field: [item.wiki_list.source_url] for field in fields}
    draft = build_wikidata_draft(item, repo, imported_fields, include_references=False)
    # Defense in depth: the submitted entity must contain no reference blocks.
    for statements in draft["payload"]["claims"].values():
        for statement in statements:
            statement.pop("references", None)
    draft["payload_json"] = json.dumps(draft["payload"], ensure_ascii=False, indent=2, sort_keys=True)
    draft["without_references"] = True
    return draft
