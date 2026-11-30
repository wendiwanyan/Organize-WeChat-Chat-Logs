"""Synthetic native smoke test: no real app launch, Keychain, AX or API access.

Compile a test-only derivative of the frontend without its normal entry point.
Exercise its actual form, report window, WebKit policies, and worker bridge.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'scripts'), str(ROOT/'desktop'), str(ROOT/'tests')]
from test_desktop_worker import snapshot, model_reply
from summary_service import parse_outline
from build_citation_report import build_report, TEMPLATE
from wechat_weekly.cli import _write_private


def main():
    directory = ROOT/'build'/('native-smoke-' + uuid.uuid4().hex)
    directory.mkdir(mode=0o700, parents=True)
    frontend = (ROOT/'desktop/ChatDigest.swift').read_text(encoding='utf-8')
    marker = '// A top-level AppKit entry point'
    if frontend.count(marker) != 1:
        raise ValueError('Native test entry point marker changed; review test integration.')
    tail = (ROOT/'desktop/native_smoke_tail.swift').read_text(encoding='utf-8')
    source = directory/'main.swift'
    _write_private(source, frontend.split(marker)[0] + tail)
    report, _ = build_report(snapshot(), parse_outline(json.dumps(model_reply()), snapshot()), TEMPLATE.read_text(encoding='utf-8'))
    _write_private(directory/'fictional-report.html', report)
    executable = directory/'native-smoke'
    subprocess.run(['/usr/bin/swiftc', '-swift-version', '5', '-module-cache-path', str(ROOT/'build/swift-module-cache'),
                    str(source), '-o', str(executable), '-framework', 'Cocoa', '-framework', 'WebKit',
                    '-framework', 'Security', '-framework', 'ApplicationServices'], check=True)
    subprocess.run([str(executable), str(directory/'fictional-report.html'), str(directory),
                    str(ROOT/'desktop/worker.py'), sys.executable], check=True, timeout=35)
    evidence = {'result': 'passed', 'frontend_sha256': hashlib.sha256(frontend.encode()).hexdigest(),
                'tests': ['native form initial state/render', 'API URL validation', 'isolated Python JSON worker bridge',
                          'WebKit CSP permits hashed script', 'pointer hover preview', 'search', 'citation navigation',
                          'highlight', 'filter reset on citation', 'return to exact originating citation'],
                'keychain_accessed': False, 'accessibility_accessed': False, 'api_called': False,
                'real_chat_read': False, 'form_image': str(directory/'native-form.png')}
    _write_private(directory/'verification.json', json.dumps(evidence, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'verification': str(directory/'verification.json'), 'image': evidence['form_image']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
