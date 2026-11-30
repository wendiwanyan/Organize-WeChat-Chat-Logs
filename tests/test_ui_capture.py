"""Synthetic AX fixtures only: never open WeChat or read real messages."""
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import wechat_ui_capture as capture_module


def date_row(label):
    return {'role': 'AXRow', 'bounds': [0, 0, 600, 42], 'title': label}


def message(label, role='AXUnknown'):
    return {'role': 'AXRow', 'bounds': [0, 0, 600, 90],
            'children': [{'role': role, 'title': label, 'body_tag': label}]}


class FakeAX:
    def __init__(self, rows, header='File Transfer', trusted=True):
        self.rows = rows
        self.header = {'role': 'AXStaticText', 'value': header}
        self.table = {'children': rows}
        self.read_bodies = []
        self.refs = []
        self.ax = SimpleNamespace(AXIsProcessTrusted=lambda: trusted,
                                  AXUIElementCreateApplication=lambda pid: 1)

    def attr(self, node, name):
        return {'role': 'AXWindow'} if name == 'AXFocusedWindow' else None

    def text(self, node, name):
        if name != 'AXRole' and node.get('body_tag'):
            self.read_bodies.append(node['body_tag'])
        return node.get({'AXRole': 'role', 'AXTitle': 'title', 'AXValue': 'value'}.get(name, '_'))

    def children(self, node):
        return node.get('children', [])

    def geometry(self, node):
        return node.get('bounds')


