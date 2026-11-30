"""Fictional data only: citation integrity, escaping, privacy and offline output."""
from copy import deepcopy
import base64
import hashlib
from html.parser import HTMLParser
import importlib.util
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('citation_report', ROOT / 'scripts/build_citation_report.py')
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)
MINIMAL_TEMPLATE = '''<!doctype html><html><head><title>@@TITLE@@</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-@@STYLE_HASH@@'; script-src 'sha256-@@SCRIPT_HASH@@'">
<style>body { color: black; }</style></head><body><header>@@HEADER@@</header>
<main id="summary">@@SUMMARY@@</main><aside id="source-list">@@SOURCES@@</aside>
<script>"use strict";</script></body></html>'''


def payload_and_outline():
    payload = {
        'reading_mode': 'message-text', 'timezone': 'UTC',
        'requested_window': {'start': '2026-01-01T00:00:00+00:00', 'end': '2026-01-08T00:00:00+00:00'},
        'messages': [
            {'id': 'ui-row-4', 'display_text': ['MeSaid:完全虚构的观点甲\n第二行'],
             'timestamp_is_exact': False,
             'display_date': {'label': 'Jan 2, 2026 01:00', 'resolved_local_minute': '2026-01-02T01:00:00+00:00'}},
            {'id': 'ui-row-8', 'display_text': ['MeSaid:完全虚构的观点乙'],
             'timestamp_is_exact': False,
             'display_date': {'label': 'Jan 3, 2026 02:00', 'resolved_local_minute': '2026-01-03T02:00:00+00:00'}},
        ]}
    outline = {
        'title': '虚构测试报告', 'subtitle': '所有文字均属虚构',
        'lead': {'text': '虚构归纳', 'sources': ['ui-row-4']},
        'sections': [{'title': '虚构主题', 'items': [
            {'heading': '虚构观点', 'kind': '归纳', 'statements': [
                {'text': '虚构分析，不是逐字引语', 'sources': ['ui-row-8', 'ui-row-4']}]}]}],
        'notes': ['完全虚构的说明']}
    bind(payload, outline)
    return payload, outline


def bind(payload, outline):
    outline['source_fingerprint'] = report.source_fingerprint(payload)


