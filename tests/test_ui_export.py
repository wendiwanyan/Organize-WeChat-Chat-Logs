"""Purely synthetic, in-memory export tests; never read snapshots or user data."""
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import export_ui_records as export_module


def fictional_record(identifier='ui-row-1', display_text=None):
    return {
        'id': identifier,
        'table_row': int(identifier.rsplit('-', 1)[1]),
        'display_date': {
            'row': 0,
            'label': 'Nov 28, 2026 12:00',
            'resolved_local_minute': '2026-11-28T12:00:00-08:00',
        },
        'timestamp_is_exact': False,
        'display_text': ['纯属虚构的显示文字'] if display_text is None else display_text,
    }


def fictional_payload(records=None):
    return {
        'source': 'Synthetic AX fixture; not an actual conversation',
        'reading_mode': 'message-text',
        'captured_at': '2026-11-29T02:13:00-08:00',
        'timezone': 'America/Los_Angeles',
        'requested_window': {
            'start': '2026-10-30T03:13:00-07:00',
            'end': '2026-11-29T02:13:00-08:00',
        },
        'coverage': {'loaded_only': True, 'notes': ['entirely fictional fixture']},
        'messages': [fictional_record()] if records is None else records,
    }


class UIExportTests(unittest.TestCase):
    def test_metadata_only_snapshot_is_rejected(self):
        payload = fictional_payload([])
        payload['reading_mode'] = 'metadata-only'
        with self.assertRaisesRegex(ValueError, 'message-text'):
            export_module.make_exports(payload)

    def test_duplicate_snapshot_row_ids_are_rejected(self):
        payload = fictional_payload([
            fictional_record('ui-row-4', ['fictional first body']),
            fictional_record('ui-row-4', ['fictional different body']),
        ])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            export_module.make_exports(payload)

    def test_each_record_must_explicitly_mark_timestamp_as_approximate(self):
        for flag in ('missing', True, None, 0, 'false'):
            with self.subTest(flag=flag):
                payload = fictional_payload()
                record = payload['messages'][0]
                if flag == 'missing':
                    del record['timestamp_is_exact']
                else:
                    record['timestamp_is_exact'] = flag
                with self.assertRaisesRegex(ValueError, 'approximate'):
                    export_module.make_exports(payload)

    def test_raw_message_markdown_html_and_backticks_stay_inside_code_fence(self):
        parts = [
            '![fictional image](https://example.invalid/not-an-image.png)',
            '<img src="https://example.invalid/not-an-image.png">',
            '<script>fictionalFunction()</script>',
            '`fictional inline code`',
            '```\nfictional three-backtick block\n```',
            '``````\nfictional six-backtick block\n``````',
        ]
        body = '\n'.join(parts)
        exports, _ = export_module.make_exports(fictional_payload([
            fictional_record(display_text=parts),
        ]))
        markdown = exports['records.md']
        opening = re.search(r'(?m)^(`{3,})text\n', markdown)
        self.assertIsNotNone(opening)
        marker = opening.group(1)
        longest_body_marker = max(len(match.group()) for match in re.finditer(r'`+', body))
        self.assertGreater(len(marker), longest_body_marker)
        closing = markdown.index('\n' + marker + '\n', opening.end())
        self.assertEqual(markdown[opening.end():closing], body)
        outside_fence = markdown[:opening.start()] + markdown[closing + len(marker) + 2:]
        for active_markup in parts[:3]:
            self.assertNotIn(active_markup, outside_fence)
        self.assertEqual(json.loads(exports['records.json'])['messages'][0]['display_text'], parts)

    def test_snapshot_metadata_cannot_inject_markdown_images_html_or_headings(self):
        for field in ('start', 'end', 'timezone', 'label', 'day'):
            with self.subTest(field=field):
                payload = fictional_payload()
                token = 'fictional' + field
                attack = (f'![{token}](https://example.invalid/{token})\r\n'
                          f'<img src="https://example.invalid/{token}">\n# {token}')
                if field in ('start', 'end'):
                    payload['requested_window'][field] = attack
                elif field == 'timezone':
                    payload['timezone'] = attack
                elif field == 'label':
                    payload['messages'][0]['display_date']['label'] = attack
                else:
                    # Day headings use only the first ten characters of this string.
                    attack = '<img>\n#x'
                    payload['messages'][0]['display_date']['resolved_local_minute'] = attack
                before = deepcopy(payload)
                exports, _ = export_module.make_exports(payload)
                markdown = exports['records.md']
                self.assertNotIn('<img', markdown)
                self.assertNotIn(f'![{token}](', markdown)
                self.assertNotIn('\n# ' + token, markdown)
                self.assertNotIn('\n#x', markdown)
                self.assertNotIn('\r', markdown)
                self.assertIn('&lt;img', markdown)
                if field != 'day':
                    self.assertIn(token, markdown)
                self.assertEqual(json.loads(exports['records.json']), before)
                self.assertEqual(payload, before)

    def test_fence_is_safe_for_empty_text_and_arbitrary_backtick_runs(self):
        for text in ('', 'fictional plain text', '`', '```', '````````',
                     '````\nfictional body\n```\n`````'):
            with self.subTest(text=text):
                longest = max([2] + [len(match.group()) for match in re.finditer(r'`+', text)])
                marker = '`' * (longest + 1)
                self.assertEqual(export_module.fenced(text), f'{marker}text\n{text}\n{marker}\n')

    def test_csv_formula_prefixes_are_escaped_even_after_whitespace(self):
        for whitespace in ('', ' ', '\t', '\r\n', '\u2003'):
            for prefix in ('=', '+', '-', '@'):
                with self.subTest(whitespace=whitespace, prefix=prefix):
                    text = whitespace + prefix + 'FICTIONAL("quoted, value")'
                    self.assertEqual(export_module.csv_cell(text), "'" + text)
        for safe in ('', 'fictional plain text', '纯属虚构', '2026-11-28T12:00:00-08:00',
                     '["=fictional formula"]', "'=already escaped"):
            with self.subTest(safe=safe):
                self.assertEqual(export_module.csv_cell(safe), safe)

    def test_exported_csv_has_utf8_bom_escaped_cells_and_lossless_text_arrays(self):
        parts = ['=FICTIONAL()', '+fictional', '-fictional', '@fictional',
                 '虚构文字, "quoted"\nfictional second line']
        for prefix in ('=', '+', '-', '@'):
            with self.subTest(prefix=prefix):
                record = fictional_record(display_text=parts)
                # Adversarial synthetic metadata, never a real date label or formula.
                record['display_date']['label'] = ' \t' + prefix + 'FICTIONAL("value, quoted")'
                exports, _ = export_module.make_exports(fictional_payload([record]))
                csv_text = exports['records.csv']
                self.assertTrue(csv_text.encode('utf-8').startswith(b'\xef\xbb\xbf'))
                self.assertEqual(csv_text.count('\ufeff'), 1)
                rows = list(csv.reader(io.StringIO(csv_text[1:], newline='')))
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[0][0], '取样行ID')
                self.assertEqual(rows[1][0], record['id'])
                self.assertEqual(rows[1][2], "'" + record['display_date']['label'])
                self.assertEqual(json.loads(rows[1][3]), parts)
                self.assertEqual(rows[1][4], str(record['table_row']))

    def test_same_content_with_different_row_ids_is_not_deduplicated(self):
        parts = ['完全虚构的重复文字', 'fictional second line']
        payload = fictional_payload([
            fictional_record('ui-row-4', parts.copy()),
            fictional_record('ui-row-8', parts.copy()),
        ])
        exports, stats = export_module.make_exports(payload)
        records = json.loads(exports['records.json'])['messages']
        self.assertEqual([record['id'] for record in records], ['ui-row-4', 'ui-row-8'])
        self.assertEqual([record['display_text'] for record in records], [parts, parts])
        self.assertEqual(stats['messages'], 2)
        self.assertEqual(stats['daily_display_rows'], {'2026-11-28': 2})
        self.assertEqual(json.loads(exports['manifest.json']), stats)
        self.assertEqual(len(list(csv.reader(io.StringIO(exports['records.csv'][1:], newline='')))), 3)
        markdown = exports['records.md']
        self.assertEqual(markdown.count('<a id="ui-row-4"></a>'), 1)
        self.assertEqual(markdown.count('<a id="ui-row-8"></a>'), 1)
        self.assertEqual(markdown.count('\n'.join(parts)), 2)

    def test_make_exports_does_not_mutate_original_payload(self):
        payload = fictional_payload([
            fictional_record('ui-row-3', ['fictional first body']),
            fictional_record('ui-row-9', ['fictional second body', '虚构附加行']),
        ])
        before = deepcopy(payload)
        exports, stats = export_module.make_exports(payload)
        self.assertEqual(payload, before)
        self.assertEqual(json.loads(exports['records.json']), before)
        self.assertEqual(set(exports), {'records.json', 'records.csv', 'records.md', 'manifest.json'})
        repeated_exports, repeated_stats = export_module.make_exports(payload)
        self.assertEqual(payload, before)
        self.assertEqual(repeated_exports, exports)
        self.assertEqual(repeated_stats, stats)


if __name__ == '__main__':
    unittest.main()
