from datetime import date, datetime, timezone as datetime_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from .models import WikiItem
from .artwork_images import (
    ArtworkImageError,
    download_original_artwork_image,
    original_wikimedia_image_url,
)
from .artwork_text_exports import (
    dry_run_text,
    photo_credit_from_html,
    photo_credit_from_wikipedia,
    photo_details_from_metadata,
    save_dry_run_text,
)
from .quickstatements import (
    build_quickstatements_commands,
    entity_matches_payload,
    find_recent_quickstatements_item,
    quickstatements_prefill_url,
)
from .services import _simplify_entity, import_wikilist
from .source_review import (
    SourceReviewError,
    approved_sources_by_field,
    save_source_review,
    source_review_state,
)
from .wikidata_creation import (
    WikidataCreationError,
    _local_art_type,
    _name_based_art_type,
    _description_values,
    _administrative_area_from_item,
    _location_from_item,
    _reference,
    _wikidata_utc_date,
    _verified_creators,
    build_wikidata_draft,
    create_wikidata_item,
    item_existing_qid,
    sign_draft,
    verify_draft_signature,
)
from .wikipedia_wikidata_updates import (
    WikipediaUpdateError,
    add_qids_to_wikitext,
    excluded_wikipedia_items,
    pending_wikipedia_items,
    synchronize_wikipedia_qids,
)


SAMPLE = {
    "lähde": "https://fi.wikipedia.org/wiki/Testiluettelo",
    "osio": "Kohteet",
    "taulukoita": 1,
    "kohteet": [
        {
            "Julkinen teos": "Aino",
            "Paikka": "Kartanon piha",
            "Alue": "Kartano",
            "Tekijä": "Emil Wikström",
            "Paljastusvuosi": "1949",
            "Kartalla": "60.9854°N, 25.6516°E",
            "_taulukko": 1,
            "_linkit": {
                "Julkinen teos": ["https://fi.wikipedia.org/wiki/Aino"],
                "WD": ["https://www.wikidata.org/wiki/Q1"],
            },
            "_kuvat": {"Kuva": ["https://upload.wikimedia.org/aino.jpg"]},
            "_lähteet": [
                {
                    "teksti": "Museovirasto: Teostiedot.",
                    "wikipedia_url": "https://fi.wikipedia.org/wiki/Testiluettelo#cite_note-1",
                    "linkit": ["https://example.test/lahde"],
                }
            ],
            "_wikidata": {
                "id": "Q1",
                "label": "Aino",
                "description": "Emil Wikströmin veistos",
                "url": "https://www.wikidata.org/wiki/Q1",
                "properties": [
                    {"id": "P170", "label": "tekijä", "values": ["Emil Wikström"]}
                ],
            },
        },
        {"Julkinen teos": "Toinen", "Alue": "Keskusta", "Tekijä": "Muu"},
    ],
}


class ImportTests(TestCase):
    def test_import_maps_fields_and_replaces_snapshot(self):
        wiki_list = import_wikilist(SAMPLE)
        self.assertEqual(wiki_list.items.count(), 2)
        item = wiki_list.items.get(source_index=1)
        self.assertEqual(item.name, "Aino")
        self.assertAlmostEqual(item.latitude, 60.9854)
        self.assertEqual(item.wikidata_url, "https://www.wikidata.org/wiki/Q1")
        self.assertEqual(item.references[0]["teksti"], "Museovirasto: Teostiedot.")
        self.assertEqual(item.wikidata_data["description"], "Emil Wikströmin veistos")

        changed = {**SAMPLE, "kohteet": [SAMPLE["kohteet"][1]]}
        import_wikilist(changed)
        self.assertEqual(WikiItem.objects.count(), 1)

    def test_identifier_survives_small_change_without_wikidata_or_article_link(self):
        wiki_list = import_wikilist(SAMPLE)
        original = wiki_list.items.get(name="Toinen")

        changed_records = [dict(SAMPLE["kohteet"][1], **{"Julkinen teos": "Toinen teos"})]
        import_wikilist({**SAMPLE, "kohteet": changed_records})

        changed = WikiItem.objects.get(name="Toinen teos")
        self.assertEqual(changed.local_identifier, original.local_identifier)

    def test_identifier_survives_changed_text_when_coordinates_match(self):
        without_external_ids = dict(SAMPLE["kohteet"][0])
        without_external_ids.pop("_linkit")
        wiki_list = import_wikilist({**SAMPLE, "kohteet": [without_external_ids]})
        original = wiki_list.items.get()

        changed = dict(without_external_ids, **{"Julkinen teos": "Aino-suihkukaivo"})
        import_wikilist({**SAMPLE, "kohteet": [changed]})
        self.assertEqual(WikiItem.objects.get().local_identifier, original.local_identifier)

    def test_existing_wikidata_is_preserved_when_old_json_has_none(self):
        wiki_list = import_wikilist(SAMPLE)
        record = dict(SAMPLE["kohteet"][0])
        record.pop("_wikidata")
        import_wikilist({**SAMPLE, "kohteet": [record]})
        self.assertEqual(wiki_list.items.get().wikidata_data["id"], "Q1")

    def test_locally_created_qid_survives_refresh_before_wikipedia_gets_the_link(self):
        wiki_list = import_wikilist(SAMPLE)
        record = dict(SAMPLE["kohteet"][0])
        record["_linkit"] = {
            key: value for key, value in record["_linkit"].items() if key != "WD"
        }
        record.pop("_wikidata")
        import_wikilist({**SAMPLE, "kohteet": [record]})
        self.assertEqual(wiki_list.items.get().wikidata_url, "https://www.wikidata.org/wiki/Q1")

    def test_wikidata_failure_count_survives_refresh(self):
        wiki_list = import_wikilist(SAMPLE)
        item = wiki_list.items.get(name="Toinen")
        item.wikidata_creation_failure_count = 2
        item.save(update_fields=["wikidata_creation_failure_count"])

        import_wikilist(SAMPLE)

        self.assertEqual(
            wiki_list.items.get(name="Toinen").wikidata_creation_failure_count,
            2,
        )

    def test_wikidata_entity_is_simplified_to_local_display_data(self):
        entity = {
            "id": "Q1",
            "labels": {"fi": {"value": "Aino"}},
            "descriptions": {"fi": {"value": "veistos"}},
            "claims": {
                "P170": [
                    {
                        "rank": "normal",
                        "mainsnak": {
                            "snaktype": "value",
                            "datavalue": {"type": "wikibase-entityid", "value": {"id": "Q2"}},
                        },
                    }
                ],
                "P571": [
                    {
                        "rank": "normal",
                        "mainsnak": {
                            "snaktype": "value",
                            "datavalue": {"type": "time", "value": {"time": "+1949-00-00T00:00:00Z", "precision": 9}},
                        },
                    }
                ],
            },
        }
        data = _simplify_entity(entity, {"P170": "tekijä", "P571": "valmistumisajankohta", "Q2": "Emil Wikström"})
        self.assertEqual(data["label"], "Aino")
        self.assertEqual(data["properties"][0]["values"], ["Emil Wikström"])
        self.assertEqual(data["properties"][1]["values"], ["1949"])

    def test_unwanted_wikidata_identifiers_are_omitted(self):
        entity = {
            "id": "Q1",
            "claims": {
                "P2671": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"type": "string", "value": "/g/test"}}}],
                "P3711": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"type": "string", "value": "fi001"}}}],
                "P217": [{"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"type": "string", "value": "123"}}}],
            },
        }
        data = _simplify_entity(entity, {"P2671": "Google Knowledge Graph -tunniste", "P3711": "Vanderkrogt.net Statues ID", "P217": "inventaarionumero"})
        self.assertEqual([prop["id"] for prop in data["properties"]], ["P217"])


