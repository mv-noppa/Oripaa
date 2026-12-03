import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import TestCase

from wikipedia_tables_to_json import DEFAULT_URL
from catalog.models import WikiItem
from catalog.services import fetch_and_import, import_json_file


class SourceAuditImportTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.audit = Path(self.directory.name) / 'audit.json'
        self.snapshot = Path(self.directory.name) / 'list.json'
        self.data = {
            'lähde': DEFAULT_URL,
            'osio': '',
            'taulukoita': 1,
            'kohteet': [{
                'Julkinen teos': 'Muistokivi',
                'Paikka': 'Kirkkomaa',
                'Paljastusvuosi': '1955',
                '_lähteet': [{'teksti': 'Lähde', 'linkit': ['https://example.test/source']}],
            }],
        }
        self.snapshot.write_text(json.dumps(self.data), encoding='utf-8')
        self.path_patch = patch('catalog.source_review.SOURCE_AUDIT_FILE', self.audit)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.url_patch = patch(
            'catalog.management.commands.check_source_urls.check_source_url',
            return_value={
                'http_koodi': 404, 'tila': 'puuttuu',
                'huomio': 'Lähdesivua ei löytynyt (HTTP 404).',
                'tarkistettu': '2026-11-19T12:00:00+00:00',
            },
        )
        self.check_url = self.url_patch.start()
        self.addCleanup(self.url_patch.stop)

    def assert_audit_created(self):
        audit = json.loads(self.audit.read_text(encoding='utf-8'))
        self.assertEqual(audit['teoksia'], 1)
        self.assertEqual(audit['teokset'][0]['teos'], 'Muistokivi')
        self.assertEqual(audit['teokset'][0]['lähteet'][0]['saatavuus']['http_koodi'], 404)
        self.check_url.assert_called_once_with('https://example.test/source', timeout=10)

    def test_first_json_import_builds_audit_and_checks_urls(self):
        import_json_file(self.snapshot)
        self.assert_audit_created()

    @patch('catalog.services.attach_wikidata')
    @patch('catalog.services.extract')
    @patch('catalog.services.fetch_wikipedia_html', return_value='<html></html>')
    def test_first_live_import_builds_audit_and_checks_urls(self, fetch, extract, attach):
        extract.return_value = self.data
        fetch_and_import()
        self.assert_audit_created()

    def test_reimport_preserves_hand_edited_audit_without_network_requests(self):
        import_json_file(self.snapshot)
        original = self.audit.read_text() + '  '
        self.audit.write_text(original)
        self.check_url.reset_mock()
        import_json_file(self.snapshot)
        self.assertEqual(self.audit.read_text(), original)
        self.check_url.assert_not_called()

    def test_existing_list_gets_missing_audit_on_next_import(self):
        import_json_file(self.snapshot)
        self.audit.unlink()
        self.check_url.reset_mock()
        import_json_file(self.snapshot)
        self.assert_audit_created()

    def test_other_list_and_empty_list_do_not_create_audit(self):
        for changes in ({'lähde': 'https://fi.wikipedia.org/wiki/Testi'}, {'kohteet': []}):
            with self.subTest(changes=changes):
                self.snapshot.write_text(json.dumps({**self.data, **changes}), encoding='utf-8')
                import_json_file(self.snapshot)
                self.assertFalse(self.audit.exists())
        self.check_url.assert_not_called()

    @patch('catalog.management.commands.check_source_urls.Command.handle', side_effect=CommandError('Tarkistus estyi'))
    def test_check_failure_keeps_import_and_audit_and_returns_warning(self, check):
        result = import_json_file(self.snapshot)
        self.assertEqual(WikiItem.objects.count(), 1)
        self.assertTrue(self.audit.exists())
        self.assertIn('check_source_urls', result.source_audit_warning)

    def test_failed_import_does_not_create_audit(self):
        self.snapshot.write_text(json.dumps({**self.data, 'kohteet': None}), encoding='utf-8')
        with self.assertRaises(ValueError):
            import_json_file(self.snapshot)
        self.assertFalse(self.audit.exists())
        self.check_url.assert_not_called()
