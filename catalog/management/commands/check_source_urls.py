import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from django.core.management.base import BaseCommand, CommandError

from catalog.source_availability import check_source_url
from catalog.source_review import SOURCE_AUDIT_FILE


class Command(BaseCommand):
    help = "Tarkista Oripään lähdeauditoinnin ulkoisten lähdesivujen HTTP-tila"

    def add_arguments(self, parser):
        parser.add_argument("--audit-file", type=Path, default=SOURCE_AUDIT_FILE)
        parser.add_argument("--timeout", type=float, default=10)
        parser.add_argument("--only-uncertain", action="store_true", help="Tarkista vain aiemmin epävarmoiksi jääneet osoitteet")

    def handle(self, *args, **options):
        if options["timeout"] <= 0:
            raise CommandError("Aikakatkaisun on oltava positiivinen.")
        path = options["audit_file"]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CommandError(f"Lähdeauditointia ei voitu lukea: {error}") from error
        sources = [source for row in data["teokset"] for source in row["lähteet"]]
        selected = sources
        if options["only_uncertain"]:
            selected = [source for source in sources if source.get("saatavuus", {}).get("tila") in {"epävarma", "tarkistus_epäonnistui"}]
        urls = sorted({
            source["url"] for source in selected
            if urlparse(source["url"]).scheme in {"http", "https"}
            and not (urlparse(source["url"]).hostname or "").lower().endswith(".wikipedia.org")
            and (urlparse(source["url"]).hostname or "").lower() != "wikipedia.org"
        })
        results = {}
        # Each address is requested once, even when shared by several artworks.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for url, result in zip(urls, pool.map(
                lambda url: check_source_url(url, timeout=options["timeout"]), urls
            )):
                results[url] = result
                self.stdout.write(f"{result['http_koodi'] or '?'} {url}")
                self.stdout.flush()
        for source in sources:
            if source["url"] in results:
                source["saatavuus"] = results[source["url"]]
        # Replace only after all checks finish; preserve the original on interruption.
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
        missing = sum(result["http_koodi"] == 404 for result in results.values())
        uncertain = sum(result["tila"] in {"epävarma", "tarkistus_epäonnistui"} for result in results.values())
        self.stdout.write(self.style.SUCCESS(
            f"Tarkistettu {len(results)} osoitetta: {missing} puuttuu (404), {uncertain} epävarmaa. Päivitetty {path}"
        ))
