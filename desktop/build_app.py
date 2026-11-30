"""Build a local Mac .app without modifying WeChat or installing dependencies.

This package embeds project code, NOT private exports or an API credential.
It deliberately uses the installed Python interpreter, named in Info.plist.
Existing output apps are never overwritten. No app is automatically launched.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = '微信聊天整理'
IDENTIFIER = 'local.wechat-log.desktop'


def build(output: Path, python: Path):
    output = output.expanduser().absolute()
    if output.exists() or output.is_symlink() or output.suffix != '.app':
        raise ValueError('请指定不存在的.app路径；不会覆盖已有应用。')
    if sys.platform != 'darwin' or not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError('本构建需要macOS、Xcode命令行工具及可执行的Python 3.10+。')
    subprocess.run([str(python), '-c', 'import sys; assert sys.version_info >= (3, 10)'], check=True)
    build_root = ROOT / 'build' / ('desktop-' + uuid.uuid4().hex)
    app = build_root / (APP_NAME + '.app')
    macos, resources = app/'Contents/MacOS', app/'Contents/Resources'
    macos.mkdir(mode=0o700, parents=True)
    resources.mkdir(mode=0o700)
    runtime = resources/'runtime'
    files = [ROOT/'desktop'/name for name in ('worker.py', 'summary_service.py', 'capture_chat.py')]
    files += [ROOT/'scripts'/name for name in ('build_citation_report.py', 'wechat_ui_probe.py')]
    files += [ROOT/'assets/citation_report.html']
    files += sorted((ROOT/'src/wechat_weekly').glob('*.py'))
    for source in files:
        if source.is_symlink() or not source.is_file():
            raise ValueError('打包源文件缺失或为符号链接。')
        target = runtime/source.relative_to(ROOT)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o600)
    shutil.copyfile(ROOT/'desktop/README.md', resources/'使用说明.md')
    (resources/'使用说明.md').chmod(0o600)
    icon = ROOT/'assets/AppIcon.icns'
    if icon.is_symlink() or not icon.is_file():
        raise ValueError('原创 App 图标缺失；请先运行 swift scripts/build_app_icon.swift。')
    shutil.copyfile(icon, resources/'AppIcon.icns')
    (resources/'AppIcon.icns').chmod(0o600)
    shutil.copyfile(ROOT/'LICENSE', resources/'LICENSE')
    (resources/'LICENSE').chmod(0o600)
    info = {'CFBundleName': APP_NAME, 'CFBundleDisplayName': APP_NAME,
            'CFBundleExecutable': 'ChatDigest', 'CFBundleIdentifier': IDENTIFIER,
            'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': '0.1.0',
            'CFBundleVersion': '2', 'CFBundleIconFile': 'AppIcon.icns',
            'LSMinimumSystemVersion': '12.0',
            'NSHighResolutionCapable': True, 'NSPrincipalClass': 'NSApplication',
            'ChatDigestPython': str(python),
            'NSHumanReadableCopyright': '本地聊天整理工具 · 安全界面读取版'}
    with (app/'Contents/Info.plist').open('xb') as handle:
        plistlib.dump(info, handle)
    executable = macos/'ChatDigest'
    subprocess.run(['/usr/bin/swiftc', '-swift-version', '5', '-O',
                    '-module-cache-path', str(ROOT/'build/swift-module-cache'),
                    str(ROOT/'desktop/ChatDigest.swift'), '-o', str(executable),
                    '-framework', 'Cocoa', '-framework', 'WebKit',
                    '-framework', 'Security', '-framework', 'ApplicationServices'], check=True)
    executable.chmod(0o700)
    subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', '--identifier', IDENTIFIER, str(app)], check=True)
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    # Validate the embedded code without launching app/AX/Keychain or using API.
    response = subprocess.run([str(python), '-I', '-B', str(runtime/'desktop/worker.py')],
                              input='{"operation":"invalid-build-test"}', text=True,
                              capture_output=True, timeout=15)
    if response.returncode != 1:
        raise ValueError('封装后端拒绝测试失败。')
    result = json.loads(response.stdout)
    if result.get('type') != 'result' or result.get('ok') is not False:
        raise ValueError('封装后端协议检查失败。')
    # copytree refuses an existing target even if it appeared since validation.
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(app, output)
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(output)], check=True)
    print(json.dumps({'app': str(output), 'python_runtime': str(python),
                      'built_at': datetime.now(timezone.utc).isoformat(),
                      'launched': False, 'api_called': False, 'wechat_read': False}, ensure_ascii=False, indent=2))


def make_desktop_shortcut(app: Path, shortcut: Path):
    """Create a real Finder alias; never use Finder automation or start the app.

    Desktop File Providers can append FinderInfo that invalidates a signed app.
    Keep the signed bundle in local Applications, and put only an alias on Desktop.
    """
    app, shortcut = app.expanduser().absolute(), shortcut.expanduser().absolute()
    if not app.is_dir() or shortcut.exists() or shortcut.is_symlink():
        raise ValueError('应用不存在或桌面启动替身已存在；不会覆盖。')
    scratch = ROOT/'build'/('shortcut-' + uuid.uuid4().hex)
    scratch.mkdir(parents=True, mode=0o700)
    script = scratch/'create_alias.swift'
    script.write_text('''import Foundation
let app = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
let shortcut = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: false)
let data = try app.bookmarkData(options: .suitableForBookmarkFile, includingResourceValuesForKeys: nil, relativeTo: nil)
let staged = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("desktop.alias")
try URL.writeBookmarkData(data, to: staged)
try FileManager.default.copyItem(at: staged, to: shortcut) // Refuses an existing destination.
let values = try shortcut.resourceValues(forKeys: [.isAliasFileKey])
let resolved = try URL(resolvingAliasFileAt: shortcut, options: [.withoutUI, .withoutMounting]).standardizedFileURL
if values.isAliasFile != true || resolved != app { throw NSError(domain: "AliasVerification", code: 1) }
print("Desktop Finder alias verified; application not launched.")
''', encoding='utf-8')
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(['/usr/bin/swift', '-module-cache-path', str(ROOT/'build/swift-module-cache'),
                    str(script), str(app), str(shortcut)], check=True, timeout=60)
    shortcut.chmod(0o600)
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    print(json.dumps({'desktop_shortcut': str(shortcut), 'target': str(app), 'launched': False}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path.home()/'Applications'/(APP_NAME + '.app'))
    parser.add_argument('--shortcut', type=Path, default=Path.home()/'Desktop'/(APP_NAME + '.app'))
    parser.add_argument('--no-shortcut', action='store_true', help='仅构建应用，不创建桌面启动替身。')
    parser.add_argument('--python', type=Path, default=Path(shutil.which('python3') or sys.executable))
    args = parser.parse_args()
    if not args.no_shortcut and (args.shortcut.exists() or args.shortcut.is_symlink() or args.shortcut.absolute() == args.output.absolute()):
        raise ValueError('桌面启动替身已存在或与应用路径冲突；不会覆盖。')
    build(args.output, args.python)
    if not args.no_shortcut:
        make_desktop_shortcut(args.output, args.shortcut)


if __name__ == '__main__':
    main()
