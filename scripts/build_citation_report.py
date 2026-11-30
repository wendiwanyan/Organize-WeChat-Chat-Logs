"""Build a private, offline HTML review with hoverable, bidirectional citations.

Reads existing exports only. No WeChat access, uploads, article fetching or model
calls. The outline is bound to the exact snapshot because UI row IDs are local.
"""
from __future__ import annotations

import argparse
import base64
from collections import defaultdict
import hashlib
from html import escape
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from wechat_weekly.cli import _write_private

TEMPLATE = Path(__file__).resolve().parents[1] / 'assets' / 'citation_report.html'
TOKENS = ('TITLE', 'HEADER', 'SUMMARY', 'SOURCES', 'STYLE_HASH', 'SCRIPT_HASH')
SECRET_KEYS = {'token', 'key', 'api_key', 'apikey', 'access_key', 'password',
               'secret', 'authorization', 'auth', 'signature', 'credential',
               'session', 'sessionid', 'session_id', 'passwd', 'pwd', 'sig'}
COMPACT_SECRET_KEYS = {key.replace('_', '') for key in SECRET_KEYS}
URL = re.compile(r'https?://[^\s<>"\'，。；！？“”‘’（）]+', re.IGNORECASE)
REDACTED = '【含访问凭据的链接已隐藏；原始导出保留原值】'


def source_fingerprint(payload):
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def redact_credentials(text):
    """Hide whole URLs containing recognized credentials, including nested URLs.

    Conservatively scan decoded parameter boundaries rather than only an outer
    query: SPA fragment routes and encoded redirect URLs can also carry tokens.
    This is credential-link filtering, not full anonymization of arbitrary text.
    """
    def secret_key(key):
        key = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', key).casefold().replace('-', '_')
        return (key.replace('_', '') in COMPACT_SECRET_KEYS or
                key.endswith(('_token', '_secret', '_key', '_password',
                              '_signature', '_credential', '_authorization')))

    def replace(match):
        original = match.group()
        candidate = original.rstrip('.,;!?)\u005d}')
        suffix = original[len(candidate):]
        try:
            urlsplit(candidate)  # Reject structurally invalid URLs, e.g. broken IPv6.
        except ValueError:
            return REDACTED + suffix
        decoded = candidate
        for _ in range(5):
            keys = re.findall(r'(?:^|[?&#;])([^?&#;=]+)=', decoded)
            if (any(secret_key(key) for key in keys) or
                    re.search(r'https?://[^/?#\s]*@', decoded, re.IGNORECASE)):
                return REDACTED + suffix
            next_value = unquote(decoded)
            if next_value == decoded:
                return original
            decoded = next_value
        # Very deeply encoded URLs cannot be safely classified within the bound.
        return REDACTED + suffix
    return URL.sub(replace, text)


def safe(value):
    if not isinstance(value, str):
        raise ValueError('Report text must be a string.')
    return escape(redact_credentials(value), quote=True).replace('\r', '&#13;')


def display_record(record, *, conversation=False):
    raw = '\n'.join(record['display_text'])
    if conversation:
        # A chat includes other participants and system notices. Preserve its
        # sender labels; do not attribute every line to the application's user.
        if not raw.strip():
            return '界面占位 · 无可访问文字', '【没有可访问的显示文字】'
        for marker, kind in ((':Sent aPhoto', '图片占位 · 未读内容'),
                             (':Sent aFile:', '附件占位 · 未读正文'),
                             (':Sent aLink,', '资料卡片 · 仅标题')):
            if marker in raw.split('\n', 1)[0]:
                return kind, redact_credentials(raw)
        return '会话文字 · 发言者以界面标签为准', redact_credentials(raw)
    if raw.startswith('MeSaid:'):
        return '你的原话', redact_credentials(raw[len('MeSaid:'):])
    if raw.startswith('Me:Sent aLink,'):
        return '资料卡片 · 仅标题', redact_credentials(raw[len('Me:Sent aLink,'):])
    if raw.startswith('Me:Sent aFile:'):
        return '附件占位 · 未读正文', redact_credentials(raw[len('Me:Sent aFile:'):])
    if raw == 'Me:Sent aPhoto':
        return '图片占位 · 未读内容', '【图片占位：未读取图像内容】'
    return '界面显示文字', redact_credentials(raw) or '【没有可访问的显示文字】'


