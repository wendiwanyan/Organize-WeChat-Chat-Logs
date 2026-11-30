"""Normalize existing JSON/CSV exports. Never access the WeChat application or DB."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
MAX_INPUT_BYTES = 30 * 1024 * 1024
FILEHELPER_NAMES = {"filehelper", "文件传输助手", "file transfer assistant"}
SESSION_FIELDS = ("conversation", "talker", "chat", "chat_id", "chat_name", "会话", "联系人")
TIME_FIELDS = ("timestamp", "time", "create_time", "createTime", "时间", "发送时间")
TEXT_FIELDS = ("text", "content", "message", "内容", "消息内容")
TYPE_FIELDS = ("type", "message_type", "msg_type", "类型", "消息类型")
ID_FIELDS = ("id", "message_id", "msg_id", "msgSvrId")


def local_timezone() -> tzinfo:
    """Prefer an IANA zone (DST aware), with the OS's local offset as fallback."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        location = str(Path("/etc/localtime").resolve())
        if "/zoneinfo/" in location:
            name = location.split("/zoneinfo/", 1)[1]
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return datetime.now().astimezone().tzinfo or UTC


def choose_timezone(name: str | None) -> tzinfo:
    if not name:
        return local_timezone()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("未知时区；请填写 IANA 名称，例如 Asia/Shanghai。") from exc


def parse_timestamp(value: Any, zone: tzinfo) -> datetime:
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("缺少有效消息时间。")
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{10}(?:\.\d+)?|\d{13}", str(value).strip()):
            epoch = float(value)
            if abs(epoch) >= 100_000_000_000:
                epoch /= 1000
            return datetime.fromtimestamp(epoch, UTC).astimezone(zone)
        raw = str(value).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        result = datetime.fromisoformat(raw)
        if result.tzinfo is None:
            # Do not silently guess ambiguous / nonexistent wall times around DST.
            result = result.replace(tzinfo=zone)
            roundtrip = result.astimezone(UTC).astimezone(zone)
            if roundtrip.replace(tzinfo=None) != result.replace(tzinfo=None):
                raise ValueError("消息时间处于夏令时跳变，请在时间中写明 UTC 偏移。")
            if result.replace(fold=0).utcoffset() != result.replace(fold=1).utcoffset():
                raise ValueError("消息时间存在夏令时歧义，请写明 UTC 偏移。")
        return result.astimezone(zone)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError("无法解析时间；请使用 ISO 时间（建议包含时区）或 Unix 秒/毫秒。") from exc


def make_window(*, zone: tzinfo, days: int = 7, now: str | None = None,
                start: str | None = None, end: str | None = None) -> tuple[datetime, datetime]:
    if days < 1 or days > 366:
        raise ValueError("days 必须介于 1 和 366。")
    if bool(start) != bool(end):
        raise ValueError("--start 与 --end 必须同时提供。")
    finish = parse_timestamp(end or now, zone) if (end or now) else datetime.now(zone)
    begin = parse_timestamp(start, zone) if start else (finish.astimezone(UTC) - timedelta(days=days)).astimezone(zone)
    if begin.astimezone(UTC) >= finish.astimezone(UTC):
        raise ValueError("开始时间必须早于结束时间。")
    return begin, finish


def _first(row: dict, names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
    return default


def _is_filehelper(value: Any) -> bool:
    return str(value).strip().casefold() in FILEHELPER_NAMES


def _session(row: dict) -> tuple[bool, bool]:
    """Return (has_scope, all_scope_fields_match); conflicting metadata is not trusted."""
    scopes = [row[k] for k in SESSION_FIELDS if row.get(k) not in (None, "")]
    return bool(scopes), bool(scopes) and all(_is_filehelper(x) for x in scopes)


def _read_rows(path: Path) -> tuple[list[dict], dict]:
    if not path.is_file() or path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("输入文件不存在或超过 30 MiB；请先只导出所需会话和时间段。")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        if path.suffix.casefold() == ".json":
            payload = json.load(handle)
            if isinstance(payload, dict):
                rows = payload.get("messages")
                metadata = payload
            else:
                rows, metadata = payload, {}
        elif path.suffix.casefold() == ".csv":
            reader = csv.DictReader(handle, strict=True)
            rows, metadata = list(reader), {}
            if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise ValueError("CSV 缺少列名或存在重复列名。")
            if any(None in row or any(value is None for value in row.values()) for row in rows):
                raise ValueError("CSV 某些记录的字段数与列名不一致，请检查引号与分隔符。")
            native_columns = {"日期", "时间", "发送者", "是否本人", "类型", "内容", "语音转写", "媒体文件"}
            if native_columns.issubset(set(reader.fieldnames or [])):
                metadata = {"_source_format": "qwe11223-csv"}
                converted = []
                for row in rows:
                    media = row.get("媒体文件", "").strip()
                    converted.append({
                        "timestamp": row.get("日期", "") + "T" + row.get("时间", ""),
                        "text": row.get("内容", ""), "type": row.get("类型", "text"),
                        "attachments": [{"path": media}] if media else [],
                        "_native_fields": dict(row),
                        **{key: row[key] for key in SESSION_FIELDS if key in row},
                    })
                rows = converted
        else:
            raise ValueError("只接受 .json 或 .csv；不直接打开微信数据库、HTML 或备份。")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("输入应为消息对象数组，或包含 messages 数组的 JSON 对象。")
    return rows, metadata


def _links(value: Any, text: str) -> list[str]:
    values: list[str] = []
    if isinstance(value, str) and value:
        if value.lstrip().startswith("["):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("links 列不是有效 JSON 数组。") from exc
        else:
            value = [value]
    if value:
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ValueError("links 必须是 URL 字符串数组。")
        values.extend(value)
    # Explicit URL fields must remain lossless. Only prose extraction uses a
    # conservative punctuation heuristic, retaining balanced URL parentheses.
    candidates = [item.strip() for item in values]
    for extracted in re.findall(r"https?://[^\s<>\"\u3000]+", text):
        extracted = extracted.rstrip("。，、；！？，,.")
        for opening, closing in (("(", ")"), ("[", "]"), ("{", "}"), ("（", "）")):
            while extracted.endswith(closing) and extracted.count(closing) > extracted.count(opening):
                extracted = extracted[:-1]
        candidates.append(extracted)
    result = []
    for item in candidates:
        try:
            parts = urlsplit(item)
            valid = parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)
        except ValueError:
            valid = False
        if valid and item not in result:
            result.append(item)
    return result


