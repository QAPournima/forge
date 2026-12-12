"""Fill and parse the dual-zone Confluence PRD template.

Humans read the first block. Ticket slicing and sign-off parse only the YAML
between the AI_SPEC markers.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_HUMAN = re.compile(r"<!-- HUMAN_PRD_START -->(.*)<!-- HUMAN_PRD_END -->", re.S)
_AI = re.compile(r"<!-- AI_SPEC_START -->(.*)<!-- AI_SPEC_END -->", re.S)
_FENCE = re.compile(r"```(?:yaml)?\s*(.*?)```", re.S)


def template_path() -> Path:
    return Path(__file__).resolve().parents[3] / "templates" / "prd_confluence.md"


def render_prd(qh_id: str, brief: str, requester: str = "", *,
               spec_reference: str = "", title: str = "", live: list[str] | None = None,
               target_repo: str = "", prd_status: str = "DRAFT", approver: str = "",
               approved_at: str = "", public_url: str = "", page_url: str = "") -> str:
    """Deterministic demo fill. A live model can replace the same placeholders."""
    lines = [line.strip() for line in (live or []) if str(line).strip()]
    if not lines:
        lines = [brief.strip() or "The requirement was not stated."]
    feature = title or spec_reference or brief.strip() or qh_id
    source = spec_reference or brief.strip() or qh_id
    ac1, ac2 = lines[0], lines[1] if len(lines) > 1 else "The change stays inside this specification."
    scope = "\n".join(f"- {line}" for line in lines)
    values = {
        "feature_title": _plain(feature),
        "qh_id": _yaml(qh_id),
        "prd_status": _yaml(prd_status or "DRAFT"),
        "spec_reference": _plain(source),
        "requester": _plain(requester or "—"),
        "approver": _plain(approver or "—"),
        "approved_at": _plain(approved_at or "—"),
        "public_url": _plain(public_url or "http://127.0.0.1:8010"),
        "problem_statement": _plain(feature),
        "success_metrics": "Every acceptance criterion passes in QA.",
        "target_users": "The person who starts this specification.",
        "primary_user_flow": _plain(" ".join(lines)),
        "edge_cases_and_errors": "A failed check is fixed and tested again until the acceptance criteria hold.",
        "in_scope_list": scope,
        "out_of_scope_list": "- Nothing is pushed to a live git host from this draft.",
        "functional_requirements": scope,
        "open_questions_table": _questions(lines, brief),
        "signoff_matrix_rows": "| — | Pending sign-off | — | — | — |",
        "final_verdict": "PENDING",
        "target_repo": _yaml(target_repo or "unspecified"),
        "base_branch": "main",
        "platform": "web",
        "test_runner": "playwright",
        "service_name": "ondemand",
        "target_path_1": "forge/src/ondemand/",
        "http_method": "GET",
        "api_path": "/health",
        "request_schema": "{}",
        "response_schema": "{ status: ok }",
        "db_or_state_changes": "SQLite keeps confluence_page_id, confluence_version, prd_status, and ticket_queue.",
        "step_1_goal": _yaml(f"Record the current behavior for {feature}"),
        "step_2_goal": _yaml(f"Implement {ac1}"),
        "step_3_goal": _yaml(f"Show {ac2} and cover it with a check"),
        "ac_1_description": _yaml(ac1),
        "ac_1_assertion": _yaml(ac1),
        "ac_2_description": _yaml(ac2),
        "ac_2_assertion": _yaml(ac2),
    }
    text = template_path().read_text()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    if page_url:
        text = text.replace(f"{values['public_url']}/r/{values['qh_id']}", page_url)
    return text


def apply_revision(body: str, note: str) -> str:
    """Record a change on the PRD that already exists. The page id stays the same."""
    text = (note or "").replace("-->", "—").strip()
    if not text:
        return body
    block = f"\n### Change\n{text}\n"
    marker = "<!-- HUMAN_PRD_END -->"
    if marker in body:
        return body.replace(marker, block + marker, 1)
    return body.rstrip() + "\n" + block


def html_page(body: str, page_id: str, *, version: int = 1, versions: list[int] | None = None) -> str:
    """The local PRD, as a page the browser can open. A file:// link from Slack cannot."""
    import html

    text = re.sub(r"<!-- forge-(?:page-id|version|title):.*? -->\n", "", body or "")
    human_match = _HUMAN.search(text)
    ai_match = _AI.search(text)
    human = human_match.group(1) if human_match else text
    spec = ""
    if ai_match:
        fenced = _FENCE.search(ai_match.group(1))
        spec = (fenced.group(1) if fenced else ai_match.group(1)).strip()
    title = page_id
    heading = re.search(r"^#\s+(.+)$", human, re.M)
    if heading:
        title = heading.group(1).strip()
    spec_block = ""
    if spec:
        spec_block = (
            "<section class=\"spec\"><p class=\"kicker\">For the agents</p>"
            "<h2>Execution spec</h2>"
            "<p class=\"quiet\">Reviewers use the sections above. The agents follow this block.</p>"
            f"<pre><code>{html.escape(spec)}</code></pre></section>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; background: #f3f0e8; color: #1c1915;
    font: 17px/1.55 "Iowan Old Style", Palatino, "Palatino Linotype", serif; }}
  main {{ max-width: 46rem; margin: 2rem auto 4rem; background: #fffdf8;
    border: 1px solid #e4dccb; border-radius: 16px; padding: 2.2rem 2.4rem 2.6rem; }}
  h1 {{ font-size: 2rem; line-height: 1.2; margin: 0 0 1.2rem; letter-spacing: -0.02em; }}
  h2 {{ font-size: 1.25rem; margin: 2rem 0 .6rem; padding-top: 1.2rem; border-top: 1px solid #eadfcd; }}
  h3 {{ font-size: 1.05rem; margin: 1.2rem 0 .3rem; }}
  p {{ margin: .45rem 0 .8rem; }}
  a {{ color: #0b6b4f; }}
  table {{ width: 100%; border-collapse: collapse; margin: .8rem 0 1.2rem; font-size: .95rem; }}
  th, td {{ text-align: left; vertical-align: top; padding: .55rem .7rem; border-bottom: 1px solid #eadfcd; }}
  th {{ font: 600 .78rem/1.3 ui-sans-serif, system-ui, sans-serif; letter-spacing: .04em;
    text-transform: uppercase; color: #6d6458; }}
  code {{ font: .86em/1.4 ui-monospace, monospace; background: #f3ecdf; border-radius: 6px; padding: .05rem .35rem; }}
  ul {{ margin: .3rem 0 1rem; padding-left: 1.2rem; }}
  li {{ margin: .2rem 0; }}
  blockquote {{ margin: 1rem 0; padding: .8rem 1rem; background: #f7f1e4; border-radius: 10px; color: #4d463c; }}
  .quiet {{ color: #6d6458; font-size: .95rem; }}
  .kicker {{ margin: 0 0 .35rem; font: 600 .75rem/1.2 ui-sans-serif, system-ui, sans-serif;
    letter-spacing: .08em; text-transform: uppercase; color: #8a5a12; }}
  .versions {{ font: .9rem/1.4 ui-sans-serif, system-ui, sans-serif; color: #6d6458; }}
  .versions a {{ margin-right: .45rem; }}
  .versions a[aria-current="page"] {{ font-weight: 700; color: #1c1915; text-decoration: none; }}
  .spec {{ margin-top: 2rem; }}
  .spec pre {{ margin: 0; padding: 1rem 1.1rem; overflow: auto; border-radius: 12px;
    background: #172028; color: #e7eef2; }}
  .spec code {{ background: transparent; color: inherit; padding: 0; font-size: .82rem; line-height: 1.45; }}
</style>
</head>
<body>
<main>
<p class="kicker">FORGE · {html.escape(page_id)}</p>
{_version_banner(page_id, version, versions)}
{_markdown(human, page_id)}
{spec_block}
</main>
</body>
</html>
"""


def _version_banner(page_id: str, version: int, versions: list[int] | None) -> str:
    import html

    history = versions or [version]
    links = []
    for item in history:
        current = ' aria-current="page"' if item == version else ""
        links.append(
            f'<a href="/prd/{html.escape(page_id)}?v={item}"{current}>v{item}</a>'
        )
    count = len(history)
    label = "1 version" if count == 1 else f"{count} versions"
    return f'<p class="versions">{label} · showing v{int(version)} · {"".join(links)}</p>'


def _markdown(source: str, page_id: str) -> str:
    import html

    parts: list[str] = []
    paragraph: list[str] = []
    items: list[str] = []
    quote: list[str] = []
    table: list[list[str]] = []

    def inline(line: str) -> str:
        chunks: list[str] = []
        cursor = 0
        for match in re.finditer(r"`([^`]+)`", line):
            chunks.append(_inline_text(line[cursor:match.start()], page_id))
            chunks.append(f"<code>{html.escape(match.group(1))}</code>")
            cursor = match.end()
        chunks.append(_inline_text(line[cursor:], page_id))
        return "".join(chunks)

    def flush_paragraph() -> None:
        if paragraph:
            parts.append("<p>" + inline(" ".join(paragraph)) + "</p>")
            paragraph.clear()

    def flush_items() -> None:
        if items:
            parts.append("<ul>" + "".join(f"<li>{inline(item)}</li>" for item in items) + "</ul>")
            items.clear()

    def flush_quote() -> None:
        if quote:
            parts.append("<blockquote><p>" + inline(" ".join(quote)) + "</p></blockquote>")
            quote.clear()

    def flush_table() -> None:
        if not table:
            return
        head, body = table[0], table[1:]
        rendered = ["<table><thead><tr>"]
        rendered.extend(f"<th>{cell}</th>" for cell in head)
        rendered.append("</tr></thead><tbody>")
        for row in body:
            rendered.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>")
        rendered.append("</tbody></table>")
        parts.append("".join(rendered))
        table.clear()

    def flush_all() -> None:
        flush_paragraph()
        flush_items()
        flush_quote()
        flush_table()

    for raw in source.splitlines():
        line = raw.strip()
        if not line or line == "---":
            flush_all()
            continue
        if line.startswith("|"):
            flush_paragraph()
            flush_items()
            flush_quote()
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells and all(set(cell) <= {":", "-", " "} for cell in cells):
                continue
            table.append([inline(cell) for cell in cells])
            continue
        flush_table()
        if line.startswith("### "):
            flush_all()
            parts.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("## "):
            flush_all()
            parts.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("# "):
            flush_all()
            parts.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("- "):
            flush_paragraph()
            flush_quote()
            items.append(line[2:].strip())
        elif line.startswith("> "):
            flush_paragraph()
            flush_items()
            quote.append(line[2:].strip())
        else:
            flush_items()
            flush_quote()
            paragraph.append(line)
    flush_all()
    return "\n".join(parts)


def _inline_text(text: str, page_id: str) -> str:
    import html

    escaped = html.escape(text)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", escaped)

    def link(match: re.Match[str]) -> str:
        href = html.unescape(match.group(0))
        label = href
        if page_id and href.rstrip("/").endswith("/r/" + page_id):
            href = href[: href.rfind("/r/")] + "/prd/" + page_id
            label = "This PRD"
        return f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'

    return re.sub(r"https?://[^\s<]+", link, escaped)


def parse_prd(body: str) -> dict:
    human = _HUMAN.search(body or "")
    ai = _AI.search(body or "")
    if not human or not ai:
        raise ValueError("PRD is missing the human block or the AI spec block")
    fenced = _FENCE.search(ai.group(1))
    raw = fenced.group(1) if fenced else ai.group(1)
    loaded = yaml.safe_load(raw) or {}
    if not isinstance(loaded, dict) or "ai_execution_spec" not in loaded:
        raise ValueError("AI spec block is not the execution spec")
    return {"human_markdown": human.group(1).strip(), "ai_spec": loaded}


def _questions(lines: list[str], brief: str) -> str:
    if lines and lines[0] != brief.strip():
        noted = "None. The specification already describes the current behavior."
    else:
        noted = "Current application behavior was not separated from the proposed change."
    return "\n".join([
        "| Question | Critical |",
        "| :--- | :--- |",
        f"| {noted} | no |",
    ])


def _plain(value: str) -> str:
    return str(value).replace("\n", " ").strip()


def _yaml(value: str) -> str:
    return _plain(value).replace("\\", "").replace('"', "'")
