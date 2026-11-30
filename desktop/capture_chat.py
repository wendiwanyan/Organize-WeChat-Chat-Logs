"""Fail-closed, user-selected WeChat 3.8.8 Accessibility capture.

Only this module's native adapter touches AX, and only when capture_chat is
called. Importing it performs no UI/process operations. No chat selection,
keystrokes, attachments, database access, or permission prompts are supported.
The private _capture_chat entry point accepts a synthetic AX adapter, wall clock,
monotonic clock, and sleeper for tests. The public interface uses real clocks.

AX date separators are *approximate group labels*, never message timestamps.
The native adapter has no verified history-beginning marker: an unchanged row
count or an immovable top is NOT proof that all history has loaded.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import time
from zoneinfo import ZoneInfo

HEADER = [12, 4, 1]
TABLE = [12, 4, 0, 0]
SCROLLBAR = [12, 4, 0, 1]
AREA = [12, 4, 0]
_FILE_HELPER = frozenset({'File Transfer', 'File Transfer Assistant', '文件传输助手'})
_EDITABLE = frozenset({'AXTextField', 'AXTextArea', 'AXSearchField', 'AXComboBox'})
# Preserve the exposed title/placeholder, but never enter media or web content.
_OPAQUE_MEDIA = frozenset({'AXImage', 'AXWebArea', 'AXLink', 'AXDocument',
                           'AXPDF', 'AXMovie', 'AXVideo', 'AXAudio'})
_MAX_ROWS = 10000
_MAX_NODES = 60000
_MAX_DEPTH = 7
_MAX_TOP_SCROLLS = 12
_MAX_STABLE_READS = 7
_STABLE_READS = 3
_SETTLE_SECONDS = 0.2
_MAX_SECONDS = 60.0
_FUTURE_TOLERANCE = timedelta(minutes=2)
_PROCESS_CACHE_SECONDS = 0.5

_GENERIC = '采集未完成，已安全停止。请核对微信界面后重试。'
_INVALID = '请选择有效会话、带时区的起止时间及有效时区。'
_RANGE = '时间范围须起点早于终点，且不超过三百六十六天。'
_FUTURE = '结束时间不能晚于当前真实时间。'
_CONFIRM = '请先在微信手动打开目标会话，并确认同名对象后再采集。'
_PERMISSION = '未获得辅助功能权限，已停止采集；不会自动申请权限。'
_PROCESS = '无法确认唯一微信进程，已停止采集。'
_GUARD = '微信窗口或会话核对失败，已停止采集；请手动打开并确认目标会话。'
_LAYOUT = '微信界面结构无法安全识别，已停止采集。'
_DATE = '日期分隔符缺失或无法安全识别，已停止采集。'
_DST = '界面日期存在夏令时歧义或无效本地时间，已停止采集；请缩短或调整范围。'
_UNSTABLE = '消息列表仍在变化，已丢弃本次快照；请等待微信加载稳定后重试。'
_INCOMPLETE = '当前界面尚未覆盖所需起点；请缩短范围或在微信手动加载历史后重试。'
_SCROLL = '无法核实消息窗滚动结果，已停止采集；请在微信手动加载后重试。'
_LIMIT = '采集达到安全轮数或时限；请缩短范围或在微信手动加载后重试。'
_SAFE_ERRORS = frozenset({_GENERIC, _INVALID, _RANGE, _FUTURE, _CONFIRM,
                          _PERMISSION, _PROCESS, _GUARD, _LAYOUT, _DATE,
                          _DST, _UNSTABLE, _INCOMPLETE, _SCROLL, _LIMIT})


class CaptureError(RuntimeError):
    """Only allow fixed safe Chinese diagnostics, including adapter failures."""

    def __init__(self, message=_GENERIC):
        super().__init__(message if type(message) is str and message in _SAFE_ERRORS else _GENERIC)


class _NativeAX:
    """Small standard-library adapter around the existing, read-only AX bridge.

    AXFocusedWindow is a singular OS attribute. We also enumerate AXWindows and
    reject another window explicitly claiming focus. CFEqual is required:
    separately retained AXUIElement references need not share pointer identity.
    """

    def __init__(self):
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'wechat_ui_probe.py'
        spec = importlib.util.spec_from_file_location('_chat_capture_ax_bridge', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.bridge = module.AX()
        import ctypes as C
        self.C = C
        self.bridge.cf.CFEqual.argtypes = [C.c_void_p, C.c_void_p]
        self.bridge.cf.CFEqual.restype = C.c_bool
        self.bridge.cf.CFBooleanGetValue.argtypes = [C.c_void_p]
        self.bridge.cf.CFBooleanGetValue.restype = C.c_bool
        self.bridge.cf.CFBooleanGetTypeID.restype = C.c_ulong
        self._app = None
        self._pid = None
        self._window = None
        self._process_cache = []
        self._process_cache_until = float('-inf')

    def _release_since(self, marker):
        # Preserve cached attribute-name strings and the pinned app/window once,
        # releasing duplicate retains and all other temporary AX/CF objects.
        bridge = self.bridge
        keep = set(bridge.names.values()) | {self._app, self._window}
        owned = set(bridge.refs[:marker])
        temporary = bridge.refs[marker:]
        del bridge.refs[marker:]
        for ref in temporary:
            if ref in keep and ref not in owned:
                bridge.refs.append(ref)
                owned.add(ref)
            else:
                bridge.cf.CFRelease(ref)

    @contextmanager
    def _guard_scope(self):
        marker = len(self.bridge.refs)
        try:
            yield
        finally:
            self._release_since(marker)

    def close(self):
        self.bridge.close()

    def trusted(self):
        return bool(self.bridge.ax.AXIsProcessTrusted())

    def processes(self):
        # Exact enumeration on entry, then at most a half-second cache. A cheap
        # signal-0 liveness check still runs on every cache hit; no signal is sent.
        # Window identity and the exact header are never cached.
        now = time.monotonic()
        if now < self._process_cache_until and len(self._process_cache) == 1:
            try:
                os.kill(self._process_cache[0], 0)
            except OSError:
                self._process_cache = []
                self._process_cache_until = float('-inf')
                return []
            return list(self._process_cache)
        result = subprocess.run(['/usr/bin/pgrep', '-x', 'WeChat'], capture_output=True,
                                text=True, timeout=2, check=False)
        lines = result.stdout.splitlines()
        if (result.returncode != 0 or not lines
                or any(not re.fullmatch(r'[1-9][0-9]*', line) for line in lines)):
            self._process_cache = []
        else:
            self._process_cache = [int(line) for line in lines]
        self._process_cache_until = now + _PROCESS_CACHE_SECONDS
        return list(self._process_cache)

    def _array(self, node, name):
        bridge = self.bridge
        array = bridge.attr(node, name)
        if not array or bridge.cf.CFGetTypeID(array) != bridge.cf.CFArrayGetTypeID():
            return []
        return [bridge.cf.CFArrayGetValueAtIndex(array, i)
                for i in range(bridge.cf.CFArrayGetCount(array))]

    def focused_windows(self, pid):
        bridge = self.bridge
        if self._pid != pid:
            self._app = bridge.ax.AXUIElementCreateApplication(pid)
            if not self._app:
                return []
            bridge.refs.append(self._app)
            self._pid = pid
        focused = bridge.attr(self._app, 'AXFocusedWindow')
        windows = self._array(self._app, 'AXWindows')
        if not focused or sum(self.same(focused, w) for w in windows) != 1:
            return []
        for window in windows:
            flag = bridge.attr(window, 'AXFocused')
            if (not self.same(window, focused) and flag
                    and bridge.cf.CFGetTypeID(flag) == bridge.cf.CFBooleanGetTypeID()
                    and bridge.cf.CFBooleanGetValue(flag)):
                return []
        if self._window is None:
            self._window = focused
        # Keep the first focused-window reference alive; expose a changed
        # window only long enough for Session.guard to reject it.
        return [self._window if self.same(self._window, focused) else focused]

    def same(self, first, second):
        return bool(self.bridge.cf.CFEqual(first, second))

    def text(self, node, attribute):
        marker = len(self.bridge.refs)
        try:
            return self.bridge.text(node, attribute)
        finally:
            self._release_since(marker)

    def children(self, node):
        # Outside a guard scope, retain arrays owning returned child references
        # until close(), so final snapshot row references remain valid.
        return self.bridge.children(node)

    def geometry(self, node):
        marker = len(self.bridge.refs)
        try:
            return self.bridge.geometry(node)
        finally:
            self._release_since(marker)

    def set_scroll(self, node, value):
        C, bridge = self.C, self.bridge
        name = bridge.cf.CFStringCreateWithCString(None, b'AXValue', 0x08000100)
        bridge.refs.append(name)
        bridge.ax.AXUIElementIsAttributeSettable.argtypes = [C.c_void_p, C.c_void_p, C.POINTER(C.c_bool)]
        bridge.ax.AXUIElementIsAttributeSettable.restype = C.c_int
        settable = C.c_bool()
        if bridge.ax.AXUIElementIsAttributeSettable(node, name, C.byref(settable)) or not settable.value:
            raise CaptureError(_SCROLL)
        bridge.cf.CFNumberCreate.argtypes = [C.c_void_p, C.c_int, C.c_void_p]
        bridge.cf.CFNumberCreate.restype = C.c_void_p
        position = C.c_double(value)
        number = bridge.cf.CFNumberCreate(None, 6, C.byref(position))
        if not number:
            raise CaptureError(_SCROLL)
        bridge.refs.append(number)
        bridge.ax.AXUIElementSetAttributeValue.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p]
        bridge.ax.AXUIElementSetAttributeValue.restype = C.c_int
        return bridge.ax.AXUIElementSetAttributeValue(node, name, number)


def _resolve(ax, window, path):
    for index in path:
        window = ax.children(window)[index]
    return window


class _Session:
    def __init__(self, ax, conversation, monotonic, sleep):
        self.ax = ax
        self.conversation = conversation
        self.monotonic = monotonic
        self.sleep = sleep
        self.deadline = monotonic() + _MAX_SECONDS
        self.pid = None
        self.window = None
        self.initial_header = None
        self.nodes = 0
        self.last_scroll = None
        self.last_scroll_verified = False
        self.guard()

    def check_time(self):
        if self.monotonic() >= self.deadline:
            raise CaptureError(_LIMIT)

    def guard(self):
        self.check_time()
        scope = getattr(self.ax, '_guard_scope', None)
        with (scope() if scope is not None else nullcontext()):
            self._guard_identity()

    def _guard_identity(self):
        if not self.ax.trusted():
            raise CaptureError(_PERMISSION)
        processes = self.ax.processes()
        if len(processes) != 1 or (self.pid is not None and processes[0] != self.pid):
            raise CaptureError(_PROCESS)
        self.pid = processes[0]
        windows = self.ax.focused_windows(self.pid)
        if len(windows) != 1 or (self.window is not None and not self.ax.same(self.window, windows[0])):
            raise CaptureError(_GUARD)
        window = windows[0]
        header = self.ax.text(_resolve(self.ax, window, HEADER), 'AXValue')
        matches = (header in _FILE_HELPER if self.conversation in _FILE_HELPER
                   else header == self.conversation)
        if not matches or (self.initial_header is not None and header != self.initial_header):
            raise CaptureError(_GUARD)
        self.window = window
        self.initial_header = header

    def read(self, method, *args):
        # Guard even on failed AX calls; the outer boundary sanitizes exceptions.
        self.guard()
        try:
            return getattr(self.ax, method)(*args)
        finally:
            self.guard()

    def resolve(self, path):
        node = self.window
        for index in path:
            node = self.read('children', node)[index]
        return node

    def pause(self):
        self.check_time()
        self.sleep(_SETTLE_SECONDS)
        self.guard()


def _titles(session, node, depth=0):
    if depth > _MAX_DEPTH:
        raise CaptureError(_LAYOUT)
    session.nodes += 1
    if session.nodes > _MAX_NODES:
        raise CaptureError(_LIMIT)
    role = session.read('text', node, 'AXRole')
    if role in _EDITABLE:
        return []
    # No deduplication: repeated titles, sender labels, and repeated messages are
    # evidence, not duplicates to guess away. Never inspect Value/Description.
    title = session.read('text', node, 'AXTitle')
    if title is not None and not isinstance(title, str):
        raise CaptureError(_LAYOUT)
    result = [title] if title else []
    if role in _OPAQUE_MEDIA:
        return result
    for child in session.read('children', node):
        result.extend(_titles(session, child, depth + 1))
    return result


_WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July',
           'August', 'September', 'October', 'November', 'December')


def _parse_date_label(label, captured_at):
    """Resolve relative labels against *capture wall clock*, rejecting DST folds."""
    relative = re.fullmatch(r'(?:(Today|Yesterday|' + '|'.join(_WEEKDAYS)
                            + r'|今天|昨天|星期[一二三四五六日天]|周[一二三四五六日天])\s+)?(\d{1,2}):(\d{2})', label)
    try:
        if relative:
            day, hour, minute = relative.groups()
            if day in (None, 'Today', '今天'):
                offset = 0
            elif day in ('Yesterday', '昨天'):
                offset = 1
            else:
                weekday = (_WEEKDAYS.index(day) if day in _WEEKDAYS
                           else '一二三四五六日天'.index(day[-1]))
                weekday = min(weekday, 6)
                offset = (captured_at.weekday() - weekday) % 7
            date = captured_at.date() - timedelta(days=offset)
            naive = datetime(date.year, date.month, date.day, int(hour), int(minute))
        else:
            naive = None
            # Numeric formats are those verified by the existing 3.8.8 parser.
            for pattern in ('%Y-%m-%d %H:%M', '%Y/%m/%d %H:%M', '%m/%d/%Y %H:%M',
                            '%m/%d/%y %H:%M', '%Y年%m月%d日 %H:%M'):
                try:
                    naive = datetime.strptime(label, pattern)
                    break
                except ValueError:
                    pass
            if naive is None:
                match = re.fullmatch(r'([A-Za-z]+) (\d{1,2}), (\d{4}) (\d{1,2}):(\d{2})', label)
                if not match:
                    raise CaptureError(_DATE)
                month, day, year, hour, minute = match.groups()
                names = {name: i for i, name in enumerate(_MONTHS, 1)}
                names.update({name[:3]: i for i, name in enumerate(_MONTHS, 1)})
                if month not in names:
                    raise CaptureError(_DATE)
                naive = datetime(int(year), names[month], int(day), int(hour), int(minute))
        zone = captured_at.tzinfo
        first, second = naive.replace(tzinfo=zone, fold=0), naive.replace(tzinfo=zone, fold=1)
        # Both repeated and nonexistent local minutes must fail closed.
        if (first.utcoffset() != second.utcoffset()
                or first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != naive):
            raise CaptureError(_DST)
        if first.astimezone(timezone.utc) > captured_at.astimezone(timezone.utc) + _FUTURE_TOLERANCE:
            raise CaptureError(_DATE)
        return first
    except (ValueError, OverflowError):
        raise CaptureError(_DATE) from None


@dataclass
class _Snapshot:
    rows: list
    signature: tuple
    dates: list
    eligible: list
    oldest: datetime | None
    newest: datetime | None
    undated_leading: int


def _bounds(session, node):
    bounds = session.read('geometry', node)
    if (not isinstance(bounds, (tuple, list)) or len(bounds) != 4
            or any(type(value) not in (int, float) for value in bounds)):
        raise CaptureError(_LAYOUT)
    import math
    if not all(math.isfinite(value) for value in bounds) or bounds[2] <= 0 or bounds[3] <= 0:
        raise CaptureError(_LAYOUT)
    return tuple(bounds)


def _metadata(session, captured_at, start_utc, end_utc):
    table = session.resolve(TABLE)
    if session.read('text', table, 'AXRole') != 'AXTable':
        raise CaptureError(_LAYOUT)
    table_bounds = _bounds(session, table)
    area_bounds = _bounds(session, session.resolve(AREA))
    rows = list(session.read('children', table))
    if len(rows) > _MAX_ROWS:
        raise CaptureError(_LIMIT)
    signature, dates, eligible = [], [], []
    current = None
    undated_leading = 0
    previous_bottom = None
    for index, row in enumerate(rows):
        role = session.read('text', row, 'AXRole')
        if role != 'AXRow':
            raise CaptureError(_LAYOUT)
        bounds = _bounds(session, row)
        if previous_bottom is not None and bounds[1] < previous_bottom - 2:
            raise CaptureError(_UNSTABLE)
        previous_bottom = bounds[1] + bounds[3]
        label = None
        if abs(bounds[3] - 42) < 0.1:
            labels = _titles(session, row)
            if len(labels) != 1:
                raise CaptureError(_DATE)
            label = labels[0]
            parsed = _parse_date_label(label, captured_at)
            if current is not None and parsed.astimezone(timezone.utc) < current.astimezone(timezone.utc):
                raise CaptureError(_DATE)
            current = parsed
            dates.append({'label': label, 'resolved_local_minute': parsed.isoformat()})
        elif current is None:
            # Structure only: never guess a date by reading an undated body.
            # Such leading rows may be excluded only once a strictly earlier
            # dated boundary proves they precede the requested interval.
            undated_leading += 1
        elif start_utc <= current.astimezone(timezone.utc) < end_utc:
            eligible.append((index, row, dict(dates[-1])))
        signature.append((role, bounds, label))
    session.guard()
    if not dates:
        raise CaptureError(_DATE)
    oldest = datetime.fromisoformat(dates[0]['resolved_local_minute'])
    newest = datetime.fromisoformat(dates[-1]['resolved_local_minute'])
    return _Snapshot(rows, (table_bounds, area_bounds, tuple(signature)), dates, eligible,
                     oldest, newest, undated_leading)


def _same_snapshot(session, first, second):
    return (first.signature == second.signature and len(first.rows) == len(second.rows)
            and all(session.ax.same(a, b) for a, b in zip(first.rows, second.rows)))


def _stable_metadata(session, captured_at, start, end):
    previous = None
    consecutive = 0
    # Always wait after a scroll, including its first metadata read.
    session.pause()
    for _ in range(_MAX_STABLE_READS):
        current = _metadata(session, captured_at, start, end)
        consecutive = consecutive + 1 if previous and _same_snapshot(session, previous, current) else 1
        if consecutive >= _STABLE_READS:
            return current
        previous = current
        session.pause()
    raise CaptureError(_UNSTABLE)


def _at_scroll_position(area, table, position):
    difference = table[1] - area[1] if position == 0 else table[1] + table[3] - area[1] - area[3]
    contained = (table[3] <= area[3] + 2 and table[1] >= area[1] - 2
                 and table[1] + table[3] <= area[1] + area[3] + 2)
    return abs(difference) <= 2 or contained


def _scroll(session, position):
    scrollbar = session.resolve(SCROLLBAR)
    if session.read('text', scrollbar, 'AXRole') != 'AXScrollBar':
        raise CaptureError(_LAYOUT)
    session.last_scroll = position
    session.last_scroll_verified = False
    status = session.read('set_scroll', scrollbar, position)
    if status not in (0, -25204):
        raise CaptureError(_SCROLL)
    session.pause()
    # One geometric verification, NOT a retry of the setter, including -25204.
    area = _bounds(session, session.resolve(AREA))
    table = _bounds(session, session.resolve(TABLE))
    if not _at_scroll_position(area, table, position):
        raise CaptureError(_SCROLL)
    session.last_scroll_verified = True


def _covered_start(snapshot, start):
    # There is no verified native beginning-of-history marker. In particular,
    # reaching scrollbar 0 or seeing an unchanged count is never sufficient.
    if snapshot.oldest is None:
        return False
    oldest = snapshot.oldest.astimezone(timezone.utc)
    return oldest < start if snapshot.undated_leading else oldest <= start


def _notify(progress, message):
    if progress is not None:
        progress(message)


def _capture_chat(conversation, start, end, timezone_name, *, confirmed_chat,
                  progress=None, ax_factory, clock, monotonic, sleep):
    """Injection boundary; adapters expose the small _NativeAX method protocol."""
    ax = session = None
    restore_needed = False
    try:
        if (not isinstance(conversation, str) or not conversation.strip()
                or not isinstance(start, datetime) or not isinstance(end, datetime)
                or start.utcoffset() is None or end.utcoffset() is None
                or not isinstance(timezone_name, str)):
            raise CaptureError(_INVALID)
        try:
            zone = ZoneInfo(timezone_name)
        except (ValueError, KeyError):
            raise CaptureError(_INVALID) from None
        start_utc, end_utc = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if not start_utc < end_utc or end_utc - start_utc > timedelta(hours=366 * 24):
            raise CaptureError(_RANGE)
        captured_at = clock()
        if not isinstance(captured_at, datetime) or captured_at.utcoffset() is None:
            raise CaptureError(_INVALID)
        if end_utc > captured_at.astimezone(timezone.utc) + _FUTURE_TOLERANCE:
            raise CaptureError(_FUTURE)
        captured_at = captured_at.astimezone(zone)
        if confirmed_chat is not True:
            raise CaptureError(_CONFIRM)
        _notify(progress, '正在核对辅助功能权限及目标会话。')
        ax = ax_factory()
        session = _Session(ax, conversation, monotonic, sleep)
        restore_needed = True
        _scroll(session, 1)
        snapshot = _stable_metadata(session, captured_at, start_utc, end_utc)
        top_scrolls = 0
        while not _covered_start(snapshot, start_utc):
            if top_scrolls >= _MAX_TOP_SCROLLS:
                raise CaptureError(_LIMIT)
            _notify(progress, '正在加载日期元数据，尚未读取消息正文。')
            previous = snapshot
            _scroll(session, 0)
            top_scrolls += 1
            snapshot = _stable_metadata(session, captured_at, start_utc, end_utc)
            # Older date evidence, not row count, is the required progress.
            if not _covered_start(snapshot, start_utc) and (
                    snapshot.oldest is None or previous.oldest is None
                    or snapshot.oldest.astimezone(timezone.utc) >= previous.oldest.astimezone(timezone.utc)):
                raise CaptureError(_INCOMPLETE)
        # Capture one final bottom-anchored snapshot. If WeChat virtualizes away
        # the older rows, stop rather than combining separate scroll snapshots.
        _scroll(session, 1)
        snapshot = _stable_metadata(session, captured_at, start_utc, end_utc)
        if not _covered_start(snapshot, start_utc):
            raise CaptureError(_INCOMPLETE)
        # Asynchronous history/incoming loads must not invalidate the earlier
        # bottom evidence. The stable snapshot itself must still be at bottom.
        if not _at_scroll_position(snapshot.signature[1], snapshot.signature[0], 1):
            raise CaptureError(_UNSTABLE)
        _notify(progress, '日期范围已覆盖，正在读取区间内的界面标题。')
        before = _metadata(session, captured_at, start_utc, end_utc)
        if not _same_snapshot(session, snapshot, before):
            raise CaptureError(_UNSTABLE)
        messages = []
        for index, row, date in before.eligible:
            messages.append({'id': f'ui-row-{index}', 'table_row': index,
                             'display_text': _titles(session, row),
                             'timestamp_is_exact': False, 'display_date': date})
        after = _metadata(session, captured_at, start_utc, end_utc)
        if not _same_snapshot(session, before, after):
            raise CaptureError(_UNSTABLE)
        session.guard()
        # No UI mutation is needed after the final metadata check: this final
        # snapshot is already bottom-anchored. Failure paths restore in finally.
        restore_needed = False
        warnings = [
            '已由调用方确认目标对象；同名会话无法通过界面名称证明唯一身份。',
            '时间仅为界面日期分隔符的近似值，并非消息源时间；按其绝对时间作左闭右开筛选，边界附近可能截断或遗漏。',
            '仅证明当前已加载界面的日期范围覆盖，不证明数据库完整或历史消息无遗漏。',
            '保留原始界面标题和发言者标签，不将他人消息认作用户本人原话；媒体仅保留界面占位标题。',
            '行编号仅在本次最终稳定快照内有效，不可跨滚动或跨采集合并去重。',
        ]
        if before.undated_leading:
            warnings.append('开头缺少日期的行已保守排除且未读取正文；首个已识别日期严格早于所选起点，不保证精确消息时间边界。')
        _notify(progress, '采集完成，仅包含已核实区间的界面文字。')
        return {'reading_mode': 'message-text', 'conversation': conversation,
                'report_context': 'conversation',
                'requested_window': {'start': start.isoformat(), 'end': end.isoformat()},
                'timezone': timezone_name, 'captured_at': captured_at.isoformat(),
                'messages': messages,
                'skipped_undated_leading_rows': before.undated_leading,
                'coverage': {'start_covered': True, 'end_covered': True,
                             'basis': 'ui-date-separators-and-guarded-bottom',
                             'separator_before_window_start': before.oldest.astimezone(timezone.utc) < start_utc,
                             'oldest_loaded_separator': before.dates[0],
                             'newest_loaded_separator': before.dates[-1],
                             'end_uses_snapshot_tail': before.newest.astimezone(timezone.utc) < end_utc,
                             'guarded_bottom': True, 'history_top_scrolls': top_scrolls,
                             'database_completeness_proven': False,
                             'timestamp_is_exact': False},
                'capture_warnings': warnings}
    except CaptureError as error:
        # A guard can fail in a finally block while an AX exception is active.
        # Suppress that context too: even a traceback must not echo raw AX data.
        raise CaptureError(error.args[0] if error.args else _GENERIC) from None
    except Exception:
        raise CaptureError(_GENERIC) from None
    finally:
        if (restore_needed and session is not None and session.last_scroll is not None
                and not (session.last_scroll == 1 and not session.last_scroll_verified)):
            try:
                # A separate bounded cleanup budget permits restoration after a
                # capture timeout. An unverified bottom setter is NEVER retried.
                session.deadline = session.monotonic() + 5.0
                # guard() precedes even path resolution: never scroll a chat
                # the user switched to while capture was running.
                session.guard()
                _scroll(session, 1)
            except Exception:
                pass
        if ax is not None:
            try:
                ax.close()
            except Exception:
                pass


def capture_chat(conversation: str, start: datetime, end: datetime,
                 timezone_name: str, *, confirmed_chat: bool, progress=None) -> dict:
    """Read only the manually opened, explicitly confirmed conversation.

    start/end are absolute instants with offsets; timezone_name is an IANA
    ZoneInfo name used for interpreting UI date labels against the REAL clock.
    All operational failures are safe Chinese CaptureError diagnostics.
    """
    return _capture_chat(conversation, start, end, timezone_name,
                         confirmed_chat=confirmed_chat, progress=progress,
                         ax_factory=_NativeAX,
                         clock=lambda: datetime.now(timezone.utc),
                         monotonic=time.monotonic, sleep=time.sleep)
