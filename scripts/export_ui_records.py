"""Convert a local AX snapshot into private JSON, CSV and readable Markdown.

Offline only; no WeChat access, model calls, attachment reads or URL fetching.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from html import escape
import io
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from wechat_weekly.cli import _write_private


def safe_inline(value):
    text = escape(str(value).replace('\r', ' ').replace('\n', ' '), quote=False)
    return re.sub(r'([\\`*{}\[\]()#+.!_|>~-])', r'\\\1', text)


def csv_cell(value):
    text = str(value)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


def fenced(text):
    size = max([2] + [len(match.group()) for match in re.finditer(r'`+', text)]) + 1
    marker = '`' * size
    return f'{marker}text\n{text}\n{marker}\n'


def make_exports(payload):
    if payload.get('reading_mode') != 'message-text':
        raise ValueError('A message-text snapshot is required, not date metadata only.')
    records = payload.get('messages')
    if not isinstance(records, list):
        raise ValueError('Snapshot messages must be an array.')
    identifiers = set()
    for record in records:
        identifier = record.get('id', '')
        if not re.fullmatch(r'ui-row-\d+', identifier) or identifier in identifiers:
            raise ValueError('Missing, duplicate or unsafe snapshot-local row ID.')
        identifiers.add(identifier)
        if not isinstance(record.get('display_text'), list) or not all(isinstance(text, str) for text in record['display_text']):
            raise ValueError('Display text must be a string array.')
        if record.get('timestamp_is_exact') is not False:
            raise ValueError('UI timestamps must be marked approximate.')
        if not isinstance(record.get('display_date', {}).get('resolved_local_minute'), str):
            raise ValueError('A display-date separator is required.')
    window = payload['requested_window']
    lines = ['# 文件传输助手 · 界面记录导出', '',
             f"范围（包含起点、不含终点）：{safe_inline(window['start'])} 至 {safe_inline(window['end'])}",
             f"本机时区：{safe_inline(payload['timezone'])}；记录数：{len(records)}。", '',
             '> 本文件是可访问性显示文字，不是微信数据库无损导出。时间为邻近界面分隔标签，可能由数条消息共用，不能视为独立消息精确时间。行 ID 仅在此次取样内有效，不能用于跨次去重。图片、附件正文和网页内容未读取；引用可能只有拼接的部分显示文字。', '']
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    writer.writerow(['取样行ID', '界面日期时间_非精确消息时间', '原时间标签', '原始显示文字_JSON数组', '原列表行号'])
    days = Counter()
    current_day = None
    for record in records:
        date = record['display_date']['resolved_local_minute']
        day = date[:10]
        days[day] += 1
        if day != current_day:
            lines.extend([f'## {safe_inline(day)}', ''])
            current_day = day
        lines.extend([f"<a id=\"{record['id']}\"></a>",
                      f"### {record['id']} · {safe_inline(record['display_date']['label'])}", '',
                      fenced('\n'.join(record['display_text']))])
        writer.writerow([csv_cell(value) for value in
                         [record['id'], date, record['display_date']['label'],
                          json.dumps(record['display_text'], ensure_ascii=False), record['table_row']]])
    stats = {'messages': len(records), 'daily_display_rows': dict(sorted(days.items())),
             'requested_window': window, 'coverage': payload.get('coverage'),
             'note': 'Counts include image/file placeholders and quoted displays; not database message counts.'}
    return {'records.json': json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
            'records.csv': '\ufeff' + buffer.getvalue(),
            'records.md': '\n'.join(lines) + '\n',
            'manifest.json': json.dumps(stats, ensure_ascii=False, indent=2) + '\n'}, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists() or args.output_dir.is_symlink():
        parser.error('Use a new output directory; existing files are never overwritten.')
    payload = json.loads(args.input.read_text(encoding='utf-8'))
    exports, stats = make_exports(payload)
    for name, text in exports.items():
        _write_private(args.output_dir / name, text)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