class ViewTests(TestCase):
    def setUp(self):
        self.wiki_list = import_wikilist(SAMPLE)

    def test_list_can_search_and_filter(self):
        response = self.client.get(reverse("item-list"), {"q": "Wikström", "alue": "Kartano"})
        self.assertContains(response, "Aino")
        self.assertContains(response, "Q1")
        self.assertNotContains(response, "Toinen")

    def test_list_omits_wikidata_field_when_item_has_no_qid(self):
        response = self.client.get(reverse("item-list"), {"q": "Toinen"})
        self.assertContains(response, "Toinen")
        self.assertNotContains(response, "<dt>Wikidata</dt>", html=True)

    def test_detail_shows_raw_fields(self):
        item = self.wiki_list.items.get(source_index=1)
        response = self.client.get(reverse("item-detail", args=[item.local_identifier]))
        self.assertContains(response, "Emil Wikström")
        self.assertContains(response, "Avaa Wikipediassa")
        self.assertContains(response, str(item.local_identifier))
        self.assertContains(response, "WIKIPEDIAN LÄHTEET")
        self.assertContains(response, "Museovirasto: Teostiedot.")
        self.assertNotContains(response, "Näytä viite Wikipediassa")
        self.assertContains(response, "WIKIDATAN TIEDOT")
        self.assertContains(response, "Emil Wikströmin veistos")

    @patch("catalog.views.source_review_state", return_value={"complete": True})
    def test_detail_places_source_review_button_in_top_actions(self, review_state):
        item = self.wiki_list.items.get(source_index=2)
        item.latitude = 62.24
        item.longitude = 25.74
        item.save(update_fields=["latitude", "longitude"])

        response = self.client.get(
            reverse("item-detail", args=[item.local_identifier])
        )
        content = response.content.decode()
        actions_start = content.index('<div class="actions">')
        actions_end = content.index("</div>", actions_start)
        top_actions = content[actions_start:actions_end]

        self.assertIn("Kartta ↗", top_actions)
        self.assertIn("Tarkista lähdevalinnat ja jatka →", top_actions)
        self.assertEqual(content.count("Tarkista lähdevalinnat ja jatka →"), 1)
        self.assertContains(response, "Lähteet on tarkistettu.")
        review_state.assert_called_once_with(item)

    def test_legacy_detail_url_uses_source_row_number(self):
        response = self.client.get(reverse("item-detail-legacy", args=[1]))
        self.assertContains(response, "Aino")

    def test_detail_back_link_remembers_list_page_and_filters(self):
        self.client.get("/?q=Toinen&alue=Keskusta&sivu=5")
        item = self.wiki_list.items.get(source_index=2)

        response = self.client.get(
            reverse("item-detail", args=[item.local_identifier])
        )

        self.assertContains(
            response,
            'href="/?q=Toinen&amp;alue=Keskusta&amp;sivu=5"',
        )

    @patch("catalog.views.source_review_state")
    def test_source_review_page_shows_approve_and_reject_controls(self, review_state):
        item = self.wiki_list.items.get(source_index=2)
        review_state.return_value = {
            "work": {
                "sijainti": {"arvo": {"paikka": "Puisto", "alue": "Keskusta"}, "varmennus": "vahvistettu"},
                "luonti_tai_paljastusvuosi": {"arvo": "2020", "varmennus": "vahvistettu"},
                "tekijä": {"arvo": "Tekijä", "varmennus": "vahvistettu"},
            },
            "sources": [{
                "id": "source1",
                "url": "https://example.test/source",
                "is_import_url": False,
                "nimi": "Testilähde",
                "tyyppi": "museon teossivu",
                "kattaa": ["sijainti", "tekijä"],
                "luotettavuus": "korkea",
                "luotettavuuden_peruste": "museo",
                "decision": None,
            }],
            "complete": False,
            "approved": [],
            "reviewable_sources": [{}],
        }
        response = self.client.get(reverse("source-review", args=[item.local_identifier]))
        self.assertContains(response, "Testilähde")
        self.assertContains(response, "Hyväksy käyttöön")
        self.assertContains(response, "Hylkää")
        content = response.content.decode()
        source_values_position = content.index("Lähde-JSONissa tarkistetut tiedot")
        self.assertLess(content.index("Tallenna lähdevalinnat"), source_values_position)
        self.assertLess(
            content.index("Tallenna ja esikatsele Wikidata-luonti"),
            source_values_position,
        )

    @patch("catalog.views.pywikibot_login_status", return_value={"ok": False})
    @patch("catalog.views.fetch_and_import")
    def test_refresh_refuses_when_login_is_not_valid(self, fetch, status):
        response = self.client.post(reverse("refresh-list"), follow=True)
        self.assertContains(response, "kirjautuminen ei ole voimassa")
        fetch.assert_not_called()


class _Target:
    def __init__(self, qid):
        self.id = qid


class _Claim:
    def __init__(self, qid):
        self.qid = qid

    def getTarget(self):
        return _Target(self.qid)


class _Entity:
    def __init__(self, qid, label, parent_qid=""):
        self.id = qid
        self.labels = {"fi": label}
        self.claims = {"P131": [_Claim(parent_qid)]} if parent_qid else {}

    def get(self, **kwargs):
        return None


class SourceReviewTests(TestCase):
    def setUp(self):
        self.item = import_wikilist(SAMPLE).items.get(source_index=2)
        self.audit = {
            "created": "2026-08-12",
            "method": "testi",
            "work": {},
            "fingerprint": "fingerprint-1",
            "sources": [
                {
                    "id": "one",
                    "url": "https://example.test/one",
                    "is_import_url": False,
                    "kattaa": ["sijainti", "tekijä"],
                },
                {
                    "id": "two",
                    "url": "https://example.test/two",
                    "is_import_url": False,
                    "kattaa": ["luonti- tai paljastusvuosi"],
                },
            ],
        }

    @patch("catalog.source_review.source_record")
    def test_review_requires_a_decision_for_every_source(self, record):
        record.return_value = self.audit
        with self.assertRaisesRegex(SourceReviewError, "Jokainen lähde"):
            save_source_review(self.item, {"one": "approved"})

    @patch("catalog.source_review.source_record")
    def test_only_approved_sources_are_returned_for_covered_fields(self, record):
        record.return_value = self.audit
        save_source_review(self.item, {"one": "approved", "two": "rejected"})
        result = approved_sources_by_field(self.item)
        self.assertEqual(result["all"], ["https://example.test/one"])
        self.assertEqual(result["sijainti"], ["https://example.test/one"])
        self.assertEqual(result["tekijä"], ["https://example.test/one"])
        self.assertEqual(result["luonti_tai_paljastusvuosi"], [])

    @patch("catalog.source_review.source_record")
    def test_wikipedia_enables_imported_fields_but_is_never_an_approved_source(self, record):
        wikipedia_source = {
            "id": "wiki",
            "url": "https://fi.wikipedia.org/wiki/Testiteos",
            "is_import_url": True,
            "kattaa": ["sijainti", "tekijä"],
        }
        record.return_value = {
            **self.audit,
            "sources": [self.audit["sources"][0], wikipedia_source],
        }
        save_source_review(self.item, {"one": "approved", "wiki": "approved"})
        result = approved_sources_by_field(self.item)
        self.assertEqual(
            result["all"],
            ["https://example.test/one", wikipedia_source["url"]],
        )
        self.assertIn(wikipedia_source["url"], result["sijainti"])
        self.assertIn(wikipedia_source["url"], result["import_urls"])

    @patch("catalog.source_review.source_record")
    def test_wikipedia_only_review_can_be_explicitly_saved(self, record):
        wikipedia_source = {
            "id": "wiki",
            "url": "https://fi.wikipedia.org/wiki/Testiteos",
            "is_import_url": True,
            "kattaa": ["sijainti", "luonti- tai paljastusvuosi"],
        }
        record.return_value = {**self.audit, "sources": [wikipedia_source]}
        self.assertFalse(source_review_state(self.item)["complete"])
        state = save_source_review(self.item, {})
        self.assertTrue(state["complete"])
        result = approved_sources_by_field(self.item)
        self.assertEqual(result["sijainti"], [wikipedia_source["url"]])
        self.assertEqual(
            result["luonti_tai_paljastusvuosi"], [wikipedia_source["url"]]
        )

    @patch("catalog.source_review.source_record")
    def test_changed_source_json_invalidates_stored_review(self, record):
        record.return_value = self.audit
        save_source_review(self.item, {"one": "approved", "two": "rejected"})
        record.return_value = {**self.audit, "fingerprint": "fingerprint-2"}
        state = source_review_state(self.item)
        self.assertFalse(state["complete"])
        self.assertEqual(state["approved"], [])