def _attachments(row: dict) -> list[dict]:
    value = row.get("attachments", [])
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except json.JSONDecodeError as exc:
            raise ValueError("attachments 必须是 JSON 数组。") from exc
    if not isinstance(value, list):
        raise ValueError("attachments 必须是数组。")
    result = []
    for entry in value:
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            raise ValueError("每个附件必须包含非空 path。")
        # Paths are references only; importing must never open files or URLs here.
        item = {"path": entry["path"]}
        if isinstance(entry.get("mime_type"), str):
            item["mime_type"] = entry["mime_type"]
        result.append(item)
    return result


def prepare_export(path: Path | str, *, zone: tzinfo, start: datetime, end: datetime,
                   assume_filehelper: bool = False) -> dict:
    path = Path(path)
    rows, metadata = _read_rows(path)
    has_parent, parent_matches = _session(metadata)
    if has_parent and not parent_matches:
        raise ValueError("顶层会话不是文件传输助手，或会话字段冲突；拒绝导入。")
    stats = {"input_rows": len(rows), "selected": 0, "outside_window": 0,
             "other_conversations": 0, "duplicates": 0}
    messages = []
    seen: dict[str, str] = {}
    explicit_seen: set[str] = set()
    generated_counts: dict[str, int] = {}
    utc_start, utc_end = start.astimezone(UTC), end.astimezone(UTC)
    if utc_start >= utc_end:
        raise ValueError("无效时间范围。")
    for index, row in enumerate(rows, 1):
        has_scope, matches = _session(row)
        if has_scope and not matches:
            stats["other_conversations"] += 1
            continue
        if not has_scope and not has_parent and not assume_filehelper:
            raise ValueError(f"第 {index} 条消息缺少会话字段。确认文件仅含文件传输助手后，才可使用 --assume-filehelper。")
        try:
            stamp = parse_timestamp(_first(row, TIME_FIELDS), zone)
            if not utc_start <= stamp.astimezone(UTC) < utc_end:
                stats["outside_window"] += 1
                continue
            text = _first(row, TEXT_FIELDS, "")
            if not isinstance(text, str):
                raise ValueError("消息正文必须是字符串。")
            links = _links(row.get("links", row.get("url")), text)
            attachments = _attachments(row)
            kind = str(_first(row, TYPE_FIELDS, "text")).strip().casefold()
            kind = {"1": "text", "3": "image", "49": "link", "文字": "text", "文本": "text", "图片": "image", "链接": "link"}.get(kind, kind)
            if kind not in {"text", "image", "link", "mixed"}:
                kind = "mixed"  # Keep unknown message content rather than discarding it.
            if (attachments and (text or links)) or (kind == "image" and links):
                kind = "mixed"
            elif links and kind == "text":
                kind = "link"
            content = {"timestamp": stamp.astimezone(UTC).isoformat(), "type": kind,
                       "text": text, "links": links, "attachments": attachments}
            fingerprint = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            raw_id = _first(row, ID_FIELDS)
            if raw_id is not None and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", str(raw_id)):
                ident = str(raw_id)
            elif raw_id is not None:
                ident = "wx-" + hashlib.sha256(str(raw_id).encode()).hexdigest()[:20]
            else:
                # Equal content is not proof of a duplicate without a real ID.
                # Keep separate occurrences, including same-second repetitions.
                generated_counts[fingerprint] = generated_counts.get(fingerprint, 0) + 1
                ident = "wx-" + fingerprint[:20] + "-" + str(generated_counts[fingerprint])
            if ident in seen:
                if raw_id is None or ident not in explicit_seen:
                    raise ValueError("生成的引用 ID 与源 ID 冲突，请补齐可靠的源消息 ID。")
                if seen[ident] != fingerprint:
                    raise ValueError("同一消息 ID 对应不同内容；请检查导出文件。")
                stats["duplicates"] += 1
                continue
            seen[ident] = fingerprint
            if raw_id is not None:
                explicit_seen.add(ident)
            source = {"file": path.name, "row": index if path.suffix.casefold() == ".json" else index + 1,
                      "id_generated": raw_id is None}
            if raw_id is not None:
                source["original_id"] = str(raw_id)
            if metadata.get("_source_format") == "qwe11223-csv":
                source["exported_fields"] = row["_native_fields"]
            messages.append({"id": ident, "timestamp": stamp.isoformat(), "type": kind,
                             "text": text, "links": links, "attachments": attachments,
                             "source": source})
        except ValueError as exc:
            raise ValueError(f"第 {index} 条消息：{exc}") from exc
    messages.sort(key=lambda message: (parse_timestamp(message["timestamp"], UTC), message["id"]))
    stats["selected"] = len(messages)
    warnings = ["链接仅保留 URL 及导出文本，未抓取网页或公众号正文。", "图片默认仅保留路径/说明，未识别，也未上传图片像素。"]
    if generated_counts:
        warnings.append("部分消息无原始消息 ID，已按内容指纹和出现序号生成引用 ID；重复出现仍保留，不能可靠跨导出去重。")
    if assume_filehelper and not has_parent:
        warnings.append("无会话标记的记录由操作者声明为文件传输助手；程序无法独立核验这一声明。")
    if metadata.get("_source_format") == "qwe11223-csv":
        warnings.extend([
            "源 CSV 不含会话ID/时区/消息ID，来源会话须人工确认，时间按指定时区解释。",
            "源导出文本已被上游处理，非无损微信原文；发送者方向在 v3 上须另行核对。",
            "此导出器的 v3 图片路径存在缺口；链接卡片可能仅剩标题，真实 URL 可能已丢失。",
        ])
    if any(message["type"] == "link" and not message["links"] for message in messages):
        warnings.append("部分链接消息没有真实 URL，仅保留标题/导出文本，不能据此推测文章正文。")
    if not hasattr(zone, "key"):
        warnings.append("未检测到 IANA 时区，使用系统当前 UTC 偏移；可用 --timezone 显式指定时区。")
    if any(message["type"] in {"image", "mixed"} and not message["attachments"] for message in messages):
        warnings.append("部分图片/混合消息没有附件路径，只能保留导出文本中的说明。")
    return {"schema_version": 1, "conversation": "filehelper", "source_format": metadata.get("_source_format", path.suffix.lstrip(".").lower()),
            "timezone": getattr(zone, "key", str(zone)),
            "window": {"start": start.isoformat(), "end": end.isoformat(), "semantics": "[start,end)"},
            "stats": stats, "warnings": warnings, "messages": messages}