class UITests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 29, 2, 13, tzinfo=ZoneInfo('America/Los_Angeles'))

    def run_capture(self, ax, now=None, last=None, **kwargs):
        def resolve(fake, window, path):
            return fake.header if path == capture_module.HEADER else fake.table
        with patch.object(capture_module, 'resolve', side_effect=resolve), \
             patch.object(capture_module.subprocess, 'run', return_value=SimpleNamespace(stdout='123\n')):
            return capture_module.capture(ax, now or self.now, last, **kwargs)

    def test_realistic_english_date_formats(self):
        for label in ('Nov 19, 2026 09:32', 'November 19, 2026 09:32', '2026-11-19 09:32'):
            self.assertEqual(capture_module.parse_date_label(label, self.now).day, 19)
        self.assertEqual(capture_module.parse_date_label('Yesterday 19:33', self.now).day, 28)
        self.assertEqual(capture_module.parse_date_label('Monday 04:20', self.now).day, 23)
        self.assertEqual(capture_module.parse_date_label('01:10', self.now).day, 29)

    def test_unrecognized_separator_stops_before_reading_any_body(self):
        ax = FakeAX([date_row('unsupported display'), message('must not read')])
        with self.assertRaises(ValueError):
            self.run_capture(ax)
        self.assertEqual(ax.read_bodies, [])

    def test_only_in_window_bodies_are_read(self):
        ax = FakeAX([message('undated leading'), date_row('Nov 21, 2026 22:00'), message('old body'),
                     date_row('Nov 22, 2026 03:37'), message('in window'),
                     date_row('01:10'), message('latest')])
        result = self.run_capture(ax)
        self.assertEqual(len(result['messages']), 2)
        self.assertNotIn('undated leading', ax.read_bodies)
        self.assertNotIn('old body', ax.read_bodies)
        self.assertEqual(result['skipped_undated_leading_rows'], 1)
        self.assertFalse(result['messages'][0]['timestamp_is_exact'])

    def test_exact_left_boundary_and_exclusive_right_boundary(self):
        ax = FakeAX([date_row('Nov 22, 2026 02:12'), message('before'),
                     date_row('Nov 22, 2026 02:13'), message('included'),
                     date_row('02:13'), message('at end')])
        result = self.run_capture(ax)
        self.assertEqual([m['display_text'] for m in result['messages']], [['included']])
        self.assertNotIn('before', ax.read_bodies)
        self.assertNotIn('at end', ax.read_bodies)

    def test_recent_limit_does_not_read_unchosen_bodies(self):
        ax = FakeAX([date_row('01:10'), message('first'), message('second'), message('third')])
        result = self.run_capture(ax, last=2)
        self.assertEqual(len(result['messages']), 2)
        self.assertNotIn('first', ax.read_bodies)
        self.assertEqual(result['eligible_loaded_messages'], 3)

    def test_repeat_occurrences_are_retained(self):
        ax = FakeAX([date_row('01:10'), message('same fictional text'), message('same fictional text')])
        result = self.run_capture(ax)
        self.assertEqual(len(result['messages']), 2)
        self.assertNotEqual(result['messages'][0]['id'], result['messages'][1]['id'])

    def test_different_chat_fails_before_reading_message_bodies(self):
        ax = FakeAX([date_row('01:10'), message('not authorized')], header='Another conversation')
        with self.assertRaises(ValueError):
            self.run_capture(ax)
        self.assertEqual(ax.read_bodies, [])

    def test_revoked_accessibility_fails_before_process_lookup(self):
        ax = FakeAX([], trusted=False)
        with patch.object(capture_module.subprocess, 'run') as process:
            with self.assertRaises(ValueError):
                capture_module.capture(ax, self.now)
            process.assert_not_called()

    def test_editable_input_values_are_never_read(self):
        ax = FakeAX([date_row('01:10'), message('private draft', role='AXTextArea')])
        result = self.run_capture(ax)
        self.assertEqual(result['messages'][0]['display_text'], [])
        self.assertEqual(ax.read_bodies, [])

    def test_auxiliary_link_metadata_is_never_merged_into_body(self):
        row = message('fictional message body')
        leaf = row['children'][0]
        leaf['value'] = 'https://example.invalid/unrelated-metadata'
        ax = FakeAX([date_row('01:10'), row])
        with patch.object(ax, 'text', wraps=ax.text) as reads:
            result = self.run_capture(ax)
        self.assertEqual(result['messages'][0]['display_text'], ['fictional message body'])
        leaf_attributes = [call.args[1] for call in reads.call_args_list if call.args[0] is leaf]
        self.assertNotIn('AXDescription', leaf_attributes)
        self.assertNotIn('AXValue', leaf_attributes)

    def test_changing_list_discards_snapshot(self):
        ax = FakeAX([date_row('01:10'), message('fictional body')])
        original = ax.children
        table_reads = 0

        def changing_children(node):
            nonlocal table_reads
            if node is ax.table:
                table_reads += 1
                if table_reads > 1:
                    return ax.rows + [message('fictional newly loaded body')]
            return original(node)

        with patch.object(ax, 'children', side_effect=changing_children):
            with self.assertRaisesRegex(ValueError, 'Message list changed'):
                self.run_capture(ax)

    def test_thirty_day_window_includes_older_messages_but_not_thirty_one_days(self):
        ax = FakeAX([date_row('Oct 29, 2026 02:13'), message('fictional thirty-one-day-old body'),
                     date_row('Nov 09, 2026 10:00'), message('fictional older-than-week body'),
                     date_row('01:10'), message('fictional recent body')])
        result = self.run_capture(ax, days=30)
        self.assertEqual([m['display_text'] for m in result['messages']],
                         [['fictional older-than-week body'], ['fictional recent body']])
        self.assertEqual(result['eligible_loaded_messages'], 2)
        self.assertEqual(result['reading_mode'], 'message-text')
        self.assertNotIn('fictional thirty-one-day-old body', ax.read_bodies)

    def test_thirty_days_is_720_hours_across_dst(self):
        now = datetime(2026, 11, 4, 12, 0, tzinfo=ZoneInfo('America/Los_Angeles'))
        ax = FakeAX([date_row('Oct 05, 2026 12:59'), message('fictional before cutoff'),
                     date_row('Oct 05, 2026 13:00'), message('fictional at cutoff'),
                     date_row('Nov 04, 2026 12:00'), message('fictional at end')])
        result = self.run_capture(ax, now=now, days=30)
        start = datetime.fromisoformat(result['requested_window']['start'])
        end = datetime.fromisoformat(result['requested_window']['end'])
        self.assertEqual((end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds(),
                         720 * 3600)
        self.assertEqual(start.isoformat(), '2026-10-05T13:00:00-07:00')
        self.assertEqual(end, now)
        self.assertEqual([m['display_text'] for m in result['messages']], [['fictional at cutoff']])
        self.assertNotIn('fictional before cutoff', ax.read_bodies)
        self.assertNotIn('fictional at end', ax.read_bodies)

    def test_metadata_only_scans_dates_and_counts_without_reading_any_message_text(self):
        labels = ['Oct 29, 2026 02:13', 'Nov 09, 2026 10:00',
                  'Nov 28, 2026 12:00', 'Nov 29, 2026 02:13']
        rows = [message('fictional undated body'),
                date_row(labels[0]), message('fictional out-of-window body'),
                date_row(labels[1]), message('fictional older eligible body'),
                date_row(labels[2]), message('fictional recent first body'),
                message('fictional recent second body'),
                date_row(labels[3]), message('fictional at-end body')]
        # Track text attribute reads on message rows as well as their descendants.
        for row in rows:
            if row['bounds'][3] == 90:
                row['body_tag'] = row['children'][0]['body_tag']
        ax = FakeAX(rows)
        result = self.run_capture(ax, last=1, days=30, metadata_only=True)
        self.assertEqual(ax.read_bodies, [])
        self.assertEqual(result['messages'], [])
        self.assertEqual(result['reading_mode'], 'metadata-only')
        self.assertEqual(result['eligible_loaded_messages'], 3)
        self.assertEqual(result['skipped_undated_leading_rows'], 1)
        self.assertEqual([date['label'] for date in result['date_separators']], labels)

    def test_invalid_days_fail_before_any_accessibility_or_process_calls(self):
        for days in (0, 367):
            with self.subTest(days=days):
                ax = Mock()
                with patch.object(capture_module.subprocess, 'run') as process:
                    with self.assertRaises(ValueError):
                        capture_module.capture(ax, self.now, days=days)
                    process.assert_not_called()
                self.assertEqual(ax.mock_calls, [])

    def test_week_is_168_hours_across_dst(self):
        now = datetime(2026, 11, 4, 12, 0, tzinfo=ZoneInfo('America/Los_Angeles'))
        result = self.run_capture(FakeAX([]), now=now)
        start = datetime.fromisoformat(result['requested_window']['start'])
        end = datetime.fromisoformat(result['requested_window']['end'])
        self.assertEqual((end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds(), 168 * 3600)
        self.assertEqual(start.hour, 13)


if __name__ == '__main__':
    unittest.main()