class QuickStatementsTests(TestCase):
    PAYLOAD = {
        "labels": {"fi": {"language": "fi", "value": "Testiteos"}},
        "descriptions": {
            "fi": {"language": "fi", "value": "julkinen taideteos Oripäässä"}
        },
        "claims": {
            "P31": [
                {
                    "mainsnak": {
                        "snaktype": "value",
                        "property": "P31",
                        "datavalue": {
                            "type": "wikibase-entityid",
                            "value": {"id": "Q838948", "numeric-id": 838948},
                        },
                    },
                    "references": [
                        {
                            "snaks": {
                                "P854": [
                                    {
                                        "snaktype": "value",
                                        "datavalue": {
                                            "type": "string",
                                            "value": "https://example.test/source",
                                        },
                                    }
                                ]
                            },
                            "snaks-order": ["P854"],
                        }
                    ],
                }
            ],
            "P625": [
                {
                    "mainsnak": {
                        "snaktype": "value",
                        "property": "P625",
                        "datavalue": {
                            "type": "globecoordinate",
                            "value": {"latitude": 60.4, "longitude": 22.3},
                        },
                    }
                }
            ],
        },
    }

    def test_payload_is_converted_to_prefilled_create_commands(self):
        commands = build_quickstatements_commands(self.PAYLOAD)
        self.assertIn("CREATE", commands.splitlines()[0])
        self.assertIn('LAST\tLfi\t"Testiteos"', commands)
        self.assertIn("LAST\tP31\tQ838948\tS854", commands)
        self.assertIn("LAST\tP625\t@60.4/22.3", commands)
        url = quickstatements_prefill_url(commands)
        self.assertTrue(url.startswith("https://quickstatements.toolforge.org/#/v1="))
        self.assertIn("CREATE%7C%7CLAST%7CLfi", url)

    def test_entity_must_contain_labels_descriptions_and_all_claims(self):
        entity = {
            "labels": {"fi": {"value": "Testiteos"}},
            "descriptions": {"fi": {"value": "julkinen taideteos Oripäässä"}},
            "claims": {
                "P31": [self.PAYLOAD["claims"]["P31"][0]],
                "P625": [self.PAYLOAD["claims"]["P625"][0]],
            },
        }
        self.assertTrue(entity_matches_payload(entity, self.PAYLOAD))
        entity["claims"].pop("P625")
        self.assertFalse(entity_matches_payload(entity, self.PAYLOAD))

    def test_recent_new_matching_contribution_returns_qid(self):
        entity = {
            "labels": {"fi": {"value": "Testiteos"}},
            "descriptions": {"fi": {"value": "julkinen taideteos Oripäässä"}},
            "claims": {
                "P31": [self.PAYLOAD["claims"]["P31"][0]],
                "P625": [self.PAYLOAD["claims"]["P625"][0]],
            },
        }
        repo = MagicMock()
        repo.simple_request.side_effect = [
            MagicMock(
                submit=lambda: {
                    "query": {
                        "usercontribs": [
                            {"title": "Q12345", "timestamp": "2026-10-13T12:01:00Z"}
                        ]
                    }
                }
            ),
            MagicMock(submit=lambda: {"entities": {"Q12345": entity}}),
        ]

        qid, matched = find_recent_quickstatements_item(
            repo,
            "Aurorakiitäjä",
            "2026-10-13T12:00:00+00:00",
            self.PAYLOAD,
        )

        self.assertEqual(qid, "Q12345")
        self.assertIs(matched, entity)