def build_report(payload, outline, template):
    if payload.get('reading_mode') != 'message-text':
        raise ValueError('A message-text snapshot is required.')
    conversation = payload.get('report_context') == 'conversation'
    if conversation and (not isinstance(payload.get('conversation'), str) or not payload['conversation'].strip()):
        raise ValueError('Conversation reports need a nonempty conversation name.')
    def shown(record):
        return display_record(record, conversation=conversation)
    records = payload.get('messages')
    if not isinstance(records, list):
        raise ValueError('Snapshot messages must be an array.')
    by_id = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('Each source must be an object.')
        identifier = record.get('id')
        if not isinstance(identifier, str) or not re.fullmatch(r'ui-row-\d+', identifier) or identifier in by_id:
            raise ValueError('Missing, duplicate or unsafe snapshot-local source ID.')
        if record.get('timestamp_is_exact') is not False:
            raise ValueError('Source times must explicitly be approximate.')
        if not isinstance(record.get('display_text'), list) or not all(isinstance(t, str) for t in record['display_text']):
            raise ValueError('Source display text must be a string array.')
        date = record.get('display_date')
        if not isinstance(date, dict) or not all(isinstance(date.get(key), str) for key in ('label', 'resolved_local_minute')):
            raise ValueError('Each source needs its original date label and inferred date.')
        by_id[identifier] = record
    if outline.get('source_fingerprint') != source_fingerprint(payload):
        raise ValueError('Outline belongs to a different snapshot; UI row IDs are snapshot-local.')
    numbered = {}
    backlinks = defaultdict(list)
    occurrence = 0

    def statement(item, needs_source=True):
        nonlocal occurrence
        if not isinstance(item, dict) or not isinstance(item.get('text'), str):
            raise ValueError('Each statement needs text.')
        sources = item.get('sources')
        if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
            raise ValueError('Each statement needs an explicit source-ID array.')
        if needs_source and not sources:
            raise ValueError('Summarized claims must cite at least one original source.')
        if len(sources) != len(set(sources)):
            raise ValueError('Duplicate sources within a statement.')
        links = []
        for identifier in sources:
            if identifier not in by_id:
                raise ValueError('Citation does not resolve to this snapshot: ' + identifier)
            record = by_id[identifier]
            if shown(record)[0] not in {'你的原话', '会话文字 · 发言者以界面标签为准'} or not shown(record)[1].strip():
                raise ValueError('Citations of opinions must point to authored text, not media/card placeholders.')
            number = numbered.setdefault(identifier, len(numbered) + 1)
            occurrence += 1
            anchor = f'cite-{occurrence}'
            backlinks[identifier].append((anchor, number))
            title = safe(shown(record)[1])
            links.append(f'<a class="citation" id="{anchor}" href="#source-{identifier}" '
                         f'data-source="source-{identifier}" aria-label="引用{number}，预览并跳到原话" '
                         f'title="{title}">[{number}]</a>')
        return '<p>' + safe(item['text']) + (' <span class="citations">' + ''.join(links) + '</span>' if links else '') + '</p>'

    summary = ['<section class="lead-card" aria-labelledby="lead-title">',
               '<span class="eyebrow">' + ('AI归纳' if conversation else '我的归纳') + ' · 不是逐字原话或已验证成果</span>',
               '<h2 id="lead-title">' + ('这段聊天的重点' if conversation else '这一个月，你反复在问什么？') + '</h2>',
               statement(outline['lead']), '</section>']
    sections = outline.get('sections')
    if not isinstance(sections, list):
        raise ValueError('Outline sections must be an array.')
    for section_index, section in enumerate(sections, 1):
        summary.append(f'<section class="review-section" aria-labelledby="section-{section_index}">'
                       f'<h2 id="section-{section_index}">{safe(section["title"])}</h2>')
        if section.get('description'):
            summary.append(f'<p class="section-description">{safe(section["description"])}</p>')
        for item in section['items']:
            kind = item.get('kind', '归纳')
            if kind not in {'归纳', '待确认', '建议'}:
                raise ValueError('Unsupported viewpoint kind.')
            summary.append(f'<article class="insight-card"><span class="kind-badge">'
                           f'{"AI建议 · 非原文承诺" if kind == "建议" else "完成状态未知" if kind == "待确认" else "AI归纳" if conversation else "我的归纳"}'
                           f'</span><h3>{safe(item["heading"])}</h3>')
            for item_statement in item['statements']:
                if kind == '建议' and item_statement.get('sources'):
                    raise ValueError('Recommendations must not be presented as quoted user commitments.')
                summary.append(statement(item_statement, needs_source=kind != '建议'))
            summary.append('</article>')
        summary.append('</section>')
    summary.append('<details class="report-notes"><summary>范围与隐私</summary><ul>')
    for note in outline.get('notes', []):
        summary.append('<li>' + safe(note) + '</li>')
    source_note = ('会话原文保留界面发送者标签，不做身份识别；含凭据的链接隐藏，其余不改写。' if conversation else
                   '原话仅去掉界面发送者前缀；含凭据的链接隐藏，其余不改写。')
    summary.append('<li>' + source_note +
                   '“quoted”表示原消息内界面拼接的引用。本文仍含私人笔记，请勿公开。</li></ul></details>')
    sources_html = []
    for index, record in enumerate(records, 1):
        identifier = record['id']
        kind, text = shown(record)
        number = numbered.get(identifier, '')
        label = f'引用 [{number}]' if number else f'原文 {index}'
        date = record['display_date']
        source_label = f'{label} · {date["resolved_local_minute"][:10]}'
        sources_html.append(f'<article class="source-card" id="source-{identifier}" tabindex="-1" '
                            f'data-date="{safe(date["resolved_local_minute"][:10])} · {safe(date["label"])}（界面标签，非精确时间）" data-number="{number}">'
                            f'<header><span class="source-label">{safe(source_label)}</span>'
                            f'<span class="source-kind">{kind}</span></header>'
                            f'<div class="original-text">{safe(text)}</div>'
                            f'<footer><small>取样行 {identifier} · {safe(date["label"])}</small>'
                            '<a class="source-back" href="#summary">返回整理</a>')
        if backlinks[identifier]:
            sources_html.append('<span class="backlinks">')
            for back_index, (anchor, cite_number) in enumerate(backlinks[identifier], 1):
                sources_html.append(f'<a href="#{anchor}">回到引用[{cite_number}]'
                                    f'{"·" + str(back_index) if len(backlinks[identifier]) > 1 else ""}</a>')
            sources_html.append('</span>')
        sources_html.append('</footer></article>')
    window = payload['requested_window']
    context_label = (payload['conversation'] + ' · 会话总结') if conversation else '文件传输助手 · 观点与原话'
    header = (f'<p class="eyebrow">{safe(context_label)}</p><h1>{safe(outline["title"])}</h1>'
              f'<p class="report-subtitle">{safe(outline.get("subtitle", ""))}</p>'
              f'<p class="report-meta">{safe(window["start"])} → {safe(window["end"])}'
              f' · {safe(payload["timezone"])}</p>'
              f'<div class="report-stats"><span>{len(records)} 条记录</span><span>{len(numbered)} 条被引用原话</span>'
              '<span>单文件 · 无外链资源</span><span class="privacy-badge">私人笔记 · 请勿公开</span></div>')
    values = {'TITLE': safe(outline['title']), 'HEADER': header,
              'SUMMARY': '\n'.join(summary), 'SOURCES': '\n'.join(sources_html)}
    for token in TOKENS:
        if template.count('@@' + token + '@@') != 1:
            raise ValueError('Template requires exactly one placeholder: ' + token)
    for tag, token in (('style', 'STYLE_HASH'), ('script', 'SCRIPT_HASH')):
        bodies = re.findall(fr'<{tag}>(.*?)</{tag}>', template, re.DOTALL)
        if len(bodies) != 1:
            raise ValueError('Template requires exactly one inline ' + tag + ' block.')
        values[token] = base64.b64encode(hashlib.sha256(bodies[0].encode('utf-8')).digest()).decode('ascii')
    # Single pass: user text containing placeholder-like strings stays literal.
    result = re.sub(r'@@(' + '|'.join(TOKENS) + r')@@', lambda m: values[m.group(1)], template)
    return result, {'source_rows': len(records), 'cited_sources': len(numbered),
                    'citation_occurrences': occurrence, 'source_fingerprint': source_fingerprint(payload)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--outline', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink():
        parser.error('Use a new output file; existing exports are never overwritten.')
    payload = json.loads(args.input.read_text(encoding='utf-8'))
    outline = json.loads(args.outline.read_text(encoding='utf-8'))
    page, stats = build_report(payload, outline, TEMPLATE.read_text(encoding='utf-8'))
    _write_private(args.output, page)
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == '__main__':
    main()
