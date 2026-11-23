"""Convert the small Markdown subset the investigation writes into a Jira ADF document."""

from __future__ import annotations

import re

_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?://[^)\s]+)\)")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")


def _inline(text: str) -> list[dict]:
    nodes, pos = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            nodes.append({"type": "text", "text": text[pos:m.start()]})
        if m.group(1) is not None:
            nodes.append({"type": "text", "text": m.group(1), "marks": [{"type": "strong"}]})
        elif m.group(2) is not None:
            nodes.append({"type": "text", "text": m.group(2), "marks": [{"type": "code"}]})
        else:
            nodes.append({"type": "text", "text": m.group(3),
                          "marks": [{"type": "link", "attrs": {"href": m.group(4)}}]})
        pos = m.end()
    if pos < len(text):
        nodes.append({"type": "text", "text": text[pos:]})
    return nodes


def _para(text: str) -> dict:
    return {"type": "paragraph", "content": _inline(text)}


def md_to_adf(md: str) -> dict:
    content: list[dict] = []
    para: list[str] = []
    bullets: list[str] = []
    code: list[str] = []
    in_code = False

    def flush():
        if para:
            content.append(_para(" ".join(para)))
            para.clear()
        if bullets:
            content.append({"type": "bulletList",
                            "content": [{"type": "listItem", "content": [_para(b)]} for b in bullets]})
            bullets.clear()

    for raw in md.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            if in_code:
                block = {"type": "codeBlock"}
                text = "\n".join(code)
                if text.strip():
                    block["content"] = [{"type": "text", "text": text}]
                content.append(block)
                code.clear()
                in_code = False
            else:
                flush()
                in_code = True
            continue
        if in_code:
            code.append(raw)
            continue
        heading = _HEADING.match(line)
        bullet = _BULLET.match(line)
        if heading:
            flush()
            content.append({"type": "heading", "attrs": {"level": len(heading.group(1)) + 2},
                            "content": _inline(heading.group(2))})
        elif bullet:
            if para:
                content.append(_para(" ".join(para)))
                para.clear()
            bullets.append(bullet.group(1))
        elif not line.strip():
            flush()
        else:
            if bullets:
                flush()
            para.append(line.strip())

    # Handle unclosed fence
    if in_code:
        block = {"type": "codeBlock"}
        text = "\n".join(code)
        if text.strip():
            block["content"] = [{"type": "text", "text": text}]
        content.append(block)

    flush()

    # Handle empty/blank input
    if not content:
        content = [{"type": "paragraph"}]

    return {"type": "doc", "version": 1, "content": content}