class WikidataCreationTests(TestCase):
    APPROVED_SOURCES = {
        "all": ["https://example.test/reliable"],
        "sijainti": ["https://example.test/reliable"],
        "luonti_tai_paljastusvuosi": ["https://example.test/reliable"],
        "tekijä": ["https://example.test/reliable"],
        "import_urls": ["https://fi.wikipedia.org/wiki/Testiluettelo"],
    }

    def setUp(self):
        self.wiki_list = import_wikilist(SAMPLE)

    def test_existing_qid_is_detected_and_creation_is_refused(self):
        item = self.wiki_list.items.get(source_index=1)
        self.assertEqual(item_existing_qid(item), "Q1")
        with self.assertRaisesRegex(WikidataCreationError, "jo Wikidata-tunniste"):
            build_wikidata_draft(item, object())

    @patch("catalog.views.recent_created_entities")
    @patch("catalog.views.configure_pywikibot")
    @patch("pywikibot.Site")
    def test_manual_check_displays_qid_and_statements_button(
        self, site, configure, recent_entities
    ):
        item = self.wiki_list.items.get(source_index=2)
        path = reverse("wikidata-creation-path", args=[item.local_identifier])
        description = "julkinen taideteos Oripäässä"
        recent_entities.return_value = {"Q12345": {
            "labels": {"fi": {"value": item.name}},
            "descriptions": {"fi": {"value": description}},
        }}

        self.assertNotContains(self.client.get(path), "esitykset</button>")
        checked = self.client.get(path, {"tarkista": "1", "kuvaus": description})
        self.assertContains(checked, "Q12345")
        self.assertContains(checked, 'aria-expanded="false" aria-controls="statements">esitykset</button>')
        self.assertContains(checked, 'id="statements" hidden')
        self.assertContains(checked, 'Avaa sivuntekopolku uudelleen Wikidata-esikatselusta')
        self.assertNotContains(checked, 'method="post"')
        site.return_value.editEntity.assert_not_called()

    def test_name_based_art_types(self):
        self.assertEqual(
            _name_based_art_type("Presidentin rintakuva")["value"],
            "rintakuva",
        )
        self.assertEqual(
            _name_based_art_type("Vanha risti")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Vapaussodan muistoristi")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Oripään jääkärimuistomerkki")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Sankarimuistomerkki, Oripää")["value"],
            "sankarimuistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Vanha hautamuistoristi")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Vanha hautamuistomerkki")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Tuhatvuotinen kalmisto")["value"],
            "muinaisjäännös",
        )
        self.assertEqual(
            _name_based_art_type("Sankaripatsas")["value"],
            "veistos",
        )
        self.assertEqual(
            _name_based_art_type("Karjalaan jääneiden vainajien muistomerkki")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Kotirintamanaisten ja lottien muistokivi")["value"],
            "muistokivi",
        )
        self.assertEqual(
            _name_based_art_type("Veteraanikivi")["value"],
            "muistokivi",
        )
        self.assertEqual(
            _name_based_art_type("Isac Nordlundin muistotaulu")["value"],
            "muistolaatta",
        )
        self.assertEqual(
            _name_based_art_type("Vanha muistolaatta")["value"],
            "muistolaatta",
        )
        self.assertEqual(
            _name_based_art_type("Muualle haudattujen muistolle")["value"],
            "muistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Pronssinen veistos")["value"],
            "veistos",
        )
        self.assertEqual(
            _name_based_art_type("Valon ja veden tilateos")["value"],
            "ympäristötaideteos",
        )
        self.assertEqual(
            _name_based_art_type("Vanhan sijaintipaikan laatta")["value"],
            "muistolaatta",
        )
        self.assertEqual(
            _name_based_art_type("Kirjailijan patsas")["value"],
            "veistos",
        )
        self.assertEqual(
            _name_based_art_type("Kylpyaiheinen reliefi")["value"],
            "reliefi",
        )
        self.assertEqual(
            _name_based_art_type("Koulun ulkoseinämaalaus")["value"],
            "muraali",
        )
        self.assertEqual(
            _name_based_art_type("Nimetön muraali")["value"],
            "muraali",
        )
        self.assertEqual(
            _name_based_art_type("Vaajakoski-monumentti")["value"],
            "monumentti",
        )
        self.assertEqual(
            _name_based_art_type("Kuusi puuveistosta")["value"],
            "veistos",
        )
        self.assertEqual(
            _name_based_art_type("Kirkon lasimaalaus")["value"],
            "lasimaalaus",
        )
        self.assertEqual(
            _name_based_art_type("Puiston ympäristötaideteos")["value"],
            "ympäristötaideteos",
        )
        self.assertEqual(
            _name_based_art_type("Vanha luonnonmuistomerkki")["value"],
            "luonnonmuistomerkki",
        )
        self.assertEqual(
            _name_based_art_type("Kivikautinen muinaisjäännös")["value"],
            "muinaisjäännös",
        )
        self.assertEqual(
            _name_based_art_type("Aseman taidekäytävä")["value"],
            "taidekäytävä",
        )
        self.assertEqual(
            _name_based_art_type("Puiston valoinstallaatio")["value"],
            "valoinstallaatio",
        )
        self.assertEqual(
            _name_based_art_type("Kivikautinen kalliopiirros")["value"],
            "kalliopiirros",
        )
        self.assertEqual(
            _name_based_art_type("Metsän taruolento")["value"],
            "taruolento",
        )
        self.assertEqual(
            _name_based_art_type("Värikäs mosaiikkilintu")["value"],
            "mosaiikki",
        )
        self.assertEqual(
            _name_based_art_type("Seinän mosaiikki")["value"],
            "mosaiikki",
        )
        self.assertEqual(
            _name_based_art_type("Julkisivun graafinen betoni")["value"],
            "graafinen betoni",
        )
        self.assertEqual(
            _name_based_art_type("Näyttävä Car Art")["value"],
            "car art",
        )
        self.assertEqual(
            _name_based_art_type("Alikulkutunnelin graffiti")["value"],
            "graffiti",
        )
        self.assertEqual(
            _name_based_art_type("Värikäs pop-taide")["value"],
            "pop-taide",
        )
        self.assertEqual(
            _name_based_art_type("Ajankohtainen poliittinen taide")["value"],
            "poliittinen taide",
        )
        self.assertEqual(
            _name_based_art_type("Liikkuva Art Car")["value"],
            "car art",
        )
        self.assertEqual(_name_based_art_type("Kivinen muistopaikka"), {})
        for name in ["minnesplakettarkiv", "minnesmärken", "muistotekstinen", "minnesstenar", "obeliskiarkisto"]:
            with self.subTest(name=name):
                self.assertEqual(_name_based_art_type(name), {})

    @patch(
        "catalog.wikidata_creation._local_art_type",
        return_value={"value": "veistos"},
    )
    @patch(
        "catalog.wikidata_creation._administrative_area_from_item",
        return_value=("", {}),
    )
    @patch("catalog.wikidata_creation._linked_qids", return_value=[])
    def test_name_based_art_type_overrides_local_type(
        self, linked, municipality, local_type
    ):
        item = self.wiki_list.items.get(source_index=2)
        expected = {
            "Presidentin rintakuva": "Q241045",
            "Vanha risti": "Q5003624",
            "Vapaussodan muistoristi": "Q5003624",
            "Oripään jääkärimuistomerkki": "Q5003624",
            "Sankarimuistomerkki, Oripää": "Q575759",
            "Vanha hautamuistoristi": "Q5003624",
            "Vanha hautamuistomerkki": "Q5003624",
            "Tuhatvuotinen kalmisto": "Q839954",
            "Sankaripatsas": "Q860861",
            "Sankarihautojen muistomerkki": "Q5003624",
            "Kotirintamanaisten ja lottien muistokivi": "Q11734477",
            "Veteraanikivi": "Q11734477",
            "Isac Nordlundin muistotaulu": "Q721747",
            "Vanha muistolaatta": "Q721747",
            "Muualle haudattujen muistolle": "Q5003624",
            "Pronssinen veistos": "Q860861",
            "Valon ja veden tilateos": "Q21042249",
            "Vanhan sijaintipaikan laatta": "Q721747",
            "Kirjailijan patsas": "Q860861",
            "Kylpyaiheinen reliefi": "Q245117",
            "Koulun ulkoseinämaalaus": "Q219423",
            "Nimetön muraali": "Q219423",
            "Vaajakoski-monumentti": "Q4989906",
            "Kuusi puuveistosta": "Q860861",
            "Kirkon lasimaalaus": "Q1473346",
            "Puiston ympäristötaideteos": "Q21042249",
            "Vanha luonnonmuistomerkki": "Q23790",
            "Kivikautinen muinaisjäännös": "Q839954",
            "Aseman taidekäytävä": "Q2740415",
            "Puiston valoinstallaatio": "Q1823448",
            "Kivikautinen kalliopiirros": "Q214334",
            "Metsän taruolento": "Q2239243",
            "Värikäs mosaiikkilintu": "Q133067",
            "Seinän mosaiikki": "Q133067",
            "Julkisivun graafinen betoni": "Q11860606",
            "Näyttävä Car Art": "Q662712",
            "Alikulkutunnelin graffiti": "Q17516",
            "Värikäs pop-taide": "Q134147",
            "Ajankohtainen poliittinen taide": "Q7251595",
            "Liikkuva Art Car": "Q662712",
            "Minnesplakett över sjöslaget": "Q721747",
            "Vanha MINNESPLAKETT, Oripää": "Q721747",
            "Minnesmärke över sjömän": "Q5003624",
            "Kirkon muistoteksti": "Q5003624",
            "Minnessten vid stranden": "Q11734477",
            "Puiston obeliski": "Q170980",
            "Muistomerkki, OBELISKI": "Q170980",
        }
        for name, qid in expected.items():
            with self.subTest(name=name):
                item.name = name
                draft = build_wikidata_draft(item, object(), self.APPROVED_SOURCES)
                value = draft["payload"]["claims"]["P31"][0]["mainsnak"][
                    "datavalue"
                ]["value"]
                self.assertEqual(value["id"], qid)

    @patch(
        "catalog.wikidata_creation._local_art_type",
        return_value={"value": "veistos", "detail": "abstrakti veistos", "basis": "Malva", "confidence": "korkea"},
    )
    @patch(
        "catalog.wikidata_creation._administrative_area_from_item",
        return_value=("Q28911", {"fi": "Lahti", "sv": "Lahtis", "en": "Lahti"}),
    )
    @patch("catalog.wikidata_creation._linked_qids", return_value=["Q11885916"])
    @patch("catalog.wikidata_creation._entity_label", return_value="Osmo Valtonen")
    def test_draft_contains_one_entity_payload_and_sources(self, label, linked, municipality, art_type):
        item = self.wiki_list.items.get(source_index=2)
        item.name = "Avaruusseikkailu"
        item.artist = "Osmo Valtonen"
        item.year = "1976"
        item.latitude = 60.9797
        item.longitude = 25.6476
        item.raw_data = {"_linkit": {"Tekijä": ["https://fi.wikipedia.org/wiki/Osmo_Valtonen"]}}

        draft = build_wikidata_draft(item, object(), self.APPROVED_SOURCES)

        self.assertEqual(draft["label"], "Avaruusseikkailu")
        self.assertEqual(draft["descriptions"]["fi"], "julkinen veistos Lahdessa")
        self.assertEqual(
            draft["descriptions"]["sv"], "skulptur i offentlig miljö i Lahtis, Finland"
        )
        self.assertEqual(draft["descriptions"]["en"], "public sculpture in Lahti, Finland")
        self.assertEqual(set(draft["payload"]["claims"]), {"P31", "P136", "P170", "P571", "P625", "P131", "P17"})
        type_value = draft["payload"]["claims"]["P31"][0]["mainsnak"]["datavalue"]["value"]
        self.assertEqual(type_value["id"], "Q860861")
        p4656_properties = []
        for property_id, statements in draft["payload"]["claims"].items():
            for statement in statements:
                reference = statement["references"][0]
                if "P4656" in reference["snaks"]:
                    p4656_properties.append(property_id)
                self.assertNotIn(
                    "https://fi.wikipedia.org/wiki/Testiluettelo",
                    [snak["datavalue"]["value"] for snak in reference["snaks"].get("P854", [])],
                )
        self.assertEqual(p4656_properties, ["P131"])
        self.assertEqual(
            len(
                draft["payload"]["claims"]["P131"][0]["references"][0][
                    "snaks"
                ]["P4656"]
            ),
            1,
        )

    def test_reference_uses_p4656_for_wikipedia_and_p854_for_external_url(self):
        reference = _reference(
            [
                "https://fi.wikipedia.org/wiki/Testiluettelo",
                "https://www.malvamuseo.fi/teos/",
            ],
            date(2026, 8, 12),
        )
        self.assertEqual(reference["snaks-order"], ["P4656", "P854", "P813"])
        self.assertNotIn("P143", reference["snaks"])
        self.assertEqual(
            reference["snaks"]["P4656"][0]["datavalue"]["value"],
            "https://fi.wikipedia.org/wiki/Testiluettelo",
        )
        self.assertEqual(
            reference["snaks"]["P854"][0]["datavalue"]["value"],
            "https://www.malvamuseo.fi/teos/",
        )

    @patch("catalog.wikidata_creation.datetime")
    def test_reference_date_uses_wikidata_utc_day(self, mocked_datetime):
        mocked_datetime.now.return_value = datetime(
            2026, 10, 17, 21, 42, tzinfo=datetime_timezone.utc
        )

        self.assertEqual(_wikidata_utc_date(), date(2026, 10, 17))
        mocked_datetime.now.assert_called_once_with(datetime_timezone.utc)

    @patch("catalog.wikidata_creation._administrative_area_from_item", return_value=("", {}))
    @patch("catalog.wikidata_creation._linked_qids", return_value=[])
    def test_signed_preview_rejects_changed_payload(self, linked, municipality):
        item = self.wiki_list.items.get(source_index=2)
        first = build_wikidata_draft(item, object(), self.APPROVED_SOURCES)
        token = sign_draft(item, first)
        verify_draft_signature(item, first, token)
        first["payload"]["labels"]["fi"]["value"] = "Muuttunut"
        with self.assertRaisesRegex(WikidataCreationError, "muuttuivat"):
            verify_draft_signature(item, first, token)

    def test_descriptions_fall_back_to_finland_in_all_three_languages(self):
        self.assertEqual(
            _description_values("muistolaatta", {}),
            {
                "fi": "julkinen muistolaatta Suomessa",
                "sv": "minnestavla i offentlig miljö i Finland",
                "en": "public commemorative plaque in Finland",
            },
        )

    def test_oripaa_description_uses_finnish_local_case(self):
        self.assertEqual(
            _description_values(
                "muistomerkki",
                {"fi": "Oripää", "sv": "Oripää", "en": "Oripää"},
            )["fi"],
            "julkinen muistomerkki Oripäässä",
        )

    @patch(
        "catalog.wikidata_creation._entity_labels",
        return_value={"fi": "Nastola", "sv": "Nastola", "en": "Nastola"},
    )
    @patch("catalog.wikidata_creation._linked_qids", return_value=["Q369576"])
    def test_direct_area_link_resolves_specific_location(self, linked, labels):
        item = self.wiki_list.items.get(source_index=2)
        item.raw_data = {
            "_linkit": {"Alue": ["https://fi.wikipedia.org/wiki/Nastola"]}
        }
        qid, area_labels = _location_from_item(item, object())
        self.assertEqual(qid, "Q369576")
        self.assertEqual(area_labels["fi"], "Nastola")

    @patch(
        "catalog.wikidata_creation._entity_labels",
        return_value={"fi": "Testipaikka", "sv": "Testplats", "en": "Test place"},
    )
    @patch(
        "catalog.wikidata_creation._linked_qids",
        side_effect=[[], ["Q123456"]],
    )
    def test_unresolved_oripaa_area_falls_back_to_linked_landmark(self, linked, labels):
        item = self.wiki_list.items.get(source_index=2)
        item.wiki_list.source_url = (
            "https://fi.wikipedia.org/wiki/"
            "Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4"
        )
        item.area = "Tuntematon alue"
        item.raw_data = {
            "_linkit": {
                "Alue": ["https://fi.wikipedia.org/w/index.php?title=Tuntematon_alue&redlink=1"],
                "Paikka": ["https://fi.wikipedia.org/wiki/Testipaikka"],
            }
        }

        qid, location_labels = _location_from_item(item, object())

        self.assertEqual(qid, "Q123456")
        self.assertEqual(location_labels["fi"], "Testipaikka")

    @patch(
        "catalog.wikidata_creation._entity_labels",
        return_value={"fi": "Oripää", "sv": "Oripää", "en": "Oripää"},
    )
    def test_oripaa_is_always_the_administrative_area(self, labels):
        item = self.wiki_list.items.get(source_index=2)
        item.wiki_list.source_url = (
            "https://fi.wikipedia.org/wiki/"
            "Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4"
        )
        qid, area_labels = _administrative_area_from_item(item, object())
        self.assertEqual(qid, "Q582140")
        self.assertEqual(area_labels["fi"], "Oripää")

    @patch(
        "catalog.wikidata_creation._location_from_item",
        return_value=("Q123456", {"fi": "Keskusta", "sv": "Centrum", "en": "Centre"}),
    )
    @patch(
        "catalog.wikidata_creation._administrative_area_from_item",
        return_value=("Q582140", {"fi": "Oripää", "sv": "Oripää", "en": "Oripää"}),
    )
    @patch("catalog.wikidata_creation._linked_qids", return_value=[])
    def test_oripaa_draft_uses_p131_for_municipality_and_p276_for_location(
        self, linked, administrative_area, location
    ):
        item = self.wiki_list.items.get(source_index=2)
        item.wiki_list.source_url = (
            "https://fi.wikipedia.org/wiki/"
            "Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4"
        )
        draft = build_wikidata_draft(item, object(), self.APPROVED_SOURCES)

        p131 = draft["payload"]["claims"]["P131"][0]["mainsnak"]["datavalue"]["value"]
        p276 = draft["payload"]["claims"]["P276"][0]["mainsnak"]["datavalue"]["value"]
        self.assertEqual(p131["id"], "Q582140")
        self.assertEqual(p276["id"], "Q123456")
        self.assertEqual(draft["label"], item.name)
        self.assertEqual(draft["payload"]["labels"]["fi"]["value"], item.name)
        self.assertEqual(draft["descriptions"]["fi"], "julkinen taideteos Oripäässä")

    @patch("catalog.wikidata_creation._location_from_item", return_value=("", {}))
    @patch(
        "catalog.wikidata_creation._administrative_area_from_item",
        return_value=("Q582140", {"fi": "Oripää", "sv": "Oripää", "en": "Oripää"}),
    )
    @patch("catalog.wikidata_creation._linked_qids", return_value=[])
    def test_unresolved_oripaa_location_is_reported_without_wrong_p276(
        self, linked, administrative_area, location
    ):
        item = self.wiki_list.items.get(source_index=2)
        item.wiki_list.source_url = (
            "https://fi.wikipedia.org/wiki/"
            "Luettelo_Orip%C3%A4%C3%A4n_julkisista_taideteoksista_ja_muistomerkeist%C3%A4"
        )
        item.area = "Tuntematon alue"
        draft = build_wikidata_draft(item, object(), self.APPROVED_SOURCES)

        self.assertNotIn("P276", draft["payload"]["claims"])
        self.assertTrue(any("Tuntematon alue" in warning for warning in draft["warnings"]))

    @patch("catalog.wikidata_creation.fetch_wikidata_data", return_value={})
    @patch("catalog.wikidata_creation.wikidata_login_status", return_value={"ok": True})
    def test_save_uses_exactly_one_edit_and_stores_returned_qid(self, login, fetch):
        item = self.wiki_list.items.get(source_index=2)
        repo = type(
            "Repo",
            (),
            {"editEntity": lambda self, entity, payload, **kwargs: {"entity": {"id": "Q12345"}}},
        )()
        with self.assertLogs("catalog.wikidata", level="DEBUG") as captured:
            with patch.object(repo, "editEntity", wraps=repo.editEntity) as edit:
                qid = create_wikidata_item(
                    item, {"payload": {"labels": {}}, "summary": "Test"}, repo
                )
        self.assertEqual(qid, "Q12345")
        edit.assert_called_once()
        log_output = "\n".join(captured.output)
        self.assertIn("Wikidata-kirjautumistila tarkistettu", log_output)
        self.assertIn("wbeditentity-payload", log_output)
        self.assertIn("Q12345", log_output)
        item.refresh_from_db()
        self.assertEqual(item.wikidata_url, "https://www.wikidata.org/wiki/Q12345")
        self.assertTrue(item.wikidata_created_locally)

    @patch("catalog.views.build_wikidata_draft", return_value={"payload": {}})
    @patch(
        "catalog.views.approved_sources_by_field",
        return_value=APPROVED_SOURCES,
    )
    @patch("catalog.views.create_wikidata_item")
    @patch("pywikibot.Site", return_value=object())
    def test_create_endpoint_requires_valid_preview_token(self, site, create, sources, build):
        item = self.wiki_list.items.get(source_index=2)
        response = self.client.post(
            reverse("wikidata-create", args=[item.local_identifier]),
            {"confirmation_token": "virheellinen"},
            follow=True,
        )
        self.assertContains(response, "vahvistus on virheellinen")
        create.assert_not_called()

    @patch("catalog.views.create_wikidata_item", side_effect=WikidataCreationError("API-virhe"))
    @patch("catalog.views.verify_draft_signature")
    @patch("catalog.views.build_wikidata_draft")
    @patch("catalog.views.approved_sources_by_field", return_value=APPROVED_SOURCES)
    @patch("pywikibot.Site", return_value=object())
    def test_first_write_failure_offers_quickstatements(
        self, site, sources, build, verify, create
    ):
        item = self.wiki_list.items.get(source_index=2)
        build.return_value = {
            "payload": QuickStatementsTests.PAYLOAD,
            "payload_json": "{}",
            "summary": "Test",
        }

        response = self.client.post(
            reverse("wikidata-create", args=[item.local_identifier]),
            {"confirmation_token": "test"},
        )

        self.assertRedirects(
            response,
            reverse("wikidata-quickstatements", args=[item.local_identifier]),
            fetch_redirect_response=False,
        )
        item.refresh_from_db()
        self.assertEqual(item.wikidata_creation_failure_count, 1)
        fallback = self.client.session["catalog_quickstatements_fallbacks"][
            str(item.local_identifier)
        ]
        self.assertIn("CREATE", fallback["commands"])
        self.assertIn("quickstatements.toolforge.org", fallback["url"])

    @patch("catalog.views.fetch_wikidata_data", return_value={})
    @patch("catalog.views.find_recent_quickstatements_item")
    @patch("pywikibot.Site", return_value=object())
    def test_quickstatements_verification_stores_verified_qid(
        self, site, find_recent, fetch
    ):
        item = self.wiki_list.items.get(source_index=2)
        item.wikidata_creation_failure_count = 1
        item.save(update_fields=["wikidata_creation_failure_count"])
        session = self.client.session
        session["catalog_quickstatements_fallbacks"] = {
            str(item.local_identifier): {
                "commands": "CREATE",
                "url": "https://quickstatements.toolforge.org/#/v1=CREATE",
                "expected_payload": QuickStatementsTests.PAYLOAD,
                "started_at": "2026-10-13T12:00:00+00:00",
                "last_error": "API-virhe",
            }
        }
        session.save()
        entity = {
            "labels": {"fi": {"value": item.name}},
            "descriptions": {"fi": {"value": "julkinen taideteos Oripäässä"}},
        }
        find_recent.return_value = ("Q12345", entity)

        response = self.client.post(
            reverse("wikidata-quickstatements-verify", args=[item.local_identifier])
        )

        self.assertRedirects(
            response,
            reverse("item-detail", args=[item.local_identifier]),
            fetch_redirect_response=False,
        )
        item.refresh_from_db()
        self.assertEqual(item.wikidata_qid, "Q12345")
        self.assertTrue(item.wikidata_created_locally)
        self.assertEqual(item.wikidata_creation_failure_count, 0)
        self.assertNotIn(
            str(item.local_identifier),
            self.client.session.get("catalog_quickstatements_fallbacks", {}),
        )

    def test_failed_quickstatements_attempt_keeps_fallback_for_retry(self):
        item = self.wiki_list.items.get(source_index=2)
        item.wikidata_creation_failure_count = 1
        item.save(update_fields=["wikidata_creation_failure_count"])
        session = self.client.session
        session["catalog_quickstatements_fallbacks"] = {
            str(item.local_identifier): {
                "commands": "CREATE",
                "url": "https://quickstatements.toolforge.org/#/v1=CREATE",
                "expected_payload": QuickStatementsTests.PAYLOAD,
                "started_at": "2026-10-13T12:00:00+00:00",
                "last_error": "API-virhe",
            }
        }
        session.save()

        response = self.client.post(
            reverse("wikidata-quickstatements-not-done", args=[item.local_identifier])
        )

        self.assertRedirects(
            response,
            reverse("wikidata-quickstatements", args=[item.local_identifier]),
            fetch_redirect_response=False,
        )
        item.refresh_from_db()
        self.assertEqual(item.wikidata_creation_failure_count, 1)
        self.assertIn(
            str(item.local_identifier),
            self.client.session["catalog_quickstatements_fallbacks"],
        )

    def test_preview_places_confirmation_controls_immediately_after_dry_run(self):
        item = self.wiki_list.items.get(source_index=2)
        content = render_to_string(
            "catalog/wikidata_preview.html",
            {
                "item": item,
                "draft": {
                    "label": item.name,
                    "descriptions": {},
                    "warnings": [],
                    "art_type": {},
                    "verified_creators": [],
                    "statements": [],
                    "payload_json": "{}",
                },
                "validation": {
                    "local": "Paikallinen tarkistus onnistui.",
                    "server": "Palvelintarkistus onnistui.",
                    "simulation": "Simulointi onnistui.",
                    "limitation": "Mitään ei tallennettu.",
                },
                "duplicates": [],
                "confirmation_token": "test-token",
            },
        )
        dry_run_position = content.index("Dry-run onnistui")
        confirmation_position = content.index("Vahvista Wikidata-tallennus")
        save_position = content.index("Kyllä, tallenna Wikidataan")
        explanation_position = content.index("Vahvistus luo uuden Wikidata-kohteen")
        cancel_position = content.index("Älä tallenna")
        details_position = content.index("NIMET JA KUVAUKSET")

        self.assertLess(dry_run_position, confirmation_position)
        self.assertLess(confirmation_position, details_position)
        self.assertLess(confirmation_position, save_position)
        self.assertLess(save_position, explanation_position)
        self.assertLess(explanation_position, cancel_position)
        self.assertLess(cancel_position, details_position)


