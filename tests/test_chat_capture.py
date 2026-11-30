"""Synthetic AX only. No native AX construction, UI calls, or real message IO."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import capture_chat as capture

UTC = timezone.utc
NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


def date(label):
    return {'role': 'AXRow', 'height': 42, 'title': label}


def message(title, *, sender=None, role='AXStaticText'):
    leaf = {'role': role, 'title': title, 'body': True,
            'value': 'SYNTHETIC_VALUE_SECRET', 'description': 'SYNTHETIC_DESCRIPTION_SECRET'}
    children = ([{'role': 'AXStaticText', 'title': sender, 'body': True}] if sender else []) + [leaf]
    return {'role': 'AXRow', 'height': 90, 'children': children, 'body': True}


class FakeAX:
    """Same tiny adapter protocol as _NativeAX; refs are synthetic dicts."""

    def __init__(self, rows=None, *, header='测试会话', trusted=True):
        self.rows = rows if rows is not None else [date('Nov 18, 2026 08:00'), message('旧消息'),
                                                 date('Nov 19, 2026 09:00'), message('区间消息')]
        self.header = {'role': 'AXStaticText', 'value': header}
        self.table = {'role': 'AXTable'}
        self.bar = {'role': 'AXScrollBar'}
        self.area = {'role': 'AXScrollArea', 'children': [self.table, self.bar]}
        panel = {'children': [self.area, self.header]}
        branch = {'children': [{} for _ in range(4)] + [panel]}
        self.window = {'role': 'AXWindow', 'children': [{} for _ in range(12)] + [branch]}
        self.windows = [self.window]
        self.pids = [123]
        self.permission = trusted
        self.position = 1
        self.scrolls = []
        self.reads = []
        self.body_reads = []
        self.closed = False
        self.table_reads = 0
        self.on_table_read = None
        self.on_body_read = None
        self.on_scroll = None
        self.scroll_status = 0
        self.bad_geometry = False

    def trusted(self):
        return self.permission

    def processes(self):
        return self.pids

    def focused_windows(self, pid):
        return self.windows

    def same(self, first, second):
        return first is second

    def text(self, node, name):
        self.reads.append((node, name))
        if node.get('body') and name != 'AXRole':
            self.body_reads.append((node, name))
            if self.on_body_read:
                self.on_body_read(self)
        return node.get({'AXRole': 'role', 'AXTitle': 'title',
                         'AXValue': 'value', 'AXDescription': 'description'}[name])

    def children(self, node):
        if node is self.table:
            self.table_reads += 1
            if self.on_table_read:
                self.on_table_read(self)
            return list(self.rows)
        return node.get('children', [])

    def geometry(self, node):
        height = max(200, sum(row['height'] for row in self.rows))
        table_y = 0 if self.position == 0 else 300 - height
        if self.bad_geometry:
            table_y = 50
        if node is self.area:
            return [0, 0, 600, 300]
        if node is self.table:
            return [0, table_y, 600, height]
        row_y = table_y
        for row in self.rows:
            if node is row:
                return [0, row_y, 600, row['height']]
            row_y += row['height']
        return [0, 0, 600, 90]

    def set_scroll(self, node, position):
        assert node is self.bar
        self.scrolls.append(position)
        self.position = position
        if self.on_scroll:
            self.on_scroll(self, position)
        return self.scroll_status

    def close(self):
        self.closed = True


class CaptureTests(unittest.TestCase):
    def run_capture(self, ax, *, start=None, end=None, now=NOW, conversation='测试会话',
                    timezone_name='UTC', confirmed_chat=True, progress=None, **kwargs):
        return capture._capture_chat(
            conversation,
            start if start is not None else datetime(2026, 11, 19, tzinfo=UTC),
            end if end is not None else datetime(2026, 11, 20, tzinfo=UTC),
            timezone_name, confirmed_chat=confirmed_chat, progress=progress,
            ax_factory=lambda: ax, clock=lambda: now, monotonic=lambda: 0,
            sleep=lambda seconds: None, **kwargs)

    def assert_safe_failure(self, ax, **kwargs):
        with self.assertRaises(capture.CaptureError) as error:
            self.run_capture(ax, **kwargs)
        self.assertNotIn('SECRET', str(error.exception))
        self.assertEqual(ax.body_reads, [])
        return str(error.exception)

    def test_public_signature_and_lazy_factory(self):
        ax = FakeAX()
        with patch.object(capture, '_NativeAX', return_value=ax), \
             patch.object(capture.time, 'sleep'), \
             patch.object(capture, '_capture_chat', return_value={'ok': True}) as internal:
            result = capture.capture_chat('测试会话', NOW - timedelta(days=1), NOW,
                                          'UTC', confirmed_chat=True)
        self.assertEqual(result, {'ok': True})
        self.assertTrue(callable(internal.call_args.kwargs['clock']))
        self.assertIs(internal.call_args.kwargs['ax_factory'].return_value, ax)

    def test_success_schema_and_snapshot_local_identifiers(self):
        ax = FakeAX()
        progress = []
        result = self.run_capture(ax, progress=progress.append)
        self.assertEqual(result['reading_mode'], 'message-text')
        self.assertEqual(result['conversation'], '测试会话')
        self.assertEqual(result['report_context'], 'conversation')
        self.assertEqual(result['timezone'], 'UTC')
        self.assertEqual(result['messages'][0]['id'], 'ui-row-3')
        self.assertEqual(result['messages'][0]['table_row'], 3)
        self.assertEqual(result['messages'][0]['display_text'], ['区间消息'])
        self.assertFalse(result['messages'][0]['timestamp_is_exact'])
        self.assertEqual(result['messages'][0]['display_date'],
                         {'label': 'Nov 19, 2026 09:00',
                          'resolved_local_minute': '2026-11-19T09:00:00+00:00'})
        self.assertTrue(result['coverage']['start_covered'])
        self.assertTrue(result['coverage']['end_uses_snapshot_tail'])
        self.assertFalse(result['coverage']['database_completeness_proven'])
        self.assertTrue(any('同名' in warning for warning in result['capture_warnings']))
        self.assertTrue(any('近似' in warning for warning in result['capture_warnings']))
        self.assertNotIn('区间消息', ''.join(progress))
        self.assertTrue(ax.closed)
        self.assertTrue(all(attribute == 'AXTitle' for _, attribute in ax.body_reads))

    def test_validation_precedes_all_ax_and_factory_calls(self):
        valid_start, valid_end = NOW - timedelta(days=1), NOW
        cases = [
            {'start': valid_start.replace(tzinfo=None)},
            {'end': valid_end.replace(tzinfo=None)}, {'start': 'not a datetime'},
            {'start': valid_end}, {'start': valid_end + timedelta(seconds=1)},
            {'start': valid_end - timedelta(days=366, seconds=1)},
            {'end': NOW + timedelta(minutes=3)}, {'timezone_name': 'Invalid/SECRET'},
            {'conversation': ''}, {'confirmed_chat': False}, {'confirmed_chat': 1},
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                args = dict(conversation='测试会话', start=valid_start, end=valid_end,
                            timezone_name='UTC', confirmed_chat=True)
                args.update(changes)
                factory = Mock(side_effect=AssertionError('factory must not run'))
                with self.assertRaises(capture.CaptureError) as error:
                    capture._capture_chat(**args, ax_factory=factory, clock=lambda: NOW,
                                          monotonic=lambda: 0, sleep=lambda _: None)
                factory.assert_not_called()
                self.assertNotIn('SECRET', str(error.exception))

    def test_range_is_absolute_hours_across_dst(self):
        zone = ZoneInfo('America/Los_Angeles')
        end = NOW.astimezone(zone)
        # Use UTC arithmetic to define precisely 366*24 hours.
        start = (NOW - timedelta(hours=366 * 24)).astimezone(zone)
        factory = Mock(return_value=FakeAX(trusted=False))
        with self.assertRaisesRegex(capture.CaptureError, '辅助功能'):
            capture._capture_chat('测试会话', start, end, zone.key, confirmed_chat=True,
                                  ax_factory=factory, clock=lambda: NOW,
                                  monotonic=lambda: 0, sleep=lambda _: None)
        factory.assert_called_once()

    def test_historical_window_does_not_rebase_today_on_selected_end(self):
        zone = ZoneInfo('America/Los_Angeles')
        now = datetime(2026, 11, 30, 12, tzinfo=zone)
        ax = FakeAX([date('Nov 18, 2026 09:00'), message('older'),
                     date('Nov 19, 2026 09:00'), message('historical'),
                     date('Yesterday 09:00'), message('not historical'),
                     date('Today 09:00'), message('not historical either')])
        result = self.run_capture(ax, now=now, timezone_name=zone.key,
                                  start=datetime(2026, 11, 19, tzinfo=zone),
                                  end=datetime(2026, 11, 20, tzinfo=zone))
        self.assertEqual([row['display_text'] for row in result['messages']], [['historical']])
        self.assertEqual(result['coverage']['newest_loaded_separator']['resolved_local_minute'],
                         '2026-11-30T09:00:00-08:00')
        self.assertEqual([node.get('title') for node, _ in ax.body_reads if node.get('title')],
                         ['historical'])

    def test_date_formats_and_relative_labels(self):
        zone = ZoneInfo('America/Los_Angeles')
        now = datetime(2026, 11, 30, 12, tzinfo=zone)
        for label in ('2026-11-19 09:32', '2026/11/19 09:32', '11/19/2026 09:32',
                      '11/19/26 09:32', 'Nov 19, 2026 09:32', 'November 19, 2026 09:32'):
            with self.subTest(label=label):
                self.assertEqual(capture._parse_date_label(label, now).day, 19)
        self.assertEqual(capture._parse_date_label('Yesterday 09:00', now).day, 29)
        self.assertEqual(capture._parse_date_label('Sunday 09:00', now).day, 29)
        self.assertEqual(capture._parse_date_label('09:00', now).day, 30)

    def test_exact_header_mismatch_never_reads_body_or_scrolls(self):
        for header in ('测试会话 (12)', '测试会话 ', '测试会', 'SECRET-other-chat'):
            with self.subTest(header=header):
                ax = FakeAX(header=header)
                self.assert_safe_failure(ax)
                self.assertEqual(ax.scrolls, [])

    def test_unconfirmed_same_name_is_rejected(self):
        ax = FakeAX()
        self.assert_safe_failure(ax, confirmed_chat=False)
        self.assertEqual(ax.reads, [])
        self.assertEqual(ax.scrolls, [])

    def test_file_transfer_aliases(self):
        for requested in ('File Transfer', 'File Transfer Assistant', '文件传输助手'):
            for actual in ('File Transfer', 'File Transfer Assistant', '文件传输助手'):
                with self.subTest(requested=requested, actual=actual):
                    result = self.run_capture(FakeAX(header=actual), conversation=requested)
                    self.assertEqual(result['conversation'], requested)

    def test_permissions_and_unique_process_window_required(self):
        cases = [FakeAX(trusted=False)]
        for pids in ([], [1, 2]):
            ax = FakeAX()
            ax.pids = pids
            cases.append(ax)
        for windows in ([], [{}, {}]):
            ax = FakeAX()
            ax.windows = windows
            cases.append(ax)
        for ax in cases:
            with self.subTest(permission=ax.permission, pids=ax.pids, windows=len(ax.windows)):
                self.assert_safe_failure(ax)
                self.assertEqual(ax.scrolls, [])
                self.assertTrue(ax.closed)

    def test_permission_failure_does_not_look_up_process(self):
        ax = FakeAX(trusted=False)
        ax.processes = Mock(side_effect=AssertionError('no lookup'))
        self.assert_safe_failure(ax)
        ax.processes.assert_not_called()

    def test_only_interval_titles_with_absolute_offset_half_open_filter(self):
        ax = FakeAX([date('Nov 18, 2026 23:59'), message('before'),
                     date('Nov 19, 2026 00:00'), message('at start'),
                     date('Nov 19, 2026 23:59'), message('inside'),
                     date('Nov 20, 2026 00:00'), message('at end')])
        # Same instants expressed in a non-UI offset.
        offset = timezone(timedelta(hours=8))
        result = self.run_capture(ax, start=datetime(2026, 11, 19, 8, tzinfo=offset),
                                  end=datetime(2026, 11, 20, 8, tzinfo=offset))
        self.assertEqual([row['display_text'] for row in result['messages']], [['at start'], ['inside']])
        titles = [node.get('title') for node, _ in ax.body_reads]
        self.assertNotIn('before', titles)
        self.assertNotIn('at end', titles)

    def test_sender_media_titles_repetitions_preserved_and_no_web_content(self):
        media = message('[图片]', sender='对方')
        media['children'][-1]['role'] = 'AXImage'
        media['children'][-1]['children'] = [{'role': 'AXStaticText', 'title': 'IMAGE_SECRET', 'body': True}]
        web = message('网页占位', role='AXWebArea')
        web['children'][-1]['children'] = [{'role': 'AXStaticText', 'title': 'WEB_SECRET', 'body': True}]
        duplicate = message('重复', sender='对方')
        duplicate['children'].append({'role': 'AXStaticText', 'title': '重复', 'body': True})
        ax = FakeAX([date('Nov 18, 2026 09:00'), date('Nov 19, 2026 09:00'),
                     media, message('[文件]'), web, duplicate, message('重复', sender='对方')])
        result = self.run_capture(ax)
        self.assertEqual([row['display_text'] for row in result['messages']],
                         [['对方', '[图片]'], ['[文件]'], ['网页占位'], ['对方', '重复', '重复'], ['对方', '重复']])
        self.assertEqual(len({row['id'] for row in result['messages']}), 5)
        self.assertFalse(any('SECRET' in (node.get('title') or '') for node, _ in ax.body_reads))
        self.assertTrue(all(name == 'AXTitle' for _, name in ax.body_reads))

    def test_editable_subtrees_are_not_read(self):
        draft = message('DRAFT_SECRET', role='AXTextArea')
        draft['children'][-1]['children'] = [{'role': 'AXStaticText', 'title': 'CHILD_SECRET', 'body': True}]
        ax = FakeAX([date('Nov 18, 2026 09:00'), date('Nov 19, 2026 09:00'), draft])
        result = self.run_capture(ax)
        self.assertEqual(result['messages'][0]['display_text'], [])
        self.assertFalse(any(node.get('title') for node, _ in ax.body_reads))

    def test_undated_leading_is_unread_and_excluded_only_before_earlier_boundary(self):
        ax = FakeAX([message('UNDATED_SECRET'), date('Nov 18, 2026 09:00'), message('old'),
                     date('Nov 19, 2026 09:00'), message('included')])
        result = self.run_capture(ax)
        self.assertEqual(result['skipped_undated_leading_rows'], 1)
        self.assertEqual([row['display_text'] for row in result['messages']], [['included']])
        self.assertTrue(any('缺少日期' in warning for warning in result['capture_warnings']))
        self.assertNotIn('UNDATED_SECRET', [node.get('title') for node, _ in ax.body_reads])

    def test_undated_leading_does_not_prevent_safe_metadata_history_loading(self):
        ax = FakeAX([message('UNDATED_SECRET'), date('Nov 29, 2026 09:00'), message('newest')])
        def load(fake, position):
            if position == 0:
                fake.rows = [date('Nov 18, 2026 09:00'), message('old')] + fake.rows
        ax.on_scroll = load
        result = self.run_capture(ax, end=NOW)
        self.assertEqual(result['coverage']['history_top_scrolls'], 1)
        self.assertEqual(result['skipped_undated_leading_rows'], 0)
        self.assertEqual([row['display_text'] for row in result['messages']], [['newest']])
        self.assertNotIn('UNDATED_SECRET', [node.get('title') for node, _ in ax.body_reads])

    def test_undated_leading_at_exact_start_boundary_is_not_assumed_outside(self):
        ax = FakeAX([message('UNDATED_SECRET'), date('Nov 19, 2026 00:00'), message('unknown boundary')])
        self.assertIn('尚未覆盖', self.assert_safe_failure(ax))
        self.assertEqual(ax.scrolls, [1, 0, 1])

    def test_bounded_history_loading_then_one_final_snapshot(self):
        ax = FakeAX([date('Nov 29, 2026 09:00'), message('newest')])
        tops = 0
        body_counts_at_scroll = []

        def load(fake, position):
            nonlocal tops
            body_counts_at_scroll.append(len(fake.body_reads))
            if position == 0:
                tops += 1
                day = 28 if tops == 1 else 26
                fake.rows = [date(f'Nov {day}, 2026 09:00'), message(f'day {day}')] + fake.rows
        ax.on_scroll = load
        result = self.run_capture(ax, start=datetime(2026, 11, 27, tzinfo=UTC), end=NOW)
        self.assertEqual(ax.scrolls, [1, 0, 0, 1])
        self.assertEqual(body_counts_at_scroll, [0, 0, 0, 0])
        self.assertEqual(result['coverage']['history_top_scrolls'], 2)
        self.assertEqual([row['display_text'] for row in result['messages']], [['day 28'], ['newest']])
        self.assertEqual([row['id'] for row in result['messages']], ['ui-row-3', 'ui-row-5'])

    def test_top_stagnation_is_incomplete_not_history_beginning(self):
        ax = FakeAX([date('Nov 29, 2026 09:00'), message('not enough')])
        error = self.assert_safe_failure(ax)
        self.assertIn('尚未覆盖', error)
        self.assertEqual(ax.scrolls, [1, 0, 1])  # last action is safe restoration

    def test_growing_count_without_older_date_is_not_coverage(self):
        ax = FakeAX([date('Nov 29, 2026 09:00'), message('not enough')])
        ax.on_scroll = lambda fake, position: fake.rows.append(message('another')) if position == 0 else None
        self.assertIn('尚未覆盖', self.assert_safe_failure(ax))

    def test_history_round_bound_without_body_reads(self):
        ax = FakeAX([date('Nov 29, 2026 09:00'), message('not enough')])
        day = 29
        def load(fake, position):
            nonlocal day
            if position == 0:
                day -= 1
                fake.rows = [date(f'Nov {day}, 2026 09:00'), message('older')] + fake.rows
        ax.on_scroll = load
        with patch.object(capture, '_MAX_TOP_SCROLLS', 2):
            self.assertIn('安全轮数', self.assert_safe_failure(ax))
        self.assertEqual(ax.scrolls.count(0), 2)

    def test_bottom_virtualization_losing_start_refuses_merge(self):
        tail = [date('Nov 29, 2026 09:00'), message('newest')]
        ax = FakeAX(list(tail))
        def virtualize(fake, position):
            fake.rows = ([date('Nov 18, 2026 09:00'), message('old')] + tail
                         if position == 0 else list(tail))
        ax.on_scroll = virtualize
        self.assertIn('尚未覆盖', self.assert_safe_failure(ax))

    def test_continuously_changing_metadata_stops_before_body(self):
        ax = FakeAX()
        def change(fake):
            fake.rows[0]['title'] = ('Nov 18, 2026 08:00' if fake.table_reads % 2 else 'Nov 18, 2026 09:00')
        ax.on_table_read = change
        self.assertIn('仍在变化', self.assert_safe_failure(ax))
        self.assertEqual(ax.scrolls[-1], 1)

    def test_async_scroll_position_drift_cannot_claim_bottom_coverage(self):
        ax = FakeAX([date('Nov 18, 2026 09:00'), message('old'),
                     date('Nov 19, 2026 09:00'), message('first'), message('second')])
        ax.on_table_read = lambda fake: setattr(fake, 'position', 0)
        self.assertIn('仍在变化', self.assert_safe_failure(ax))

    def test_post_body_row_count_geometry_and_date_changes_discard_snapshot(self):
        mutations = [lambda fake: fake.rows.append(message('new row')),
                     lambda fake: fake.rows[-1].update(height=95),
                     lambda fake: fake.rows[0].update(title='Nov 18, 2026 07:00')]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                ax = FakeAX()
                done = False
                def change(fake):
                    nonlocal done
                    if not done:
                        done = True
                        mutate(fake)
                ax.on_body_read = change
                with self.assertRaisesRegex(capture.CaptureError, '仍在变化'):
                    self.run_capture(ax)
                self.assertTrue(ax.closed)
                self.assertEqual(ax.scrolls[-1], 1)

    def test_window_or_chat_switch_never_scrolls_the_other_chat(self):
        for kind in ('window', 'chat', 'permission'):
            with self.subTest(kind=kind):
                ax = FakeAX()
                def switch(fake):
                    if kind == 'window':
                        fake.windows = [{'role': 'AXWindow'}]
                    elif kind == 'chat':
                        fake.header['value'] = 'SECRET-other-chat'
                    else:
                        fake.permission = False
                ax.on_body_read = switch
                with self.assertRaises(capture.CaptureError) as error:
                    self.run_capture(ax)
                self.assertNotIn('SECRET', str(error.exception))
                self.assertEqual(ax.scrolls, [1, 1])
                self.assertTrue(ax.closed)

    def test_window_switch_immediately_after_scroll_reads_no_body(self):
        ax = FakeAX()
        ax.on_scroll = lambda fake, position: setattr(fake, 'windows', [{}])
        self.assert_safe_failure(ax)
        self.assertEqual(ax.scrolls, [1])

    def test_unrecognized_missing_and_nonmonotonic_dates_stop(self):
        for rows in ([date('UNRECOGNIZED_SECRET'), message('must not read')],
                     [message('UNDATED_SECRET')],
                     [date('Nov 19, 2026 09:00'), message('first'), date('Nov 18, 2026 09:00')]):
            with self.subTest(rows=rows):
                self.assert_safe_failure(FakeAX(rows))

    def test_dst_fold_and_gap_stop_without_body_reads(self):
        zone = ZoneInfo('America/Los_Angeles')
        for label in ('Nov 01, 2026 01:30', 'Mar 08, 2026 02:30'):
            with self.subTest(label=label):
                ax = FakeAX([date(label), message('must not read')])
                error = self.assert_safe_failure(ax, timezone_name=zone.key,
                                                start=datetime(2026, 3, 1, tzinfo=UTC))
                self.assertIn('夏令时', error)

    def test_minus_25204_uses_one_geometric_postcondition_without_retry(self):
        ax = FakeAX()
        ax.scroll_status = -25204
        result = self.run_capture(ax)
        self.assertEqual(len(result['messages']), 1)
        self.assertEqual(ax.scrolls, [1, 1])
        # Geometry failure stops; only the distinct best-effort bottom restore
        # may run once, never another retry of a rejected top action.
        ax = FakeAX([date('Nov 29, 2026 09:00'), message('not enough')])
        def break_top(fake, position):
            fake.bad_geometry = position == 0
        ax.on_scroll = break_top
        ax.scroll_status = -25204
        self.assert_safe_failure(ax)
        self.assertEqual(ax.scrolls, [1, 0, 1])

    def test_unverified_or_rejected_bottom_setter_is_never_blindly_retried(self):
        for status, bad_geometry in ((-25204, True), (-25205, False), (0, True)):
            with self.subTest(status=status, bad_geometry=bad_geometry):
                ax = FakeAX()
                ax.scroll_status = status
                ax.bad_geometry = bad_geometry
                self.assert_safe_failure(ax)
                self.assertEqual(ax.scrolls, [1])

    def test_guard_detects_switch_during_metadata_before_any_body_read(self):
        ax = FakeAX()
        def switch(fake):
            fake.header['value'] = 'SECRET-other-chat'
        ax.on_table_read = switch
        self.assert_safe_failure(ax)
        self.assertEqual(ax.scrolls, [1])

    def test_unknown_body_depth_is_bounded(self):
        nested = {'role': 'AXStaticText', 'title': 'synthetic leaf', 'body': True}
        for _ in range(capture._MAX_DEPTH + 2):
            nested = {'role': 'AXGroup', 'children': [nested], 'body': True}
        ax = FakeAX([date('Nov 18, 2026 09:00'), date('Nov 19, 2026 09:00'),
                     {'role': 'AXRow', 'height': 90, 'children': [nested], 'body': True}])
        with self.assertRaisesRegex(capture.CaptureError, '界面结构'):
            self.run_capture(ax)
        self.assertFalse(any(node.get('title') == 'synthetic leaf' for node, _ in ax.body_reads))

    def test_unsafe_underlying_exceptions_and_callback_errors_are_sanitized(self):
        ax = FakeAX()
        ax.text = Mock(side_effect=RuntimeError('RAW_AX_SECRET'))
        self.assert_safe_failure(ax)
        ax = FakeAX()
        self.assert_safe_failure(ax, progress=Mock(side_effect=RuntimeError('CALLBACK_SECRET')))
        self.assertNotIn('SECRET', str(capture.CaptureError('SECRET')))

    def test_guard_failure_during_raw_ax_exception_suppresses_unsafe_traceback(self):
        ax = FakeAX()
        original = ax.text
        def raise_while_switching(node, name):
            if node.get('body') and name == 'AXTitle':
                ax.header['value'] = 'SWITCH_SECRET'
                raise RuntimeError('RAW_AX_SECRET')
            return original(node, name)
        ax.text = raise_while_switching
        try:
            self.run_capture(ax)
        except capture.CaptureError as error:
            self.assertNotIn('SECRET', ''.join(traceback.format_exception(error)))
        else:
            self.fail('expected a safe failure')

    def test_native_process_cache_and_liveness_use_mocked_system_calls_only(self):
        native = object.__new__(capture._NativeAX)
        native._process_cache = []
        native._process_cache_until = float('-inf')
        responses = [SimpleNamespace(returncode=0, stdout='123\n'),
                     SimpleNamespace(returncode=0, stdout='123\n456\n')]
        with patch.object(capture.subprocess, 'run', side_effect=responses) as run, \
             patch.object(capture.os, 'kill') as alive, \
             patch.object(capture.time, 'monotonic', side_effect=[0, 0.1, 0.6]):
            self.assertEqual(native.processes(), [123])
            self.assertEqual(native.processes(), [123])
            self.assertEqual(native.processes(), [123, 456])
        self.assertEqual(run.call_count, 2)
        alive.assert_called_once_with(123, 0)

    def test_native_cached_pid_liveness_failure_is_not_ignored(self):
        native = object.__new__(capture._NativeAX)
        native._process_cache = [123]
        native._process_cache_until = 1.0
        with patch.object(capture.subprocess, 'run') as run, \
             patch.object(capture.os, 'kill', side_effect=ProcessLookupError), \
             patch.object(capture.time, 'monotonic', return_value=0.1):
            self.assertEqual(native.processes(), [])
        run.assert_not_called()
        self.assertEqual(native._process_cache, [])

    def test_native_guard_scope_releases_temporaries_but_pins_names_and_identity(self):
        native = object.__new__(capture._NativeAX)
        native._app, native._window = 1, 2
        releases = []
        native.bridge = SimpleNamespace(refs=[], names={},
                                        cf=SimpleNamespace(CFRelease=releases.append))
        with native._guard_scope():
            native.bridge.refs.extend([1, 2, 4])
            inner = len(native.bridge.refs)
            native.bridge.names['AXValue'] = 3
            native.bridge.refs.append(3)
            native._release_since(inner)
            native.bridge.refs.extend([2, 3, 5])
        self.assertEqual(native.bridge.refs, [1, 2, 3])
        self.assertCountEqual(releases, [4, 2, 3, 5])
        with native._guard_scope():
            native.bridge.refs.extend([1, 2, 3, 6])
        self.assertEqual(native.bridge.refs, [1, 2, 3])
        self.assertCountEqual(releases, [4, 2, 3, 5, 1, 2, 3, 6])

    def test_deadline_is_bounded_without_sleeping_in_tests(self):
        ticks = iter([0, 0, 61])
        ax = FakeAX()
        with self.assertRaisesRegex(capture.CaptureError, '安全轮数'):
            capture._capture_chat('测试会话', NOW - timedelta(days=1), NOW, 'UTC',
                                  confirmed_chat=True, ax_factory=lambda: ax,
                                  clock=lambda: NOW, monotonic=lambda: next(ticks, 61),
                                  sleep=lambda _: None)
        self.assertEqual(ax.body_reads, [])
        self.assertTrue(ax.closed)


if __name__ == '__main__':
    unittest.main()
