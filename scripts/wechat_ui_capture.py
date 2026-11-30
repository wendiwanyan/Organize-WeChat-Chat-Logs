"""Capture ONLY already-loaded File Transfer rows through macOS Accessibility.

No UI actions, DB access, image reading, clipboard or network. Default: latest
10 readable message rows. Date separators are approximate, not source message
timestamps. User must manually select File Transfer before invoking this tool.
UI paths/row heights are specific to the verified WeChat 3.8.8 layout.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

from wechat_ui_probe import AX

HEADER = [12, 4, 1]
TABLE = [12, 4, 0, 0]
ALLOWED_HEADERS = {'File Transfer', 'File Transfer Assistant', '文件传输助手'}
WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


def parse_date_label(label, now):
    match = re.fullmatch(r'(?:(Today|Yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s+)?(\d{1,2}):(\d{2})', label)
    if match:
        day, hour, minute = match.groups()
        offset = 0 if day in (None, 'Today') else 1 if day == 'Yesterday' else (now.weekday() - WEEKDAYS.index(day)) % 7
        date = (now - timedelta(days=offset)).date()
        return datetime(date.year, date.month, date.day, int(hour), int(minute), tzinfo=now.tzinfo)
    for pattern in ('%Y-%m-%d %H:%M', '%Y/%m/%d %H:%M', '%m/%d/%Y %H:%M', '%m/%d/%y %H:%M',
                    '%b %d, %Y %H:%M', '%B %d, %Y %H:%M'):
        try:
            return datetime.strptime(label, pattern).replace(tzinfo=now.tzinfo)
        except ValueError:
            pass
    raise ValueError('Unrecognized date separator: ' + repr(label))


def resolve(ax, window, path):
    for index in path:
        window = ax.children(window)[index]
    return window


def guard(ax, window):
    if ax.text(resolve(ax, window, HEADER), 'AXValue') not in ALLOWED_HEADERS:
        raise ValueError('File Transfer header was not found; stopped without reading message text.')


def descendants_text(ax, node, depth=0):
    if depth > 7:
        raise ValueError('Unexpected message subtree depth; stopped.')
    role = ax.text(node, 'AXRole')
    if role in {'AXTextField', 'AXTextArea', 'AXSearchField', 'AXComboBox'}:
        return []
    values = []
    # This verified v3 layout exposes message/date content in AXTitle.
    # AXDescription/AXValue may contain unrelated state-dependent link metadata.
    # Never merge those attributes into the user's message body.
    for name in ('AXTitle',):
        value = ax.text(node, name)
        if value and value not in values:
            values.append(value)
    for child in ax.children(node):
        for value in descendants_text(ax, child, depth + 1):
            if value not in values:
                values.append(value)
    return values


def capture(ax, now, last=10, *, days=7, metadata_only=False):
    if type(days) is not int or not 1 <= days <= 366:
        raise ValueError('days must be an integer from 1 to 366.')
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('An explicit timezone is required for the capture window.')
    if not ax.ax.AXIsProcessTrusted():
        raise ValueError('Accessibility permission is not granted.')
    process = subprocess.run(['pgrep', '-x', 'WeChat'], capture_output=True, text=True, check=True)
    app = ax.ax.AXUIElementCreateApplication(int(process.stdout.strip().splitlines()[0]))
    ax.refs.append(app)
    window = ax.attr(app, 'AXFocusedWindow')
    if not window:
        raise ValueError('WeChat did not expose a focused window.')
    guard(ax, window)
    rows = ax.children(resolve(ax, window, TABLE))
    cutoff = (now.astimezone(timezone.utc) - timedelta(hours=days * 24)).astimezone(now.tzinfo)
    current = None
    eligible = []
    dates = []
    skipped_unknown = 0
    for index, row in enumerate(rows):
        if ax.text(row, 'AXRole') != 'AXRow':
            continue
        bounds = ax.geometry(row)
        if bounds and abs(bounds[3] - 42) < 0.1:
            # This layout exposes each date separator as a 42px row.
            guard(ax, window)
            labels = descendants_text(ax, row)
            if len(labels) != 1:
                raise ValueError('Unexpected date row structure; stopped.')
            current = parse_date_label(labels[0], now)
            dates.append({'row': index, 'label': labels[0], 'resolved_local_minute': current.isoformat()})
        elif current is None:
            skipped_unknown += 1  # Do not inspect undated leading message text.
        elif cutoff <= current < now:
            eligible.append((index, row, dates[-1]))
    chosen = [] if metadata_only else eligible if last is None else eligible[-last:]
    messages = []
    for index, row, date in chosen:
        guard(ax, window)
        messages.append({'id': f'ui-row-{index}', 'table_row': index, 'display_date': date,
                         'timestamp_is_exact': False, 'display_text': descendants_text(ax, row)})
    guard(ax, window)
    if len(ax.children(resolve(ax, window, TABLE))) != len(rows):
        raise ValueError('Message list changed during capture; discarded snapshot. Retry only after loading settles.')
    return {'source': 'macOS Accessibility / user-selected File Transfer',
            'captured_at': datetime.now(now.tzinfo).isoformat(), 'timezone': str(now.tzinfo),
            'reading_mode': 'metadata-only' if metadata_only else 'message-text',
            'requested_days': days,
            'requested_window': {'start': cutoff.isoformat(), 'end': now.isoformat()},
            'coverage': {'separator_before_window_start': any(datetime.fromisoformat(d['resolved_local_minute']) < cutoff for d in dates),
                         'oldest_loaded_separator': dates[0] if dates else None,
                         'newest_loaded_separator': dates[-1] if dates else None},
            'limitations': ['UI date separators are approximate, not exact per-message timestamps.',
                            'Only currently loaded rows; lossless database completeness is not established.',
                            'Images, quoted content and article bodies may be absent or title-only.',
                            'Row IDs are snapshot-local, not stable WeChat message IDs.'],
            'loaded_table_children': len(rows), 'skipped_undated_leading_rows': skipped_unknown,
            'date_separators': dates, 'eligible_loaded_messages': len(eligible), 'messages': messages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--all-loaded', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--days', type=int, default=7, help='Rolling days (24 hours each), from 1 to 366')
    parser.add_argument('--timezone', default='America/Los_Angeles')
    parser.add_argument('--now', help='Freeze the window end using an ISO timestamp with explicit offset')
    parser.add_argument('--metadata-only', action='store_true', help='Read date separators and counts, never message bodies')
    parser.add_argument('--quiet', action='store_true', help='Print only counts/coverage; use --output to save message bodies')
    args = parser.parse_args()
    if not 1 <= args.days <= 366:
        parser.error('--days must be 1..366')
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error('Output exists; refusing to overwrite.')
    zone = ZoneInfo(args.timezone)
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(zone)
    if now.tzinfo is None or now.utcoffset() is None:
        parser.error('--now requires an explicit timezone offset')
    now = now.astimezone(zone)
    ax = AX()
    try:
        payload = capture(ax, now, None if args.all_loaded else 10, days=args.days, metadata_only=args.metadata_only)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if args.output:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
            from wechat_weekly.cli import _write_private
            _write_private(args.output, text + '\n')
        if args.quiet:
            summary = {key: payload[key] for key in ('reading_mode', 'requested_window', 'coverage', 'loaded_table_children', 'eligible_loaded_messages')}
            summary['exported_messages'] = len(payload['messages'])
            if args.output:
                summary['output'] = str(args.output)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(text)
    finally:
        ax.close()


if __name__ == '__main__':
    main()