class WikipediaQidUpdateTests(TestCase):
    WIKITEXT = """== Muistomerkit ==
{| class="wikitable"
! Julkinen teos
! Tekijä
! WD
|-
| Testiteos<ref>Lähde</ref>
| Testitekijä
|
|}
"""

    def setUp(self):
        self.wiki_list = import_wikilist(
            {
                "lähde": "https://fi.wikipedia.org/wiki/Testiluettelo",
                "osio": "Muistomerkit",
                "taulukoita": 1,
                "kohteet": [{"Julkinen teos": "Testiteos", "Tekijä": "Testitekijä"}],
            }
        )
        self.item = self.wiki_list.items.get()
        self.item.wikidata_url = "https://www.wikidata.org/wiki/Q12345"
        self.item.wikidata_created_locally = True
        self.item.save(update_fields=["wikidata_url", "wikidata_created_locally"])

    def test_pending_requires_locally_created_qid_missing_from_raw_wikipedia(self):
        self.assertEqual(pending_wikipedia_items(self.wiki_list), [self.item])
        raw = self.item.raw_data
        raw["_linkit"] = {"WD": ["https://www.wikidata.org/wiki/Q12345"]}
        self.item.raw_data = raw
        self.item.save(update_fields=["raw_data"])
        self.assertEqual(pending_wikipedia_items(self.wiki_list), [])

    def test_excluded_item_is_removed_from_pending_but_remains_recoverable(self):
        self.item.wikipedia_update_excluded = True
        self.item.save(update_fields=["wikipedia_update_excluded"])

        self.assertEqual(pending_wikipedia_items(self.wiki_list), [])
        self.assertEqual(excluded_wikipedia_items(self.wiki_list), [self.item])

    def test_conflicting_snapshot_qid_stays_on_pending_list(self):
        raw = self.item.raw_data
        raw["_linkit"] = {"WD": ["https://www.wikidata.org/wiki/Q999"]}
        self.item.raw_data = raw
        self.item.save(update_fields=["raw_data"])

        self.assertEqual(self.item.wikipedia_wikidata_qid, "Q999")
        self.assertEqual(pending_wikipedia_items(self.wiki_list), [self.item])

    def test_qid_is_inserted_only_into_matching_empty_wd_cell(self):
        updated, changes = add_qids_to_wikitext(self.WIKITEXT, [self.item])
        self.assertEqual(len(changes), 1)
        self.assertIn("| [[Tiedosto:Wikidata-logo.svg|40px|link=:d:Q12345]]", updated)
        self.assertEqual(updated.replace(" [[Tiedosto:Wikidata-logo.svg|40px|link=:d:Q12345]]", ""), self.WIKITEXT)

    def test_manually_added_matching_qid_updates_local_pending_count(self):
        live_text = self.WIKITEXT.replace(
            "|\n|}",
            "| [[Tiedosto:Wikidata-logo.svg|40px|link=:d:Q12345]]\n|}",
        )
        updated = synchronize_wikipedia_qids(self.wiki_list, live_text)

        self.assertEqual(updated, 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.wikipedia_wikidata_qid, "Q12345")
        self.assertEqual(pending_wikipedia_items(self.wiki_list), [])

    def test_manually_added_conflicting_qid_is_not_accepted(self):
        live_text = self.WIKITEXT.replace(
            "|\n|}",
            "| [[Tiedosto:Wikidata-logo.svg|40px|link=:d:Q999]]\n|}",
        )
        updated = synchronize_wikipedia_qids(self.wiki_list, live_text)

        self.assertEqual(updated, 0)
        self.item.refresh_from_db()
        self.assertEqual(self.item.wikipedia_wikidata_qid, "")
        self.assertEqual(pending_wikipedia_items(self.wiki_list), [self.item])

    def test_conflicting_existing_qid_is_rejected(self):
        conflict = self.WIKITEXT.replace(
            "|\n|}", "| [[Tiedosto:Wikidata-logo.svg|40px|link=:d:Q999]]\n|}"
        )
        with self.assertRaisesRegex(WikipediaUpdateError, "eri tunniste Q999"):
            add_qids_to_wikitext(conflict, [self.item])

    def test_list_shows_diff_button_for_pending_qid(self):
        response = self.client.get(reverse("item-list"))
        self.assertContains(response, "Näytä Wikipedia-diffi")
        self.assertContains(response, "Päivitä tunnisteiden tilanne")

    @patch(
        "catalog.views.build_wikipedia_update_preview",
        return_value={
            "revision_id": 123,
            "changes": [{"qid": "Q12345", "name": "Testiteos"}],
            "summary": "Lisätään Wikidata-tunniste",
            "token": "test-token",
            "diff": "- vanha\n+ uusi",
        },
    )
    def test_preview_places_confirmation_controls_before_wikitext_diff(self, preview):
        response = self.client.get(
            reverse("wikipedia-qid-preview"),
            {"luettelo": self.wiki_list.pk},
        )
        content = response.content.decode()
        diff_position = content.index("WIKITEXT-DIFFI")

        self.assertLess(content.index("Vahvista Wikipedia-muokkaus"), diff_position)
        self.assertLess(
            content.index("Kyllä, lisää tunnisteet Wikipediaan"), diff_position
        )
        self.assertLess(content.index("Älä tallenna"), diff_position)
        preview.assert_called_once_with(self.wiki_list)

    @patch(
        "catalog.views.fetch_and_synchronize_wikipedia_qids",
        return_value=([], 1),
    )
    def test_refresh_endpoint_reports_fresh_pending_count(self, synchronize):
        response = self.client.post(
            reverse("wikipedia-qid-refresh"),
            {"luettelo": self.wiki_list.pk},
            follow=True,
        )
        self.assertContains(response, "1 käsin lisättyä tunnistetta löydettiin")
        self.assertContains(response, "0 puuttuu edelleen")
        synchronize.assert_called_once_with(self.wiki_list)

    def test_item_can_be_excluded_and_restored_through_ui(self):
        exclude_url = reverse(
            "wikipedia-qid-exclusion", args=[self.item.local_identifier]
        )
        response = self.client.post(exclude_url, {"mode": "exclude"}, follow=True)
        self.assertContains(response, "ohitetaan seuraavissa Wikipedia-diffeissä")
        self.assertContains(response, "Palauta tarkistukseen")
        self.item.refresh_from_db()
        self.assertTrue(self.item.wikipedia_update_excluded)

        response = self.client.post(exclude_url, {"mode": "include"}, follow=True)
        self.assertContains(response, "palautettiin Wikipedia-diffin tarkistuslistaan")
        self.item.refresh_from_db()
        self.assertFalse(self.item.wikipedia_update_excluded)


