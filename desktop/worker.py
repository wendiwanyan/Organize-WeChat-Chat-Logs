"""Private JSON-lines worker for the native app. No HTTP listener or shell bridge.

One request arrives on stdin; API credentials are never read from argv/env or
saved. stdout contains only progress and a safe result, never tracebacks/notes.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts'), str(ROOT / 'desktop')]
from wechat_weekly.cli import _write_private
from build_citation_report import TEMPLATE, build_report, source_fingerprint
from summary_service import SummaryError, make_messages, summarize_snapshot

DATA_ROOT = Path.home() / 'Library' / 'Application Support' / '微信聊天整理' / 'jobs'
MAX_FILE_BYTES = 16 * 1024 * 1024


class WorkerError(RuntimeError):
    """Fixed/sanitized, user-visible error."""


def _write_json(path, value):
    _write_private(path, json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + '\n')


def _read_json(path):
    if path.is_symlink() or not path.is_file():
        raise WorkerError('本地任务文件缺失或不安全，请重新提取。')
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > MAX_FILE_BYTES:
        raise WorkerError('本地任务文件权限或大小异常，请重新提取。')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError, UnicodeError):
        raise WorkerError('本地任务文件无法读取，请重新提取。') from None


def _datetime(value):
    if not isinstance(value, str) or len(value) > 64:
        raise WorkerError('请选择有效的开始和结束时间。')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result
    except ValueError:
        raise WorkerError('时间必须包含时区偏移，请重新选择。') from None


def _job_path(root, job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', job_id):
        raise WorkerError('任务标识无效，请重新提取。')
    directory = root / job_id
    if root.is_symlink() or directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise WorkerError('任务目录不安全，请重新提取。')
    return directory


def run_request(request, *, root=DATA_ROOT, capture_fn=None, summarize_fn=None, progress=lambda message: None):
    if not isinstance(request, dict):
        raise WorkerError('应用请求格式无效。')
    operation = request.get('operation')
    if operation == 'capture':
        if set(request) != {'operation', 'conversation', 'start', 'end', 'timezone', 'confirmed_chat'}:
            raise WorkerError('提取参数无效，请重新选择会话与时间。')
        if request['confirmed_chat'] is not True:
            raise WorkerError('请先在微信打开目标会话，并确认对象；同名会话须人工区分。')
        name = request['conversation']
        if (not isinstance(name, str) or not name.strip() or len(name) > 200 or
                any(ord(character) < 32 or ord(character) == 127 for character in name)):
            raise WorkerError('请填写有效的完整会话名称。')
        start, end = _datetime(request['start']), _datetime(request['end'])
        if capture_fn is None:
            from capture_chat import capture_chat
            capture_fn = capture_chat
        progress('正在核对微信会话与界面权限；不会切换聊天或代发消息…')
        snapshot = capture_fn(name, start, end, request['timezone'],
                              confirmed_chat=True, progress=progress)
        if (not isinstance(snapshot, dict) or snapshot.get('conversation') != name or
                snapshot.get('report_context') != 'conversation' or snapshot.get('reading_mode') != 'message-text'):
            raise WorkerError('采集会话或快照格式不一致，未保存或上传。')
        messages = make_messages(snapshot)  # Validate nonempty text + size BEFORE API consent.
        directory = _job_path(root, str(uuid.uuid4()))
        if root.is_symlink():
            raise WorkerError('任务目录不安全。')
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        os.chmod(root, 0o700)
        source = directory / 'records.json'
        _write_json(source, snapshot)
        _write_json(directory / 'capture.json', {
            'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
            'source_fingerprint': source_fingerprint(snapshot)})
        return {'type': 'result', 'ok': True, 'stage': 'captured', 'job_id': directory.name,
                'rows': len(snapshot['messages']), 'conversation': snapshot['conversation'],
                'window_start': snapshot['requested_window']['start'],
                'window_end': snapshot['requested_window']['end'],
                'characters': sum(len(message['content']) for message in messages),
                'limitations': snapshot.get('capture_warnings', []) + [
                    '仅界面可访问文字，非数据库级完整导出；按共用日期标签近似筛选。',
                    '下一步会把这段会话的文字（含对方消息）发送到所选API，可能计费。']}
    if operation == 'summarize':
        if set(request) != {'operation', 'job_id', 'base_url', 'model', 'api_key', 'consent'} or request.get('consent') is not True:
            raise WorkerError('未确认向所选API发送聊天文字，已停止。')
        directory = _job_path(root, request['job_id'])
        manifest = _read_json(directory / 'capture.json')
        source = directory / 'records.json'
        snapshot = _read_json(source)
        if (hashlib.sha256(source.read_bytes()).hexdigest() != manifest.get('source_sha256') or
                source_fingerprint(snapshot) != manifest.get('source_fingerprint')):
            raise WorkerError('本地快照已变化，不能沿用引用，请重新提取。')
        progress('正在请求所选API（120秒超时，不自动重试）；已发送的请求可能计费…')
        if summarize_fn is None:
            summarize_fn = summarize_snapshot
        outline = summarize_fn(snapshot, base_url=request['base_url'], model=request['model'], api_key=request['api_key'])
        progress('正在核对引用并生成本地总结页面…')
        try:
            page, stats = build_report(snapshot, outline, TEMPLATE.read_text(encoding='utf-8'))
        except (ValueError, KeyError, TypeError):
            raise WorkerError('总结引用验证失败，没有生成页面；本次API请求可能已计费。') from None
        key = request['api_key']
        if isinstance(key, str) and key.strip() and (key.strip() in page or key.strip() in json.dumps(outline, ensure_ascii=False)):
            raise WorkerError('返回内容疑似含当前API Key，已阻止保存和显示。请检查所选聊天及API服务。')
        basename = 'review-' + uuid.uuid4().hex
        report = directory / (basename + '.html')
        _write_json(directory / (basename + '-outline.json'), outline)
        _write_private(report, page)
        return {'type': 'result', 'ok': True, 'stage': 'complete', 'report_path': str(report.resolve()),
                'rows': stats['source_rows'], 'citations': stats['cited_sources']}
    raise WorkerError('未知应用操作。')


def emit(value):
    print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)


def main():
    try:
        data = sys.stdin.buffer.read(128 * 1024 + 1)
        if len(data) > 128 * 1024:
            raise WorkerError('应用请求过大，已停止。')
        try:
            request = json.loads(data.decode('utf-8'))
        except (UnicodeError, ValueError):
            raise WorkerError('应用请求无法解析。') from None
        result = run_request(request, progress=lambda message: emit({'type': 'progress', 'message': message}))
    except (WorkerError, SummaryError) as error:
        result = {'type': 'result', 'ok': False, 'error': str(error)}
    except Exception as error:
        # CaptureError carries only fixed safe text. Never stringify arbitrary
        # exceptions (provider bodies, source strings and URLs may be embedded).
        from capture_chat import CaptureError
        if isinstance(error, CaptureError):
            result = {'type': 'result', 'ok': False, 'error': str(error)}
        else:
            result = {'type': 'result', 'ok': False, 'error': '任务未完成，未显示未经核验的报告。请检查微信界面、权限与API配置后重试。'}
    emit(result)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