def validate_bundle(payload: Any) -> dict:
    """Validate prepared files again before they can be sent to a model."""
    if not isinstance(payload, dict) or payload.get("schema_version") != 1 or payload.get("conversation") != "filehelper":
        raise ValueError("不是本工具生成的 filehelper 整理输入；请先运行 prepare。")
    if not isinstance(payload.get("timezone"), str) or not payload["timezone"]:
        raise ValueError("输入缺少时区说明。")
    if not isinstance(payload.get("warnings", []), list) or not all(isinstance(item, str) for item in payload.get("warnings", [])):
        raise ValueError("输入的 warnings 必须是字符串数组。")
    window = payload.get("window")
    if not isinstance(window, dict) or window.get("semantics") != "[start,end)":
        raise ValueError("输入缺少明确时间范围。")
    start, end = parse_timestamp(window.get("start"), UTC), parse_timestamp(window.get("end"), UTC)
    if start >= end:
        raise ValueError("输入时间范围无效。")
    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise ValueError("输入缺少消息数组。")
    ids = set()
    for row in messages:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", row["id"]):
            raise ValueError("消息 ID 不合法。")
        if row["id"] in ids:
            raise ValueError("输入存在重复消息 ID。")
        ids.add(row["id"])
        if not start <= parse_timestamp(row.get("timestamp"), UTC) < end:
            raise ValueError("输入包含时间范围之外的消息。")
        if not isinstance(row.get("text"), str) or row.get("type") not in {"text", "link", "image", "mixed"}:
            raise ValueError("消息正文或类型无效。")
        if not isinstance(row.get("links"), list) or not all(isinstance(x, str) for x in row["links"]):
            raise ValueError("links 字段无效。")
        _attachments(row)
    return payload


def read_bundle(path: Path | str) -> dict:
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("整理输入不存在或过大。")
    with path.open(encoding="utf-8-sig") as handle:
        return validate_bundle(json.load(handle))