class ArtworkImageTests(TestCase):
    def setUp(self):
        self.wiki_list = import_wikilist(SAMPLE)
        self.item = self.wiki_list.items.get(source_index=1)

    def test_thumbnail_url_is_converted_to_original_wikimedia_file(self):
        thumbnail = (
            "https://thumb.wikimedia.org/wikipedia/fi/thumb/b/b5/"
            "Mauno_Koiviston_muistolaatta.jpg/120px-Mauno_Koiviston_muistolaatta.jpg?x=1"
        )
        self.assertEqual(
            original_wikimedia_image_url(thumbnail),
            "https://upload.wikimedia.org/wikipedia/fi/b/b5/"
            "Mauno_Koiviston_muistolaatta.jpg",
        )

    @patch("catalog.artwork_images.requests.get")
    def test_button_downloads_saves_and_serves_original_jpeg(self, get):
        original_url = "https://upload.wikimedia.org/aino.jpg"
        image = b"\xff\xd8\xff" + b"a" * 300_000
        response = MagicMock()
        response.url = original_url
        response.headers = {
            "Content-Type": "image/jpeg",
            "Content-Length": str(len(image)),
        }
        response.iter_content.return_value = [image]
        get.return_value = response

        with TemporaryDirectory() as directory, patch(
            "catalog.artwork_images.ARTWORK_IMAGE_DIR", Path(directory)
        ):
            page = self.client.post(
                reverse("item-original-image", args=[self.item.local_identifier]),
                follow=True,
            )
            saved = Path(directory) / "Aino" / "aino.jpg"
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.read_bytes(), image)
            self.assertContains(page, "Alkuperäinen teoskuva tallennettiin")
            image_url = reverse(
                "item-original-image-file", args=[self.item.local_identifier]
            )
            self.assertContains(page, f'src="{image_url}"')

            served = self.client.get(image_url)
            self.assertEqual(served.status_code, 200)
            self.assertEqual(served["Content-Type"], "image/jpeg")
            self.assertEqual(b"".join(served.streaming_content), image)

        self.assertEqual(get.call_args.args, (original_url,))
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 30))
        self.assertTrue(get.call_args.kwargs["stream"])

    @patch("catalog.artwork_images.requests.get")
    def test_too_small_image_shows_no_suitable_image_message(self, get):
        response = MagicMock()
        response.url = "https://upload.wikimedia.org/aino.jpg"
        response.headers = {"Content-Type": "image/jpeg", "Content-Length": "100"}
        get.return_value = response

        with TemporaryDirectory() as directory, patch(
            "catalog.artwork_images.ARTWORK_IMAGE_DIR", Path(directory)
        ):
            page = self.client.post(
                reverse("item-original-image", args=[self.item.local_identifier]),
                follow=True,
            )
            self.assertContains(page, "Ei sopivaa teoskuvaa.")
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_non_wikimedia_image_is_rejected_without_network_request(self):
        self.item.image_url = "https://example.test/image.jpg"
        with patch("catalog.artwork_images.requests.get") as get:
            with self.assertRaises(ArtworkImageError):
                download_original_artwork_image(self.item)
        get.assert_not_called()


