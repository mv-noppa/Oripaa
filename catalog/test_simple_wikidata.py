import copy
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, MagicMock
from urllib.parse import unquote, urlsplit

from django.test import TestCase
from django.urls import reverse

from .services import import_wikilist
from .tests import SAMPLE
from .wikidata_creation import build_simple_wikidata_draft, sign_draft


class SimpleWikidataTests(TestCase):
    def setUp(self):
        self.item = import_wikilist(SAMPLE).items.get(source_index=2)
        self.item.name = 'Helsinginrannan taistelun muistomerkki'
        self.item.year = '1955'
        self.item.save()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = self.stack.enter_context(TemporaryDirectory())
        self.stack.enter_context(patch('catalog.artwork_text_exports.ARTWORK_EXPORT_DIR', Path(self.directory)))
        self.stack.enter_context(patch('catalog.wikidata_creation.configure_pywikibot'))
        self.stack.enter_context(patch('catalog.wikidata_creation._administrative_area_from_item', return_value=('Q582140', {'fi': 'Oripää'})))
        self.stack.enter_context(patch('catalog.wikidata_creation._location_from_item', return_value=('', {})))
        self.stack.enter_context(patch('catalog.wikidata_creation._verified_creators', return_value={'matched': True, 'creators': [], 'unresolved': []}))
        self.draft = build_simple_wikidata_draft(self.item, MagicMock())
        self.review = self.stack.enter_context(patch('catalog.views.approved_sources_by_field'))
        self.builder = self.stack.enter_context(patch('catalog.views.build_simple_wikidata_draft', return_value=self.draft))
        self.stack.enter_context(patch('catalog.views.configure_pywikibot'))
        self.stack.enter_context(patch('pywikibot.Site'))
        self.validation = self.stack.enter_context(patch('catalog.views.validate_and_simulate', return_value={'ok': True}))
        self.stack.enter_context(patch('catalog.views.find_duplicate_candidates', return_value=[]))
        self.stack.enter_context(patch('catalog.views.save_dry_run_text', return_value=None))
        self.create = self.stack.enter_context(patch('catalog.views.create_wikidata_item', return_value='Q999'))
        self.url = reverse('wikidata-simple-preview', args=[self.item.local_identifier])
        self.save_url = reverse('wikidata-create', args=[self.item.local_identifier])

    def test_builder_keeps_list_fields_without_any_reference_snaks(self):
        claims = self.draft['payload']['claims']
        self.assertIn('P131', claims)
        self.assertIn('P571', claims)
        self.assertIn('P17', claims)
        for statements in claims.values():
            for statement in statements:
                self.assertNotIn('references', statement)
        self.assertEqual(json.loads(self.draft['payload_json']), self.draft['payload'])
        for property_id in ('P854', 'P813', 'P4656'):
            self.assertNotIn(property_id, self.draft['payload_json'])

    def test_preview_bypasses_review_simulates_and_saves_exact_separate_backup(self):
        existing = Path(self.directory) / 'lahteellinen.json'
        existing.write_text('preserve sources')
        response = self.client.get(self.url)
        self.assertContains(response, 'Dry-run onnistui')
        self.assertContains(response, 'name="without_references" value="1"')
        self.assertNotContains(response, 'Muuta lähdevalintoja')
        self.validation.assert_called_once()
        self.review.assert_not_called()
        self.create.assert_not_called()
        backups = list(Path(self.directory).rglob('*_ilman_lahteita_*.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text()), self.validation.call_args.args[0]['payload'])
        self.assertEqual(existing.read_text(), 'preserve sources')

    def test_preview_quickstatements_verifies_the_opened_draft(self):
        preview = self.client.get(self.url)
        fields = {'preview_id': preview.context['preview_id']}
        args = [self.item.local_identifier]
        start_url = reverse('wikidata-quickstatements-start', args=args)
        verify_url = reverse('wikidata-quickstatements-verify', args=args)
        retry_url = reverse('wikidata-quickstatements-not-done', args=args)
        self.assertContains(preview, f'action="{start_url}" target="_blank"')
        self.assertContains(preview, 'id="quickstatements-result" hidden')
        self.assertContains(preview, 'Onnistuiko kohteen luonti QuickStatementsissa?')
        self.assertContains(preview, f'action="{verify_url}"')
        self.assertContains(preview, f'action="{retry_url}"')

        opened = self.client.post(start_url, fields)
        self.assertEqual(opened.status_code, 302)
        target = urlsplit(opened['Location'])
        self.assertEqual(target.netloc, 'quickstatements.toolforge.org')
        commands = unquote(target.fragment)
        self.assertTrue(commands.startswith('/v1=CREATE||'))
        self.assertIn(f'LAST|Lfi|"{self.item.name}"', commands)
        self.assertIn('LAST|P131|Q582140', commands)
        self.assertNotIn('|S854|', commands)

        retry = self.client.post(retry_url, fields, follow=True)
        self.assertContains(retry, 'Kohdetta ei merkitty tehdyksi.')
        self.assertNotContains(retry, 'Wikidata-tallennus epäonnistui')
        self.item.refresh_from_db()
        self.assertFalse(self.item.wikidata_url)

        with patch('catalog.views.find_recent_quickstatements_item', return_value=('Q12345', {})) as find, \
             patch('catalog.views.fetch_wikidata_data', return_value={}):
            self.client.post(verify_url, {'preview_id': 'other-preview'})
            find.assert_not_called()
            self.client.post(verify_url, fields)
            self.assertEqual(find.call_args.args[-1], self.draft['payload'])
        self.item.refresh_from_db()
        self.assertEqual(self.item.wikidata_url, 'https://www.wikidata.org/wiki/Q12345')
        self.create.assert_not_called()

    def test_confirm_uses_signed_source_free_payload_without_review(self):
        response = self.client.post(self.save_url, {
            'without_references': '1', 'confirmation_token': sign_draft(self.item, self.draft),
        })
        self.assertEqual(response.status_code, 302)
        self.review.assert_not_called()
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.args[1]['payload'], self.draft['payload'])

    def test_creation_path_shows_the_opened_dry_run_statements(self):
        preview = self.client.get(self.url)
        preview_id = preview.context['preview_id']
        description = self.draft['descriptions']['fi']
        path = reverse('wikidata-creation-path', args=[self.item.local_identifier])
        self.assertContains(preview, f'{path}?esikatselu={preview_id}')
        fields = {'esikatselu': preview_id, 'kuvaus': description}
        path_page = self.client.get(path, fields)
        self.assertContains(path_page, f'name="esikatselu" value="{preview_id}"')

        with patch('catalog.views.recent_created_entities', return_value={
            'Q12345': {
                'labels': {'fi': {'value': self.item.name}},
                'descriptions': {'fi': {'value': description}},
                'claims': {},
            },
        }):
            checked = self.client.get(path, {**fields, 'tarkista': '1'})
        self.assertContains(checked, 'id="statements" hidden')
        for statement in self.draft['statements']:
            self.assertContains(checked, f'<code>{statement["property"]}</code>', html=True)
            self.assertContains(checked, statement['value'])
        self.create.assert_not_called()

    def test_changed_payload_cannot_be_saved_with_old_confirmation(self):
        original = copy.deepcopy(self.draft)
        self.draft['payload']['labels']['fi']['value'] = 'Muuttunut nimi'
        self.client.post(self.save_url, {
            'without_references': '1', 'confirmation_token': sign_draft(self.item, original),
        })
        self.create.assert_not_called()

    def test_simple_mode_cannot_create_existing_item(self):
        self.item.wikidata_url = 'https://www.wikidata.org/wiki/Q12345'
        self.item.save()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.validation.assert_not_called()
        self.client.post(self.save_url, {'without_references': '1'})
        self.create.assert_not_called()

    def test_normal_preview_still_requires_review(self):
        from .source_review import SourceReviewError
        self.review.side_effect = SourceReviewError('Tarkista lähteet')
        response = self.client.get(reverse('wikidata-preview', args=[self.item.local_identifier]))
        self.assertRedirects(response, reverse('source-review', args=[self.item.local_identifier]), fetch_redirect_response=False)
        self.builder.assert_not_called()
        self.validation.assert_not_called()
