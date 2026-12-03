import json
import socket
import ssl
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from catalog.source_availability import check_source_url


class SourceAvailabilityTests(SimpleTestCase):
    @patch("catalog.source_availability.urlopen")
    def test_unicode_path_is_encoded_without_double_encoding(self, open_url):
        response = open_url.return_value.__enter__.return_value
        response.status = 200
        response.geturl.return_value = "https://example.test/%C3%A4/%20"
        check_source_url("https://example.test/ä/%20")
        self.assertEqual(open_url.call_args.args[0].full_url, response.geturl.return_value)

    @patch("catalog.source_availability.urlopen")
    def test_success_records_final_redirect_url(self, open_url):
        response = open_url.return_value.__enter__.return_value
        response.status = 200
        response.geturl.return_value = "https://example.test/new"
        result = check_source_url("https://example.test/old")
        self.assertEqual(result["tila"], "saatavilla")
        self.assertEqual(result["lopullinen_url"], "https://example.test/new")
        self.assertEqual(open_url.call_args.args[0].get_method(), "GET")

    @patch("catalog.source_availability.urlopen")
    def test_only_404_is_missing(self, open_url):
        for code in (404, 403, 429, 500):
            with self.subTest(code=code):
                open_url.side_effect = HTTPError("https://example.test/", code, "error", {}, BytesIO())
                result = check_source_url("https://example.test/")
                self.assertEqual(result["http_koodi"], code)
                self.assertEqual(result["tila"], "puuttuu" if code == 404 else "epävarma")

    @patch("catalog.source_availability.urlopen")
    def test_blocking_reasons_do_not_infer_payment_from_forbidden(self, open_url):
        for code, reason in ((401, "kirjautuminen"), (402, "maksu_vaaditaan"),
                             (403, "pääsy_estetty"), (429, "pyyntörajoitus"), (503, "palvelinvirhe")):
            with self.subTest(code=code):
                open_url.side_effect = HTTPError("https://example.test/", code, "error", {}, BytesIO())
                result = check_source_url("https://example.test/")
                self.assertEqual(result["eston_syy"], reason)
                self.assertIn("Tarkistaminen estyi", result["huomio"])

    @patch("catalog.source_availability.urlopen")
    def test_connection_errors_have_readable_reasons(self, open_url):
        for error, reason in ((socket.gaierror(8, "DNS"), "nimipalveluvirhe"),
                              (ssl.SSLCertVerificationError("certificate"), "varmennevirhe"),
                              (TimeoutError("timeout"), "aikakatkaisu"),
                              (ConnectionRefusedError("refused"), "yhteys_torjuttu")):
            with self.subTest(reason=reason):
                open_url.side_effect = URLError(error)
                result = check_source_url("https://example.test/")
                self.assertEqual(result["eston_syy"], reason)
                self.assertIn(str(error), result["virhe"])

    @patch("catalog.source_availability.urlopen")
    def test_domain_sales_redirect_is_not_a_source_page(self, open_url):
        response = open_url.return_value.__enter__.return_value
        response.status = 200
        response.geturl.return_value = "https://sedo.com/search/details/?domain=example.test"
        result = check_source_url("https://example.test/")
        self.assertEqual(result["tila"], "epävarma")
        self.assertEqual(result["eston_syy"], "verkkotunnus_myynnissä")

    @patch("catalog.source_availability.urlopen")
    def test_network_failures_are_not_missing(self, open_url):
        for error in (URLError("DNS lookup failed"), TimeoutError("timed out")):
            with self.subTest(error=error):
                open_url.side_effect = error
                result = check_source_url("https://example.test/")
                self.assertIsNone(result["http_koodi"])
                self.assertEqual(result["tila"], "tarkistus_epäonnistui")

    @patch("catalog.management.commands.check_source_urls.check_source_url")
    def test_command_checks_shared_urls_once_and_preserves_source_data(self, check):
        check.return_value = {"http_koodi": 404, "tila": "puuttuu", "huomio": "HTTP 404"}
        source = {"url": "https://example.test/", "huomio": "Säilytettävä huomio"}
        wiki = {"url": "https://fi.wikipedia.org/wiki/Testi"}
        original = {"teokset": [{"lähteet": [source, wiki]}, {"lähteet": [source]}]}
        with TemporaryDirectory(dir=settings.BASE_DIR, prefix="oripaa_test_") as directory:
            path = Path(directory) / "oripaa_audit.json"
            path.write_text(json.dumps(original), encoding="utf-8")
            call_command("check_source_urls", audit_file=path, stdout=StringIO())
            result = json.loads(path.read_text(encoding="utf-8"))
        check.assert_called_once_with(source["url"], timeout=10)
        for row in result["teokset"]:
            self.assertEqual(row["lähteet"][0]["saatavuus"]["http_koodi"], 404)
            self.assertEqual(row["lähteet"][0]["huomio"], source["huomio"])
        self.assertEqual(result["teokset"][0]["lähteet"][1], wiki)

    @patch("catalog.management.commands.check_source_urls.check_source_url")
    def test_retry_preserves_previously_checked_sources(self, check):
        check.return_value = {"http_koodi": 403, "tila": "epävarma", "huomio": "Pääsy estetty"}
        known = {"url": "https://example.test/known", "saatavuus": {"tila": "puuttuu", "http_koodi": 404}}
        uncertain = {"url": "https://example.test/uncertain", "saatavuus": {"tila": "epävarma"}}
        with TemporaryDirectory(dir=settings.BASE_DIR, prefix="oripaa_test_") as directory:
            path = Path(directory) / "oripaa_audit.json"
            path.write_text(json.dumps({"teokset": [{"lähteet": [known, uncertain]}]}), encoding="utf-8")
            call_command("check_source_urls", audit_file=path, only_uncertain=True, stdout=StringIO())
            result = json.loads(path.read_text(encoding="utf-8"))
        check.assert_called_once_with(uncertain["url"], timeout=10)
        self.assertEqual(result["teokset"][0]["lähteet"][0], known)

    def test_missing_warning_is_after_source_details(self):
        item = {"local_identifier": "00000000-0000-0000-0000-000000000001", "name": "Testi"}
        source = {"nimi": "Lähde", "url": "https://example.test/", "huomio": "Alkuperäinen huomio",
                  "saatavuus": {"http_koodi": 404, "huomio": "Lähdesivua ei löytynyt (HTTP 404).",
                                "tarkistettu": "2026-11-08T10:00:00+00:00"}}
        html = render_to_string("catalog/source_review.html", {"item": item, "review": {"sources": [source]}})
        self.assertIn("<strong>Lähdesivua ei löytynyt (HTTP 404).</strong>", html)
        self.assertLess(html.index("Alkuperäinen huomio"), html.index("Lähdesivua ei löytynyt"))