class ArtworkTextExportTests(TestCase):
    DRAFT = {
        "payload": {
            "labels": {"fi": {"language": "fi", "value": "Sankarihautojen muistomerkki, Oripää"}}
        },
        "descriptions": {
            "fi": "julkinen muistomerkki Oripäässä",
            "sv": "minnesmärke i offentlig miljö i Oripää, Finland",
            "en": "public memorial in Oripää, Finland",
        },
        "statements": [
            {"property": "P31", "label": "esiintymä kohteesta", "value": "muistomerkki (Q5003624)"},
            {"property": "P131", "label": "sijaitsee hallinnollisessa alueyksikössä", "value": "Oripää (Q582140)"},
        ],
    }

    def test_text_contains_names_descriptions_and_statements(self):
        text = dry_run_text(
            self.DRAFT,
            datetime(2026, 10, 14, 18, 30, tzinfo=datetime_timezone.utc),
            "Htm - Itse otettu valokuva",
            "6. joulukuuta 2018",
            "CC BY-SA 4.0",
            (
                "Keskustan kiertoliittymä, Kurjenmäentien, Oripään kylätien "
                "ja Varsanojantien risteys"
            ),
            "samsung SM-J500FN",
        )
        self.assertIn("NIMET JA KUVAUKSET", text)
        self.assertIn("fi · nimi: Sankarihautojen muistomerkki, Oripää", text)
        self.assertIn("fi · kuvaus: julkinen muistomerkki Oripäässä", text)
        self.assertIn("VÄITTEET", text)
        self.assertIn("P31 · esiintymä kohteesta: muistomerkki (Q5003624)", text)
        self.assertIn("P131 · sijaitsee hallinnollisessa alueyksikössä: Oripää (Q582140)", text)
        self.assertIn("VALOKUVAN TIEDOT", text)
        self.assertIn("Valokuvaaja: Htm - Itse otettu valokuva\n", text)
        self.assertIn("Kamera: samsung SM-J500FN\n", text)
        self.assertIn("Ajankohta: 6. joulukuuta 2018\n", text)
        self.assertIn("Kuvan julkaisulupa: CC BY-SA 4.0\n", text)
        self.assertIn(
            "Kuvauspaikka: Keskustan kiertoliittymä, Kurjenmäentien, "
            "Oripään kylätien ja Varsanojantien risteys\n",
            text,
        )

    def test_photo_credit_is_extracted_after_photo_label(self):
        html = """
            <table class="file-information">
              <tr><th>Lähde</th><td>Itse otettu valokuva</td></tr>
              <tr><th>Tekijä(t)</th><td><ul>
                <li>Muistomerkki: Aarne Ehojoki, Kalervo Kallio</li>
                <li>Valokuva: <a>Htm</a></li>
              </ul></td></tr>
            </table>
        """
        self.assertEqual(
            photo_credit_from_html(html),
            "Htm - Itse otettu valokuva",
        )

    def test_photo_date_is_formatted_from_created_metadata(self):
        details = photo_details_from_metadata(
            {
                "Artist": {
                    "value": (
                        "<p>Muistomerkki: ei tiedossa, "
                        "valokuva: <a>Käyttäjä:Urjanhai</a></p>"
                    )
                },
                "Credit": {"value": "Itse otettu valokuva"},
                "DateTimeOriginal": {"value": "2018-12-06"},
                "LicenseShortName": {"value": "CC BY-SA 4.0"},
            }
        )
        self.assertEqual(details["created_at"], "6. joulukuuta 2018")
        self.assertEqual(details["license"], "CC BY-SA 4.0")

    def test_camera_make_and_model_are_combined_from_image_metadata(self):
        details = photo_details_from_metadata(
            {},
            [
                {"name": "Make", "value": "samsung"},
                {"name": "Model", "value": "SM-J500FN"},
            ],
        )
        self.assertEqual(details["camera"], "samsung SM-J500FN")

    def test_finnish_dotted_photo_date_is_formatted_from_created_metadata(self):
        details = photo_details_from_metadata(
            {"DateTimeOriginal": {"value": "30.7.2010"}}
        )
        self.assertEqual(details["created_at"], "30. heinäkuuta 2010")

    def test_photo_year_is_used_when_created_metadata_has_no_date(self):
        details = photo_details_from_metadata(
            {"DateTimeOriginal": {"value": "2006"}}
        )
        self.assertEqual(details["created_at"], "2006")

    def test_six_to_eight_digit_created_value_is_used_as_is(self):
        details = photo_details_from_metadata(
            {"DateTimeOriginal": {"value": "Luotu: 20171224"}}
        )
        self.assertEqual(details["created_at"], "20171224")

    def test_user_prefix_on_first_artist_line_identifies_photographer(self):
        details = photo_details_from_metadata(
            {
                "Artist": {
                    "value": '<a href="//commons.wikimedia.org/wiki/User:Hanna_V">User:Hanna V</a>'
                },
                "Credit": {"value": "<span>Itse kuvattu</span>"},
            }
        )
        self.assertEqual(details["credit"], "Hanna V - Itse kuvattu")

    def test_user_prefix_inside_first_artist_line_identifies_photographer(self):
        details = photo_details_from_metadata(
            {
                "Artist": {
                    "value": "valokuva/ photo: fi.User:Urjanhai- Itse kuvattu"
                },
                "Credit": {"value": "Itse kuvattu"},
            }
        )
        self.assertEqual(details["credit"], "Urjanhai- Itse kuvattu")

    def test_user_link_and_own_work_credit_identify_photographer(self):
        details = photo_details_from_metadata(
            {
                "Artist": {
                    "value": (
                        '<a href="//commons.wikimedia.org/wiki/User:Htm" '
                        'title="User:Htm">Htm</a>'
                    )
                },
                "Credit": {"value": "<span>Oma teos</span>"},
            }
        )
        self.assertEqual(details["credit"], "Htm - Oma teos")

    def test_first_artist_line_with_own_work_is_used_as_complete_credit(self):
        details = photo_details_from_metadata(
            {
                "Artist": {"value": "Htm - Oma teos"},
                "Credit": {"value": "Oma teos"},
            }
        )
        self.assertEqual(details["credit"], "Htm - Oma teos")

    @patch("catalog.artwork_text_exports.requests.get")
    def test_photo_credit_is_read_from_linked_finnish_wikipedia_file_page(self, get):
        response = MagicMock()
        response.json.return_value = {
            "query": {
                "pages": [
                    {
                        "imageinfo": [
                            {
                                "extmetadata": {
                                    "Artist": {
                                        "value": (
                                            "<p>Muistomerkki: Tekijä "
                                            "Valokuva: <a>Htm</a></p>"
                                        )
                                    },
                                    "Credit": {"value": "Itse otettu valokuva"},
                                    "DateTimeOriginal": {"value": "2016-08-28"},
                                    "LicenseShortName": {"value": "CC BY 4.0"},
                                }
                            }
                        ]
                    }
                ]
            }
        }
        get.return_value = response
        item = WikiItem(
            raw_data={
                "_linkit": {
                    "Kuva": [
                        "https://fi.wikipedia.org/wiki/"
                        "Tiedosto:Marsalkan_mm_Louhisaari.JPG"
                    ]
                }
            }
        )

        self.assertEqual(
            photo_credit_from_wikipedia(item),
            "Htm - Itse otettu valokuva",
        )
        get.assert_called_once()
        self.assertEqual(
            get.call_args.kwargs["params"]["titles"],
            "Tiedosto:Marsalkan mm Louhisaari.JPG",
        )

    def test_export_filename_contains_artwork_name_timestamp_and_txt_suffix(self):
        wiki_list = import_wikilist(SAMPLE)
        item = wiki_list.items.get(source_index=2)
        item.name = "Sankarihautojen muistomerkki, Oripää"
        item.place = "Keskustan kiertoliittymä"
        with TemporaryDirectory() as directory, patch(
            "catalog.artwork_text_exports.ARTWORK_EXPORT_DIR", Path(directory)
        ):
            path = save_dry_run_text(item, self.DRAFT)
            self.assertTrue(path.is_file())
            self.assertEqual(path.parent, Path(directory) / item.name)
            self.assertTrue(path.name.startswith("Sankarihautojen muistomerkki, Oripää_"))
            self.assertTrue(path.name.endswith(".txt"))
            text = path.read_text(encoding="utf-8")
            self.assertIn("NIMET JA KUVAUKSET", text)
            self.assertIn("Kuvauspaikka: Keskustan kiertoliittymä", text)