class Structure(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.nodes = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


class CitationReportTests(unittest.TestCase):
    def test_all_citations_and_backlinks_resolve_and_reuse_source_number(self):
        payload, outline = payload_and_outline()
        before = deepcopy((payload, outline))
        page, stats = report.build_report(payload, outline, MINIMAL_TEMPLATE)
        nodes = Structure(page).nodes
        ids = [attrs['id'] for _, attrs in nodes if 'id' in attrs]
        self.assertEqual(len(ids), len(set(ids)))
        for _, attrs in nodes:
            if attrs.get('href', '').startswith('#'):
                self.assertIn(attrs['href'][1:], ids)
        citations = [attrs for _, attrs in nodes if attrs.get('class') == 'citation']
        self.assertEqual([a['href'] for a in citations], ['#source-ui-row-4', '#source-ui-row-8', '#source-ui-row-4'])
        self.assertIn('引用1', citations[0]['aria-label'])
        self.assertIn('引用1', citations[2]['aria-label'])
        self.assertEqual(citations[0]['title'], '完全虚构的观点甲\n第二行')
        self.assertEqual(stats['source_rows'], 2)
        self.assertEqual(stats['cited_sources'], 2)
        self.assertEqual(stats['citation_occurrences'], 3)
        self.assertEqual((payload, outline), before)

    def test_snapshot_local_ids_cannot_be_reused_with_another_capture(self):
        payload, outline = payload_and_outline()
        payload['messages'][0]['display_text'] = ['MeSaid:虚构的另一份取样']
        with self.assertRaisesRegex(ValueError, 'different snapshot'):
            report.build_report(payload, outline, MINIMAL_TEMPLATE)

    def test_text_metadata_and_titles_cannot_create_active_markup(self):
        payload, outline = payload_and_outline()
        attack = '</pre><script>FICTIONAL()</script><img src="https://example.invalid/pixel" onerror="FICTIONAL()">'
        payload['messages'][0]['display_text'] = ['MeSaid:' + attack]
        payload['messages'][0]['display_date']['label'] = attack
        payload['timezone'] = attack
        outline['title'] = attack
        outline['sections'][0]['items'][0]['heading'] = attack
        outline['sections'][0]['items'][0]['statements'][0]['text'] = attack
        bind(payload, outline)
        page, _ = report.build_report(payload, outline, MINIMAL_TEMPLATE)
        nodes = Structure(page).nodes
        self.assertEqual(sum(tag == 'script' for tag, _ in nodes), 1)
        self.assertFalse(any(tag in {'img', 'iframe', 'object', 'embed'} for tag, _ in nodes))
        self.assertFalse(any(key.startswith('on') for _, attrs in nodes for key in attrs))
        self.assertIn('&lt;script&gt;FICTIONAL()', page)
        citation = next(attrs for _, attrs in nodes if attrs.get('class') == 'citation')
        self.assertEqual(citation['title'], attack)

    def test_credential_links_are_redacted_in_text_native_previews_and_notes(self):
        for suffix in ('?token=FICTIONAL_SECRET', '?%74oken=FICTIONAL_SECRET',
                       '?API_KEY=FICTIONAL_SECRET', '#access_token=FICTIONAL_SECRET',
                       '?client-secret=FICTIONAL_SECRET', '?auth=FICTIONAL_SECRET',
                       '#/view?token=FICTIONAL_SECRET', '?accessToken=FICTIONAL_SECRET',
                       '?clientSecret=FICTIONAL_SECRET', '?X-Amz-Signature=FICTIONAL_SECRET',
                       '?next=https://other.invalid/?token=FICTIONAL_SECRET',
                       '?next=https%3A%2F%2Fother.invalid%2F%3Ftoken%3DFICTIONAL_SECRET',
                       '?next=https%253A%252F%252Fother.invalid%252F%253Ftoken%253DFICTIONAL_SECRET'):
            with self.subTest(suffix=suffix):
                payload, outline = payload_and_outline()
                link = 'https://example.invalid/private' + suffix
                payload['messages'][0]['display_text'] = ['MeSaid:虚构链接 ' + link]
                outline['notes'] = [link]
                bind(payload, outline)
                page, _ = report.build_report(payload, outline, MINIMAL_TEMPLATE)
                self.assertNotIn('FICTIONAL_SECRET', page)
                self.assertIn(report.REDACTED, page)
        self.assertEqual(report.redact_credentials('https://example.invalid/docs?q=fictional'), 'https://example.invalid/docs?q=fictional')
        self.assertEqual(report.redact_credentials('https://fictional:credential@example.invalid/'), report.REDACTED)
        self.assertEqual(report.redact_credentials('虚构（https://example.invalid/?token=FAKE）。后文'), '虚构（' + report.REDACTED + '）。后文')
        self.assertEqual(report.redact_credentials('(https://example.invalid/?token=FAKE).'), '(' + report.REDACTED + ').')
        self.assertEqual(report.redact_credentials('https://example.invalid/?next=https://fictional:password@other.invalid/'), report.REDACTED)

    def test_template_markers_inside_user_text_are_not_interpolated(self):
        payload, outline = payload_and_outline()
        payload['messages'][0]['display_text'] = ['MeSaid:@@SOURCES@@ @@SCRIPT_HASH@@']
        bind(payload, outline)
        page, _ = report.build_report(payload, outline, MINIMAL_TEMPLATE)
        self.assertIn('@@SOURCES@@ @@SCRIPT_HASH@@', page)
        self.assertEqual(page.count('<aside id="source-list">'), 1)

    def test_inline_script_and_style_hashes_match_final_output(self):
        payload, outline = payload_and_outline()
        for template in (MINIMAL_TEMPLATE, report.TEMPLATE.read_text(encoding='utf-8')):
            page, _ = report.build_report(payload, outline, template)
            for tag in ('script', 'style'):
                body, = re.findall(fr'<{tag}>(.*?)</{tag}>', page, re.DOTALL)
                digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
                self.assertIn("'sha256-" + digest + "'", page)
            for _, attrs in Structure(page).nodes:
                self.assertFalse(attrs.get('src'))
                if 'href' in attrs:
                    self.assertTrue(attrs['href'].startswith('#'))

    def test_media_is_explicitly_labeled_and_cannot_support_opinion_citations(self):
        examples = [('Me:Sent aPhoto', '图片占位'), ('Me:Sent aFile:fictional.pdf,1KB', '附件占位'),
                    ('Me:Sent aLink,虚构卡片', '资料卡片')]
        for body, label in examples:
            with self.subTest(body=body):
                payload, outline = payload_and_outline()
                payload['messages'][0]['display_text'] = [body]
                bind(payload, outline)
                with self.assertRaisesRegex(ValueError, 'authored text'):
                    report.build_report(payload, outline, MINIMAL_TEMPLATE)
                outline['lead']['sources'] = ['ui-row-8']
                outline['sections'][0]['items'][0]['statements'][0]['sources'] = ['ui-row-8']
                page, _ = report.build_report(payload, outline, MINIMAL_TEMPLATE)
                self.assertIn(label, page)

    def test_rejects_missing_sources_false_precision_and_invalid_ids(self):
        for change in ('missing_reference', 'duplicate_id', 'unsafe_id', 'precise', 'zero_flag', 'empty_citation', 'metadata_only'):
            with self.subTest(change=change):
                payload, outline = payload_and_outline()
                if change == 'missing_reference': outline['lead']['sources'] = ['ui-row-99']
                elif change == 'duplicate_id': payload['messages'][1]['id'] = 'ui-row-4'
                elif change == 'unsafe_id': payload['messages'][0]['id'] = '\"><img>'
                elif change == 'precise': payload['messages'][0]['timestamp_is_exact'] = True
                elif change == 'zero_flag': payload['messages'][0]['timestamp_is_exact'] = 0
                elif change == 'empty_citation': outline['lead']['sources'] = []
                else: payload['reading_mode'] = 'date-metadata-only'
                bind(payload, outline)
                with self.assertRaises(ValueError):
                    report.build_report(payload, outline, MINIMAL_TEMPLATE)

    def test_ai_suggestions_are_not_mislabeled_as_user_quotes(self):
        payload, outline = payload_and_outline()
        item = outline['sections'][0]['items'][0]
        item['kind'] = '建议'
        item['statements'] = [{'text': '虚构建议', 'sources': []}]
        page, _ = report.build_report(payload, outline, MINIMAL_TEMPLATE)
        self.assertIn('AI建议 · 非原文承诺', page)
        item['statements'][0]['sources'] = ['ui-row-4']
        with self.assertRaisesRegex(ValueError, 'Recommendations'):
            report.build_report(payload, outline, MINIMAL_TEMPLATE)

    def test_cli_creates_private_exclusive_output_and_preserves_input(self):
        payload, outline = payload_and_outline()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, plan = root/'fictional.json', root/'outline.json'
            output = root/'private/report.html'
            source.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            plan.write_text(json.dumps(outline, ensure_ascii=False), encoding='utf-8')
            before = source.read_bytes()
            command = [sys.executable, str(ROOT/'scripts/build_citation_report.py'), '--input', str(source),
                       '--outline', str(plan), '--output', str(output)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(output.parent.stat().st_mode), 0o700)
            self.assertEqual(source.read_bytes(), before)
            contents = output.read_bytes()
            again = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual(output.read_bytes(), contents)


if __name__ == '__main__':
    unittest.main()
