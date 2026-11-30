"""Desktop pipeline tests: entirely synthetic, no Keychain, WeChat or real API."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'scripts'), str(ROOT/'desktop')]
import summary_service as service
import worker
from build_citation_report import build_report, source_fingerprint, TEMPLATE


def snapshot():
    return {'reading_mode': 'message-text', 'report_context': 'conversation',
            'conversation': '虚构会话甲', 'timezone': 'UTC',
            'requested_window': {'start': '2026-01-01T00:00:00+00:00', 'end': '2026-01-08T00:00:00+00:00'},
            'capture_warnings': ['虚构的界面时间限制'],
            'messages': [
                {'id': 'ui-row-4', 'table_row': 4, 'display_text': ['MeSaid:虚构的我方提议'],
                 'timestamp_is_exact': False,
                 'display_date': {'label': 'Jan 2, 2026 10:00', 'resolved_local_minute': '2026-01-02T10:00:00+00:00'}},
                {'id': 'ui-row-8', 'table_row': 8, 'display_text': ['FictionalOtherSaid:虚构的对方问题'],
                 'timestamp_is_exact': False,
                 'display_date': {'label': 'Jan 3, 2026 10:00', 'resolved_local_minute': '2026-01-03T10:00:00+00:00'}}]}


def model_reply():
    return {'lead': {'text': '虚构会话围绕提议和问题展开', 'sources': ['ui-row-4', 'ui-row-8']},
            'sections': [{'title': '虚构主题', 'items': [
                {'heading': '尚待核对', 'kind': '待确认', 'statements': [
                    {'text': '虚构的问题，未说明完成', 'sources': ['ui-row-8']}]},
                {'heading': 'AI建议', 'kind': '建议', 'statements': [
                    {'text': '虚构的后续建议', 'sources': []}]}]}]}


def capture_request():
    return {'operation': 'capture', 'conversation': '虚构会话甲', 'confirmed_chat': True,
            'start': '2026-01-01T00:00:00Z', 'end': '2026-01-08T00:00:00Z', 'timezone': 'UTC'}


def summary_request(job_id):
    return {'operation': 'summarize', 'job_id': job_id, 'consent': True,
            'base_url': 'https://example.invalid/v1', 'model': 'fictional-model', 'api_key': 'FICTIONAL_KEY_ONLY'}


class DesktopSummaryTests(unittest.TestCase):
    def test_prompt_sanitizes_credential_links_and_never_opens_media(self):
        source = snapshot()
        source['messages'][0]['display_text'] += ['https://example.invalid/#/view?token=FICTIONAL_CREDENTIAL']
        source['messages'].append({**deepcopy(source['messages'][0]), 'id': 'ui-row-9',
                                   'display_text': ['FictionalOther:Sent aPhoto']})
        before = deepcopy(source)
        messages = service.make_messages(source)
        text = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn('FICTIONAL_CREDENTIAL', text)
        self.assertIn('不可信资料', text)
        self.assertIn('不是全部由应用使用者说的', text)
        self.assertFalse(service.model_sources(source)[2]['citable'])
        self.assertEqual(source, before)

    def test_empty_and_oversize_never_call_api(self):
        source = snapshot(); source['messages'] = []
        with patch.object(service, 'request_outline') as call:
            with self.assertRaises(service.SummaryError): service.summarize_snapshot(source, base_url='', model='', api_key='')
            call.assert_not_called()
        source = snapshot(); source['messages'][0]['display_text'] = ['虚构' * 31_000]
        with self.assertRaisesRegex(service.SummaryError, '上限'): service.make_messages(source)

    def test_valid_outline_binds_source_and_supports_both_speakers(self):
        source = snapshot(); before = deepcopy(source)
        plan = service.parse_outline('```json\n' + json.dumps(model_reply(), ensure_ascii=False) + '\n```', source)
        self.assertEqual(plan['source_fingerprint'], source_fingerprint(source))
        page, stats = build_report(source, plan, TEMPLATE.read_text(encoding='utf-8'))
        self.assertEqual(stats['cited_sources'], 2)
        self.assertIn('MeSaid:虚构的我方提议', page)
        self.assertIn('FictionalOtherSaid:虚构的对方问题', page)
        self.assertIn('发言者以界面标签为准', page)
        self.assertNotIn('你的原话', page)
        self.assertNotIn('这一个月', page)
        self.assertEqual(source, before)

    def test_invalid_model_references_schema_and_inference_are_rejected(self):
        for variant in ('missing_id', 'extra', 'no_refs', 'advice_refs', 'duplicate', 'kind', 'empty_section', 'not_json', 'media'):
            with self.subTest(variant=variant):
                reply = model_reply(); source = snapshot()
                if variant == 'missing_id': reply['lead']['sources'] = ['ui-row-999']
                elif variant == 'extra': reply['html'] = '<script>fake()</script>'
                elif variant == 'no_refs': reply['lead']['sources'] = []
                elif variant == 'advice_refs': reply['sections'][0]['items'][1]['statements'][0]['sources'] = ['ui-row-4']
                elif variant == 'duplicate': reply['lead']['sources'] = ['ui-row-4', 'ui-row-4']
                elif variant == 'kind': reply['sections'][0]['items'][0]['kind'] = '已核验'
                elif variant == 'empty_section': reply['sections'] = []
                elif variant == 'media': source['messages'][1]['display_text'] = ['Other:Sent aFile:fictional.pdf']
                content = 'not json FICTIONAL_SECRET' if variant == 'not_json' else json.dumps(reply)
                with self.assertRaises(service.SummaryError) as caught: service.parse_outline(content, source)
                self.assertNotIn('FICTIONAL_SECRET', str(caught.exception))

    def test_api_transport_is_single_post_with_no_tools_and_bounded_read(self):
        response = Mock(); response.getcode.return_value = 200
        response.read.return_value = json.dumps({'choices': [{'message': {'content': json.dumps(model_reply())}}]}).encode()
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        opener = Mock(); opener.open.return_value = response
        with patch.object(service.urllib.request, 'build_opener', return_value=opener) as create:
            plan = service.summarize_snapshot(snapshot(), **{k: summary_request('x')[k] for k in ('base_url', 'model', 'api_key')})
        self.assertEqual(plan['lead']['sources'], ['ui-row-4', 'ui-row-8'])
        opener.open.assert_called_once()
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://example.invalid/v1/chat/completions')
        body = json.loads(request.data)
        self.assertNotIn('FICTIONAL_KEY_ONLY', request.data.decode())
        self.assertNotIn('tools', body)
        self.assertEqual(request.get_header('Authorization'), 'Bearer FICTIONAL_KEY_ONLY')
        response.read.assert_called_once_with(service.MAX_RESPONSE_BYTES + 1)
        self.assertIsInstance(create.call_args.args[0], service._NoRedirect)

    def test_current_key_in_chat_is_not_sent_as_content_and_echo_is_refused(self):
        response = Mock(); response.getcode.return_value = 200
        response.read.return_value = json.dumps({'choices': [{'message': {'content': 'FICTIONAL_KEY_ONLY'}}]}).encode()
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        opener = Mock(); opener.open.return_value = response
        with patch.object(service.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaisesRegex(service.SummaryError, '疑似包含当前密钥'):
                service.request_outline([{'role': 'user', 'content': '虚构文本 FICTIONAL_KEY_ONLY'}],
                                        base_url='https://example.invalid', model='fictional', api_key='FICTIONAL_KEY_ONLY')
        self.assertNotIn(b'FICTIONAL_KEY_ONLY', opener.open.call_args.args[0].data)

    def test_conversation_source_keeps_leading_newline_and_marks_empty_rows(self):
        source = snapshot()
        source['messages'][0]['display_text'] = ['\n虚构的前导空行']
        source['messages'].append({**deepcopy(source['messages'][0]), 'id': 'ui-row-10', 'display_text': []})
        plan = service.parse_outline(json.dumps(model_reply()), source)
        page, stats = build_report(source, plan, TEMPLATE.read_text(encoding='utf-8'))
        self.assertIn('class="original-text">\n虚构的前导空行</div>', page)
        self.assertIn('无可访问文字', page)
        self.assertFalse(service.model_sources(source)[2]['citable'])

    def test_transport_failures_never_echo_provider_or_keys(self):
        for error in (urllib.error.HTTPError('https://example.invalid/SECRET', 401, 'FICTIONAL_PROVIDER_SECRET', {}, None),
                      urllib.error.URLError('FICTIONAL_PROVIDER_SECRET')):
            opener = Mock(); opener.open.side_effect = error
            with patch.object(service.urllib.request, 'build_opener', return_value=opener):
                with self.assertRaises(service.SummaryError) as caught:
                    service.request_outline([], base_url='https://example.invalid', model='fictional', api_key='FICTIONAL_KEY_ONLY')
            self.assertNotIn('FICTIONAL_PROVIDER_SECRET', str(caught.exception))
            self.assertNotIn('FICTIONAL_KEY_ONLY', str(caught.exception))
            opener.open.assert_called_once()
        with patch.object(service.urllib.request, 'build_opener') as create:
            with self.assertRaises(service.SummaryError):
                service.request_outline([], base_url='http://example.invalid', model='fictional', api_key='FICTIONAL_KEY_ONLY')
            create.assert_not_called()


class DesktopWorkerTests(unittest.TestCase):
    def test_capture_does_not_send_anything_then_consented_summary_is_private(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)/'jobs'
            fake_capture = Mock(return_value=snapshot()); fake_summary = Mock()
            captured = worker.run_request(capture_request(), root=root, capture_fn=fake_capture, summarize_fn=fake_summary)
            fake_summary.assert_not_called()
            directory = root/captured['job_id']; before = (directory/'records.json').read_bytes()
            self.assertEqual(captured['rows'], 2)
            self.assertNotIn('api_key', (directory/'capture.json').read_text())
            request = summary_request(captured['job_id'])
            denied = dict(request, consent=False)
            with self.assertRaises(worker.WorkerError): worker.run_request(denied, root=root, summarize_fn=fake_summary)
            fake_summary.assert_not_called()
            fake_summary.return_value = service.parse_outline(json.dumps(model_reply()), snapshot())
            complete = worker.run_request(request, root=root, summarize_fn=fake_summary)
            fake_summary.assert_called_once()
            report = Path(complete['report_path'])
            self.assertTrue(report.is_file()); self.assertEqual(complete['citations'], 2)
            self.assertNotIn('FICTIONAL_KEY_ONLY', report.read_text())
            for path in directory.iterdir():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertNotIn(b'FICTIONAL_KEY_ONLY', path.read_bytes())
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual((directory/'records.json').read_bytes(), before)

    def test_confirmation_invalid_dates_and_wrong_chat_never_store_or_upload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)/'jobs'; call = Mock()
            for request in (dict(capture_request(), confirmed_chat=False), dict(capture_request(), start='invalid'),
                            dict(capture_request(), start='2026-01-01T00:00:00')):
                with self.assertRaises(worker.WorkerError): worker.run_request(request, root=root, capture_fn=call)
            call.assert_not_called(); self.assertFalse(root.exists())
            call.return_value = dict(snapshot(), conversation='其他虚构会话')
            with self.assertRaises(worker.WorkerError): worker.run_request(capture_request(), root=root, capture_fn=call)
            self.assertFalse(root.exists())

    def test_name_whitespace_is_not_silently_changed_to_another_chat(self):
        with tempfile.TemporaryDirectory() as temporary:
            request = dict(capture_request(), conversation='虚构会话甲 ')
            capture_fn = Mock(return_value=snapshot())
            with self.assertRaises(worker.WorkerError):
                worker.run_request(request, root=Path(temporary)/'jobs', capture_fn=capture_fn)
            self.assertEqual(capture_fn.call_args.args[0], '虚构会话甲 ')

    def test_job_path_traversal_symlinks_and_changed_sources_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)/'jobs'; call = Mock()
            for identifier in ('../outside', '', '../../etc/passwd', 'NOT-A-UUID'):
                with self.assertRaises(worker.WorkerError): worker.run_request(summary_request(identifier), root=root, summarize_fn=call)
            captured = worker.run_request(capture_request(), root=root, capture_fn=Mock(return_value=snapshot()))
            source = root/captured['job_id']/'records.json'
            source.write_text(json.dumps(dict(snapshot(), conversation='虚构变化')), encoding='utf-8')
            with self.assertRaisesRegex(worker.WorkerError, '变化'):
                worker.run_request(summary_request(captured['job_id']), root=root, summarize_fn=call)
            call.assert_not_called()
            source.unlink(); source.symlink_to(Path(temporary)/'missing')
            with self.assertRaises(worker.WorkerError): worker.run_request(summary_request(captured['job_id']), root=root, summarize_fn=call)
            call.assert_not_called()

    def test_current_api_key_cannot_be_written_to_report_or_outline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)/'jobs'
            captured = worker.run_request(capture_request(), root=root, capture_fn=Mock(return_value=snapshot()))
            plan = service.parse_outline(json.dumps(model_reply()), snapshot())
            plan['lead']['text'] += ' FICTIONAL_KEY_ONLY'
            with self.assertRaisesRegex(worker.WorkerError, 'API Key'):
                worker.run_request(summary_request(captured['job_id']), root=root, summarize_fn=Mock(return_value=plan))
            self.assertFalse(list((root/captured['job_id']).glob('review-*')))


if __name__ == '__main__':
    unittest.main()