class ArtworkStorageTests(TestCase):
    def test_folder_name_cannot_escape_artwork_root(self):
        from .artwork_storage import artwork_directory
        root = Path("/tmp/artwork-test-root")
        for name in ["../teos", "a/b", "a\\b", "..", "", "Ä" * 200]:
            directory = artwork_directory(name, root)
            self.assertEqual(directory.parent, root)
            self.assertLessEqual(len(directory.name.encode("utf-8")), 180)

    @patch("catalog.artwork_images.requests.get")
    def test_existing_image_is_copied_to_its_artwork_folder_without_download(self, get):
        from .artwork_images import stored_artwork_image
        item = import_wikilist(SAMPLE).items.get(source_index=1)
        with TemporaryDirectory() as directory, patch(
            "catalog.artwork_images.ARTWORK_IMAGE_DIR", Path(directory)
        ):
            legacy = Path(directory) / "aino.jpg"
            legacy.write_bytes(b"existing photo")
            self.assertEqual(stored_artwork_image(item), legacy)
            target = download_original_artwork_image(item)
            self.assertEqual(target, Path(directory) / "Aino" / "aino.jpg")
            self.assertEqual(target.read_bytes(), legacy.read_bytes())
            self.assertEqual(stored_artwork_image(item), target)
        get.assert_not_called()
