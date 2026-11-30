"""Small local CLI. No automatic WeChat access, signing, scheduling, or uploads."""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

from . import ai
from .importer import choose_timezone, make_window, prepare_export, read_bundle
from .report import render_preview, render_report


def _write_private(path: Path, content: str) -> None:
    # Never overwrite user data (including a dangling symlink). New files are 0600.
    missing = []
    directory = path.parent
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def _ensure_new_output(path: Path, source: Path) -> None:
    if path.resolve() == source.resolve() or path.exists() or path.is_symlink():
        raise ValueError("输出路径已存在或与输入相同；请使用新文件名，程序不会覆盖文件。")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="文件传输助手近7天记录 → 可溯源AI整理（本地原型）")
    root.add_argument("--version", action="version", version="wechat-weekly 0.1.0")
    commands = root.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="读取已有 JSON/CSV，筛选会话与时间窗口；不访问微信")
    prepare.add_argument("--input", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--days", type=int, default=7, help="滚动天数，默认最近168小时")
    prepare.add_argument("--timezone", help="无偏移时间所用 IANA 时区，默认本机时区")
    prepare.add_argument("--now", help="重放/测试基准时间；正常使用省略")
    prepare.add_argument("--start", help="自定义开始时间（包含）；须与 --end 同用")
    prepare.add_argument("--end", help="自定义结束时间（不包含）；须与 --start 同用")
    prepare.add_argument("--assume-filehelper", action="store_true", help="人工确认无会话标记的导出仅含文件传输助手")
    for name, help_text in (("preview", "离线生成请求预览；不调用AI，不读取图片"),
                            ("summarize", "明确授权后调用模型API，并生成带来源索引的周报")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--input", type=Path, required=True)
        sub.add_argument("--output", type=Path, required=True)
        if name == "summarize":
            sub.add_argument("--allow-upload", action="store_true", help="允许将选中的消息文字/链接/元数据发送给配置的API")
            sub.add_argument("--base-url", help="默认环境变量 WECHAT_AI_BASE_URL；需含服务实际API前缀，如 /v1")
            sub.add_argument("--model", help="默认环境变量 WECHAT_AI_MODEL")
            sub.add_argument("--include-images", action="store_true", help="额外允许上传本地图片像素；需要视觉模型")
            sub.add_argument("--image-root", type=Path, help="显式允许读取的图片目录；附件路径须相对此目录")
            sub.add_argument("--timeout", type=float, default=60)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        _ensure_new_output(args.output, args.input)
        if args.command == "prepare":
            zone = choose_timezone(args.timezone)
            begin, finish = make_window(zone=zone, days=args.days, now=args.now, start=args.start, end=args.end)
            bundle = prepare_export(args.input, zone=zone, start=begin, end=finish,
                                    assume_filehelper=args.assume_filehelper)
            _write_private(args.output, json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
            stats = bundle["stats"]
            print(f"已保留 {stats['selected']} 条；范围外 {stats['outside_window']} 条；其他会话 {stats['other_conversations']} 条；重复 {stats['duplicates']} 条。")
            print(f"窗口 [{begin.isoformat()}, {finish.isoformat()})；时区 {bundle['timezone']}。")
            for warning in bundle["warnings"]:
                print("提示：" + warning)
        else:
            bundle = read_bundle(args.input)
            if args.command == "preview":
                result = render_preview(ai.build_prompt(bundle))
            else:
                if not args.allow_upload:
                    raise ValueError("尚未允许上传。先运行 preview 检查内容，确认后再加 --allow-upload。")
                if not bundle["messages"]:
                    raise ValueError("时间窗口内没有消息，不调用模型。")
                if args.image_root and not args.include_images:
                    raise ValueError("--image-root 仅用于 --include-images；默认不读取图片。")
                result = render_report(bundle, ai.summarize(
                    bundle, base_url=args.base_url or os.environ.get("WECHAT_AI_BASE_URL", ""),
                    model=args.model or os.environ.get("WECHAT_AI_MODEL", ""),
                    api_key=os.environ.get("WECHAT_AI_API_KEY", ""),
                    include_images=args.include_images, image_root=args.image_root, timeout=args.timeout,
                ))
            _write_private(args.output, result)
            print("已生成离线请求预览，未调用AI。" if args.command == "preview" else "AI整理报告已生成；请核对引用与建议。")
        return 0
    except (ValueError, OSError, ai.AIError, RecursionError, csv.Error) as exc:
        # Input/config failures are user-facing; raw model/transport failures have
        # already been redacted by ai.summarize. Never print credentials or rows.
        if isinstance(exc, FileExistsError):
            message = "输出已存在；请使用新文件名。"
        elif isinstance(exc, PermissionError):
            message = "文件权限不足；请检查输入或输出目录。"
        elif isinstance(exc, OSError):
            message = "无法读取输入或写入输出，请检查文件路径及权限。"
        elif isinstance(exc, (json.JSONDecodeError, UnicodeError, RecursionError, csv.Error)):
            message = "输入文件编码或结构无效；请使用 UTF-8 JSON/CSV。"
        else:
            message = str(exc)
        print("错误：" + message, file=sys.stderr)
        return 2
