import unittest
from datetime import datetime
from unittest.mock import Mock, patch

import pywikibot

from wikipedia_tables_to_json import (
    BOT_USERNAME,
    PUBLIC_ART_USER_AGENT,
    WikimediaRateLimitError,
    compare_with_geojson,
    compare_with_statistics,
    configure_pywikibot,
    extract,
    extract_all_art_tables,
    extract_statistics_row,
    fetch_wikipedia_html,
    geojson_url_for_title,
    wikipedia_target,
    _add_defaults_without_read_maxlag,
    _json_loads_stopping_on_third_maxlag,
    _MaxlagRetry,
    _submit_with_maxlag_retries,
    _stop_on_http_rate_limit,
)


class ExtractTests(unittest.TestCase):
    def test_all_art_tables_accepts_header_aliases_and_ignores_other_tables(self):
        html = """
        <table class="wikitable"><tr><th>Mittari</th><th>Arvo</th></tr>
          <tr><td>Ei taidetta</td><td>1</td></tr></table>
        <table class="wikitable"><tr><th>Vuosi</th><th>Kohde</th><th>Kartalla</th></tr>
          <tr><td>2000</td><td>A</td><td>60 N, 25 E</td></tr></table>
        <table class="wikitable"><tr><th>Teos</th><th>Tekijä</th><th>Poistettu</th></tr>
          <tr><td>B</td><td>Tekijä</td><td>2001</td></tr></table>
        """
        result = extract_all_art_tables(html, "https://fi.wikipedia.org/wiki/Testi")
        self.assertEqual(result["taulukoita"], 2)
        self.assertEqual(result["rivejä"], 2)
        self.assertEqual(result["kohteet"][0]["Kohde"], "A")

    def test_empty_section_extracts_all_art_tables(self):
        html = """
        <table class="wikitable"><tr><th>Julkinen teos</th><th>Paikka</th></tr>
          <tr><td>Muistomerkki</td><td>Kirkonkylä</td></tr></table>
        """
        result = extract(html, "https://fi.wikipedia.org/wiki/Testi", "")
        self.assertEqual(result["osio"], "")
        self.assertEqual(result["rivejä"], 1)

    def test_geojson_url_double_encodes_unicode_title(self):
        url = geojson_url_for_title("Luettelo ääkkösistä")
        self.assertIn("page_title=Luettelo_%25C3%25A4%25C3%25A4kk%25C3%25B6sist%25C3%25A4", url)

    def test_wikipedia_target_decodes_language_and_title(self):
        code, title = wikipedia_target(
            "https://fi.wikipedia.org/wiki/Luettelo_muistomerkeist%C3%A4"
        )
        self.assertEqual(code, "fi")
        self.assertEqual(title, "Luettelo muistomerkeistä")

    @patch("wikipedia_tables_to_json.pywikibot.Page")
    @patch("wikipedia_tables_to_json.pywikibot.Site")
    def test_wikipedia_html_is_read_with_pywikibot(self, site_class, page_class):
        site = Mock()
        page = Mock()
        site_class.return_value = site
        page_class.return_value = page
        site.logged_in.return_value = True
        site.username.return_value = "Aurorakiitäjä"
        site.user.return_value = "Aurorakiitäjä"
        page.get_parsed_page.return_value = "<table></table>"

        result = fetch_wikipedia_html("https://fi.wikipedia.org/wiki/Testisivu")

        site_class.assert_called_once_with("fi", "wikipedia", user=BOT_USERNAME)
        site.login.assert_called_once_with(user=BOT_USERNAME)
        page_class.assert_called_once_with(site, "Testisivu")
        page.get_parsed_page.assert_called_once_with(force=True)
        self.assertEqual(result, "<table></table>")

    def test_pywikibot_has_public_art_user_agent(self):
        configure_pywikibot()
        self.assertEqual(pywikibot.config.user_agent_format, PUBLIC_ART_USER_AGENT)
        self.assertIn("aurorakiit%C3%A4j%C3%A4", PUBLIC_ART_USER_AGENT)

    def test_http_429_stops_immediately(self):
        response = Mock(status_code=429, headers={"retry-after": "30"})
        with self.assertRaisesRegex(WikimediaRateLimitError, "HTTP 429"):
            _stop_on_http_rate_limit(response)

    def test_api_rate_limit_stops_immediately(self):
        configure_pywikibot()
        request = Mock(action="parse")
        with self.assertRaisesRegex(WikimediaRateLimitError, "API-rate-limit"):
            pywikibot.data.api.Request._ratelimited(request)

    @patch("wikipedia_tables_to_json._ORIGINAL_REQUEST_JSON_LOADS")
    def test_api_maxlag_stops_on_third_response(self, original_json_loads):
        original_json_loads.return_value = {
            "error": {"code": "maxlag", "lag": 7.5, "info": "Waiting for replicas"}
        }
        request = Mock(spec=[])

        for delay in (2, 4):
            with self.assertRaises(_MaxlagRetry) as caught:
                _json_loads_stopping_on_third_maxlag(request, Mock())
            self.assertEqual(caught.exception.delay, delay)

        with self.assertRaisesRegex(
            WikimediaRateLimitError, "kolmas maxlag-vastaus.*Mitään ei tallennettu"
        ):
            _json_loads_stopping_on_third_maxlag(request, Mock())

        self.assertEqual(original_json_loads.call_count, 3)

    def _maxlag_request(self):
        # Exercise the real Pywikibot submit loop with a mocked HTTP transport.
        request = Mock(action="wbeditentity", throttle=False)
        request._simulate.return_value = None
        request._use_get.return_value = False
        request._http_param_string.return_value = "action=wbeditentity"
        request._get_request_params.return_value = (False, "https://example.test/", None, {})
        request._http_request.return_value = (Mock(), False)
        request._userinfo_query.return_value = False
        request._handle_warnings.return_value = False
        request._json_loads.side_effect = lambda response: _json_loads_stopping_on_third_maxlag(request, response)
        return request

    @patch("wikipedia_tables_to_json.time.sleep")
    @patch("wikipedia_tables_to_json.datetime")
    @patch("builtins.print")
    @patch("wikipedia_tables_to_json._ORIGINAL_REQUEST_JSON_LOADS")
    def test_maxlag_retries_wait_two_then_four_and_stop(self, loads, console, clock, sleep):
        loads.return_value = {"error": {"code": "maxlag", "lag": 12.45, "info": "Waiting"}}
        clock.now.return_value = datetime(2026, 11, 11, 14, 5, 30)
        request = self._maxlag_request()
        events = []
        request._http_request.side_effect = lambda *args: (events.append("request") or Mock(), False)
        sleep.side_effect = lambda delay: events.append(delay)
        with self.assertRaisesRegex(WikimediaRateLimitError, "kolmas maxlag-vastaus"):
            _submit_with_maxlag_retries(request)
        self.assertEqual(events, ["request", 2, "request", 4, "request"])
        self.assertEqual(console.call_args_list[0].args, ("hetkinen 2 sekuntia 14:05:30",))
        self.assertEqual(console.call_args_list[1].args, ("hetkinen 4 sekuntia 14:05:30",))
        self.assertEqual(console.call_count, 2)
        self.assertTrue(all(call.kwargs == {"flush": True} for call in console.call_args_list))
        request.site.throttle.lag.assert_not_called()

    @patch("wikipedia_tables_to_json.time.sleep")
    @patch("builtins.print")
    @patch("wikipedia_tables_to_json._ORIGINAL_REQUEST_JSON_LOADS")
    def test_maxlag_stops_retrying_as_soon_as_save_succeeds(self, loads, console, sleep):
        success = {"entity": {"id": "Q123"}}
        lag = {"error": {"code": "maxlag", "lag": 12.45}}
        for failures in (0, 1, 2):
            with self.subTest(failures=failures):
                loads.side_effect = [lag] * failures + [success]
                sleep.reset_mock()
                console.reset_mock()
                request = self._maxlag_request()
                self.assertEqual(_submit_with_maxlag_retries(request), success)
                self.assertEqual(request._http_request.call_count, failures + 1)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4][:failures])
                self.assertEqual(console.call_count, failures)
                request.site.throttle.lag.assert_not_called()

    @patch("wikipedia_tables_to_json.time.sleep")
    @patch("builtins.print")
    @patch("wikipedia_tables_to_json._ORIGINAL_REQUEST_SUBMIT")
    def test_other_errors_are_not_retried(self, submit, console, sleep):
        submit.side_effect = WikimediaRateLimitError("HTTP 429")
        with self.assertRaisesRegex(WikimediaRateLimitError, "HTTP 429"):
            _submit_with_maxlag_retries(Mock())
        submit.assert_called_once()
        sleep.assert_not_called()
        console.assert_not_called()

    def test_read_request_omits_maxlag(self):
        request = object.__new__(pywikibot.data.api.Request)
        request._params = {"action": ["wbsearchentities"]}
        request.mime = None
        request.action = "wbsearchentities"
        request.write = False

        with patch.object(pywikibot.config, "read_maxlag", 5):
            _add_defaults_without_read_maxlag(request)

        self.assertNotIn("maxlag", request._params)
        self.assertEqual(request._params["format"], ["json"])

    def test_write_request_keeps_maxlag(self):
        request = object.__new__(pywikibot.data.api.Request)
        request._params = {"action": ["wbeditentity"]}
        request.mime = None
        request.action = "wbeditentity"
        request.write = True

        with patch.object(pywikibot.config, "write_maxlag", 5):
            _add_defaults_without_read_maxlag(request)

        self.assertEqual(request._params["maxlag"], ["5"])

    def test_multiple_tables_column_order_and_spans(self):
        html = """
        <h2><span class="mw-headline">Muistomerkit, -laatat ja veistokset</span></h2>
        <table class="wikitable"><tr><th>Nimi</th><th>Vuosi</th></tr>
          <tr><td rowspan="2"><a href="/wiki/A">A</a></td><td>2000</td></tr>
          <tr><td>2001</td></tr></table>
        <table class="sortable wikitable"><tr><th>Vuosi</th><th>Nimi</th></tr>
          <tr><td>2002</td><td><img src="//example.test/b.jpg">B</td></tr></table>
        <h2>Seuraava osio</h2>
        <table class="wikitable"><tr><th>Nimi</th></tr><tr><td>Ei mukaan</td></tr></table>
        """
        result = extract(html, "https://fi.wikipedia.org/x", "Muistomerkit, -laatat ja veistokset")
        self.assertEqual(result["taulukoita"], 2)
        self.assertEqual(result["rivejä"], 3)
        self.assertEqual(result["kohteet"][1]["Nimi"], "A")
        self.assertEqual(result["kohteet"][2]["Nimi"], "B")
        self.assertEqual(result["kohteet"][2]["Vuosi"], "2002")
        self.assertEqual(result["kohteet"][0]["_linkit"]["Nimi"][0], "https://fi.wikipedia.org/wiki/A")
        self.assertEqual(result["kohteet"][2]["_kuvat"]["Nimi"][0], "https://example.test/b.jpg")

    def test_extract_attaches_citation_text_and_external_source_to_row(self):
        html = """
        <h2><span class="mw-headline">Muistomerkit, -laatat ja veistokset</span></h2>
        <table class="wikitable"><tr><th>Nimi</th></tr>
          <tr><td>Aino<sup><a href="#cite_note-museo-1">[1]</a></sup></td></tr>
        </table>
        <ol class="references"><li id="cite_note-museo-1">
          <span class="mw-cite-backlink">↑</span><span class="reference-text">
          Museovirasto: <a class="external" href="https://example.test/teos">Teostiedot</a>.
          </span></li></ol>
        """
        result = extract(html, "https://fi.wikipedia.org/wiki/Testi", "Muistomerkit, -laatat ja veistokset")
        source = result["kohteet"][0]["_lähteet"][0]
        self.assertIn("Museovirasto", source["teksti"])
        self.assertEqual(source["linkit"], ["https://example.test/teos"])
        self.assertTrue(source["wikipedia_url"].endswith("#cite_note-museo-1"))

    def test_geojson_comparison_accepts_toolforge_wrapper(self):
        table_data = {
            "kohteet": [
                {
                    "Julkinen teos": "Aino",
                    "Kartalla": "60.9854°N, 25.6516°E",
                    "_linkit": {
                        "Kartalla": [
                            "https://geohack.toolforge.org/geohack.php?language=fi&params="
                            "60.98537_N_25.65162_E_region:FI-16_type:landmark"
                        ]
                    },
                }
            ]
        }
        geojson = [
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [25.65162, 60.98537]},
                        "properties": {"name": "Aino", "popupContent": "ignored"},
                    }
                ],
            }
        ]
        report = compare_with_geojson(table_data, geojson)
        self.assertTrue(report["ok"])
        self.assertEqual(report["verrattuja"], 1)

    def test_geojson_comparison_normalizes_reference_and_html_display(self):
        table_data = {
            "kohteet": [
                {"Nimi": "Teräsmummot, Let's Dance Martha", "Kartalla": "60 N, 25 E"},
                {"Nimi": "Siiri Rantasen patsas", "Kartalla": "61 N, 26 E"},
                {"Nimi": "Sankarien aukion perinnepaalu", "Kartalla": "62 N, 27 E"},
            ]
        }
        geojson = {
            "type": "FeatureCollection",
            "features": [
                {"geometry": {"type": "Point", "coordinates": [25, 60]},
                 "properties": {"name": "Teräsmummot, Let&#039;s Dance Martha"}},
                {"geometry": {"type": "Point", "coordinates": [26, 61]},
                 "properties": {"name": "Siiri Rantasen patsas[b]"}},
                {"geometry": {"type": "Point", "coordinates": [27, 62]},
                 "properties": {"name": "Sankarien aukion perinnepaalutarvitaan parempi lähde"}},
            ],
        }
        self.assertTrue(compare_with_geojson(table_data, geojson)["ok"])

    def test_statistics_header_ignores_soft_hyphen(self):
        data = {"kohteet": [{"Paljastus\u00advuosi": "2000"}]}
        report = compare_with_statistics(data, {"Paljastusvuosi": 1}, adjust_section_scope=False)
        self.assertTrue(report["ok"])

    def test_geojson_name_normalizes_nested_entities_and_long_footnote(self):
        data = {"kohteet": [{"Nimi": "Miina & Enn", "Kartalla": "60 N, 25 E"}]}
        geojson = {
            "type": "FeatureCollection",
            "features": [{
                "geometry": {"type": "Point", "coordinates": [25, 60]},
                "properties": {"name": "Miina &amp;amp; Enn[aa]"},
            }],
        }
        self.assertTrue(compare_with_geojson(data, geojson)["ok"])

    def test_geojson_comparison_reports_all_difference_types(self):
        table_data = {
            "kohteet": [
                {"Nimi": "Siirtynyt", "Kartalla": "60.0 N, 25.0 E"},
                {"Nimi": "Puuttuva", "Kartalla": "61.0 N, 26.0 E"},
            ]
        }
        geojson = {
            "type": "FeatureCollection",
            "features": [
                {
                    "geometry": {"type": "Point", "coordinates": [25.1, 60.1]},
                    "properties": {"name": "Siirtynyt"},
                },
                {
                    "geometry": {"type": "Point", "coordinates": [27.0, 62.0]},
                    "properties": {"name": "Ylimääräinen"},
                },
            ],
        }
        report = compare_with_geojson(table_data, geojson)
        self.assertFalse(report["ok"])
        self.assertEqual(report["puuttuu_geojsonista"][0]["name"], "Puuttuva")
        self.assertEqual(report["ylimääräiset_geojsonissa"][0]["name"], "Ylimääräinen")
        self.assertEqual(report["koordinaattierot"][0]["name"], "Siirtynyt")

    def test_statistics_row_and_counts_allow_newer_larger_json(self):
        html = """
        <table class="wikitable"><tr><th>Tekijä</th><th>Sivu</th><th>Kartalla</th><th>Kuva</th><th>wikidata</th></tr>
          <tr><td>1</td><td><a href="/wiki/Testisivu">Testisivu</a></td><td>2</td><td>1</td><td>1</td></tr>
        </table>
        """
        stats = extract_statistics_row(html, "https://fi.wikipedia.org/wiki/Testisivu")
        self.assertEqual(stats, {"Tekijä": 1, "Kartalla": 2, "Kuva": 1, "wikidata": 1})
        data = {
            "kohteet": [
                {"Tekijä": "A", "Kartalla": "60 N, 25 E", "Kuva": "", "WD": "",
                 "_kuvat": {"Kuva": ["image.jpg"]}, "_linkit": {"WD": ["wd"]}},
                {"Tekijä": "B", "Kartalla": "61 N, 26 E", "Kuva": "", "WD": ""},
            ]
        }
        report = compare_with_statistics(data, stats)
        self.assertTrue(report["ok"])
        self.assertEqual(report["json_lukumäärät"]["Tekijä"], 2)

    def test_statistics_comparison_reports_decreased_count(self):
        data = {"kohteet": [{"Tekijä": "", "Kartalla": "60 N, 25 E"}]}
        report = compare_with_statistics(data, {"Tekijä": 1, "Kartalla": 1})
        self.assertFalse(report["ok"])
        self.assertEqual(report["erot"][0]["kenttä"], "Tekijä")

    def test_statistics_comparison_adjusts_for_rows_outside_selected_scope(self):
        data = {
            "kohteet": [
                {"Julkinen teos": "A", "Kartalla": "60 N, 25 E", "Tekijä": "Tekijä"},
                {"Julkinen teos": "B", "Kartalla": "61 N, 26 E", "Tekijä": ""},
            ]
        }
        stats = {"Julkinen teos": 5, "Kartalla": 2, "Tekijä": 4}
        report = compare_with_statistics(data, stats)
        self.assertTrue(report["ok"])
        self.assertEqual(report["tilaston_valitun_osion_ulkopuolisia_kohteita"], 3)
        self.assertEqual(report["rajaukseen_sovitetut_vähimmäismäärät"]["Tekijä"], 1)


if __name__ == "__main__":
    unittest.main()
