from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalog.models import WikiItem
from wikipedia_tables_to_json import DEFAULT_URL


DEFAULT_OUTPUT = Path("oripaa_taideteokset_sijainti_vuosi_tekija_lahteet.json")
FIELD_COVERAGE = {
    "sijainti": "sijainti",
    "vuosi": "luonti- tai paljastusvuosi",
    "tekijä": "tekijä",
}


def _verification(value) -> str:
    return (
        "vain_toissijainen_tai_epäsuora_lähde"
        if value
        else "tieto_puuttuu_luettelosta"
    )


def _source_type(url: str) -> str:
    hostname = (urlparse(url).hostname or "").casefold().removeprefix("www.")
    if hostname == "oripaa.fi":
        return "Oripään kunnan verkkosivu"
    if hostname == "web.archive.org":
        return "Internet Archive -arkistokopio"
    if hostname in {"yle.fi", "ts.fi", "iltalehti.fi"}:
        return "uutisartikkeli"
    if hostname == "kuvataiteilijamatrikkeli.fi":
        return "taiteilijamatrikkeli"
    if hostname == "sotasampo.fi":
        return "tietokanta"
    if urlparse(url).path.casefold().endswith(".pdf"):
        return "verkkojulkaisu"
    return "verkkosivu"


def _reliability(url: str) -> tuple[str, str]:
    hostname = (urlparse(url).hostname or "").casefold().removeprefix("www.")
    if hostname == "oripaa.fi":
        return (
            "Julkinen ensisijainen lähde",
            "Oripään kunnan julkaisema sivu; sisällön tuki merkityille tiedoille tarkistetaan käsin.",
        )
    if hostname in {"yle.fi", "ts.fi", "iltalehti.fi"}:
        return (
            "Journalistinen lähde",
            "Toimitettu uutislähde; sisällön tuki merkityille tiedoille tarkistetaan käsin.",
        )
    if hostname in {"kuvataiteilijamatrikkeli.fi", "sotasampo.fi"}:
        return (
            "Ammatillinen tietolähde",
            "Aihekohtainen matrikkeli tai tietokanta; sisällön tuki merkityille tiedoille tarkistetaan käsin.",
        )
    return (
        "Tarkistettava käsin",
        "Lähde on poimittu Wikipedia-luettelon viitteestä; luotettavuus ja tietojen tuki tarkistetaan käyttöliittymässä.",
    )


def _coverage(item: WikiItem) -> list[str]:
    covered = []
    if item.place or item.area:
        covered.append(FIELD_COVERAGE["sijainti"])
    if item.year:
        covered.append(FIELD_COVERAGE["vuosi"])
    if item.artist:
        covered.append(FIELD_COVERAGE["tekijä"])
    return covered


def _external_sources(item: WikiItem) -> list[dict]:
    sources = []
    seen = set()
    coverage = _coverage(item)
    for reference in item.references:
        name = str(reference.get("teksti", "")).strip()
        for url in reference.get("linkit", []):
            url = str(url).strip()
            hostname = (urlparse(url).hostname or "").casefold()
            if not url or hostname == "wikipedia.org" or hostname.endswith(".wikipedia.org"):
                continue
            if url in seen:
                continue
            seen.add(url)
            reliability, reason = _reliability(url)
            sources.append(
                {
                    "nimi": name or url,
                    "url": url,
                    "tyyppi": _source_type(url),
                    "kattaa": coverage,
                    "luotettavuus": reliability,
                    "luotettavuuden_peruste": reason,
                    "huomio": (
                        "Kattavuus on muodostettu luettelorivin tiedoista. "
                        "Hyväksy lähde vain, jos sivu todella vahvistaa kaikki merkityt tiedot."
                    ),
                }
            )
    return sources


def _wikipedia_import_source(item: WikiItem) -> dict:
    return {
        "nimi": "Luettelo Oripään julkisista taideteoksista ja muistomerkeistä",
        "url": DEFAULT_URL,
        "tyyppi": "Wikipedia-luettelo (Wikimedia-tuonti)",
        "kattaa": _coverage(item),
        "luotettavuus": "Ei ulkopuolinen lähde",
        "luotettavuuden_peruste": (
            "Sivua käytetään vain Wikimedia-tuonnin URLina (P4656), "
            "ei luotettavana ulkopuolisena lähteenä."
        ),
    }


def _audit_row(item: WikiItem) -> dict:
    sources = _external_sources(item)
    sources.append(_wikipedia_import_source(item))
    return {
        "numero": item.source_index,
        "teos": item.name,
        "sijainti": {
            "arvo": {"paikka": item.place, "alue": item.area},
            "varmennus": _verification(item.place or item.area),
        },
        "luonti_tai_paljastusvuosi": {
            "arvo": item.year,
            "varmennus": _verification(item.year),
        },
        "tekijä": {
            "arvo": item.artist,
            "varmennus": _verification(item.artist),
        },
        "lähteet": sources,
    }


class Command(BaseCommand):
    help = "Muodosta Oripään lähdeauditointitiedosto tuodun wikiluettelon viitteistä"

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)

    def handle(self, *args, **options):
        items = list(
            WikiItem.objects.filter(wiki_list__source_url=DEFAULT_URL).order_by("source_index")
        )
        if not items:
            raise CommandError(
                "Oripään luetteloa ei ole tietokannassa; suorita ensin import_wikilist --fetch."
            )
        output = options["output"]
        data = {
            "luotu": timezone.localdate().isoformat(),
            "menetelmä": (
                "Muodostettu paikalliseen tietokantaan tuodun Oripään Wikipedia-luettelon "
                "riveistä ja viitteistä. Ulkoisten lähteiden kattavuus on alustava ja "
                "tarkistetaan käsin sovelluksen lähteidentarkistusnäkymässä."
            ),
            "lähde": DEFAULT_URL,
            "teoksia": len(items),
            "teokset": [_audit_row(item) for item in items],
        }
        output.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        self.stdout.write(self.style.SUCCESS(f"Kirjoitettu {len(items)} teosta: {output}"))
