from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from catalog.services import fetch_and_import, import_json_file, pywikibot_login_status


class Command(BaseCommand):
    help = "Tuo wikiluettelo paikalliseen SQLite-tietokantaan"

    def add_arguments(self, parser):
        parser.add_argument("--json", type=Path, default=Path("oripaa_taideteokset.json"))
        parser.add_argument("--fetch", action="store_true", help="Hae tuore aineisto Wikipediasta")

    def handle(self, *args, **options):
        try:
            if options["fetch"]:
                status = pywikibot_login_status()
                if not status["ok"]:
                    raise CommandError("Pywikibot-kirjautuminen ei ole voimassa; suorita pywikibot-login")
                wiki_list = fetch_and_import()
            else:
                wiki_list = import_json_file(options["json"])
        except (OSError, ValueError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(self.style.SUCCESS(f"Tuotu {wiki_list.item_count} kohdetta: {wiki_list.title}"))
        if warning := getattr(wiki_list, "source_audit_warning", ""):
            self.stderr.write(self.style.WARNING(warning))
