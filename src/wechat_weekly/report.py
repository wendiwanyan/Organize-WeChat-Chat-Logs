"""Plain Markdown artifacts with a locally generated, source-traceable appendix."""
from __future__ import annotations

import html
import json
import re


def _safe_markdown(text: str) -> str:
    """Keep ordinary Markdown, but no HTML or automatically loaded images.

    This targets standard Markdown renderers, not arbitrary editor extensions.
    Escaping the image bang also covers reference-style and nested-link images.
    """
    text = html.escape(text, quote=False)
    return re.sub(r"(\\*)!(?=\[)",
                  lambda match: match[1] + ("\\" if len(match[1]) % 2 == 0 else "") + "!",
                  text)


def fence(text: str, language: str = "") -> str:
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    marker = "`" * max(3, longest + 1)
    return f"{marker}{language}\n{text}\n{marker}"


def _evidence(bundle: dict) -> str:
    sections = ["## 导出记录索引（由程序生成，非 AI 改写）", "以下仅为导出文件保留下来的记录，不代表微信原始数据库的无损副本。"]
    for message in bundle["messages"]:
        ident = message["id"]
        sections.append(f'<a id="source-{ident}"></a>\n\n### 来源 {ident}')
        sections.append(fence(json.dumps(message, ensure_ascii=False, indent=2), "json"))
    return "\n\n".join(sections)


def render_report(bundle: dict, model_output: str) -> str:
    model_output = _safe_markdown(model_output)
    known_ids = {message["id"] for message in bundle["messages"]}
    references = re.findall(r"\[引用:([^\]\r\n]+)\]", model_output)
    unknown = set(references) - known_ids
    notes = list(bundle.get("warnings", []))
    if not references:
        notes.append("模型没有返回约定格式的来源引用，请核对内容，勿将其视为已验证结论。")
    if unknown:
        notes.append("模型返回了不存在的来源 ID，相关结论未通过引用检查。")
    def replace(match: re.Match) -> str:
        ident = match.group(1)
        return f"[引用:{ident}](#source-{ident})" if ident in known_ids else "[无效来源引用]"
    linked_output = re.sub(r"\[引用:([^\]\r\n]+)\]", replace, model_output)
    metadata = {"conversation": "filehelper", "timezone": bundle["timezone"],
                "window": bundle["window"], "message_count": len(bundle["messages"]),
                "source_format": bundle.get("source_format", "unknown")}
    return ("# 文件传输助手 · AI 周整理\n\n"
            "> AI 输出尚需本人确认；引用存在不代表结论必然正确。跨周演变需要额外历史资料，本次只覆盖下述时间窗口。\n\n"
            + fence(json.dumps(metadata, ensure_ascii=False, indent=2), "json")
            + "\n\n## 资料与识别限制\n\n"
            + "\n".join("- " + _safe_markdown(str(note).replace("\n", " ")) for note in notes)
            + "\n\n---\n\n" + linked_output.strip()
            + "\n\n---\n\n" + _evidence(bundle) + "\n")


def render_preview(prompt: str) -> str:
    return ("# AI 请求预览（不是 AI 整理结果）\n\n"
            "本文件由本地程序生成，尚未调用模型 API，不含真实模型回答。"
            "默认不会识别图片或读取链接正文。\n\n" + fence(prompt, "text") + "\n")
