"""QualityHub's copy of one canary run report: same content, QualityHub name and request id, this run only.

The canary's own report.html is never changed. The copy sits next to it so its relative
video, trace and download links keep working.
"""

import html
import re
from urllib.parse import quote

_TITLE = re.compile(r"<title>.*?</title>", re.S)
_SIDEBAR = re.compile(r'<aside class="sidebar">.*?</aside>', re.S)
_DOWNLOAD = re.compile(r'<a class="view-btn" href="download\.zip" download>')
_TRACE = re.compile(r'href="([^"/]+-trace\.zip)"')
_HEADING = re.compile(r'<h1 class="report-brand-name">[^<]*</h1>')
_RUN_NUMBER = re.compile(r'<span class="run-number">[^<]*</span>')
_META = re.compile(r'<p class="report-meta">([^<]*?)(?: &middot; Duration: [^<]*)?</p>')


def rebrand(page: str, public_id: str, subtitle: str, duration_seconds: int | None, scenarios: int | None,
            checks: int | None, status_url: str, details: list[str] | None = None,
            files_url: str | None = None) -> str | None:
    """None when the canary report no longer has the expected markers."""
    if not all(p.search(page) for p in (_TITLE, _SIDEBAR, _HEADING, _RUN_NUMBER, _META)):
        return None
    meta = [] if details else [subtitle]
    if duration_seconds:
        meta.append(f"Duration: {duration_seconds // 60}m {duration_seconds % 60}s")
    if scenarios and checks:
        meta.append(f"{checks} checks from {scenarios} scenarios")
    page = _TITLE.sub(f"<title>QualityHub — {public_id}</title>", page, count=1)
    page = _SIDEBAR.sub("", page, count=1)
    page = _DOWNLOAD.sub(lambda m: f'<a class="view-btn" href="{status_url}">Run summary</a>\n    {m.group(0)}',
                         page, count=1)
    if files_url:
        # The trace zip opens in Playwright's online viewer instead of downloading.
        page = _TRACE.sub(lambda m: f'href="https://trace.playwright.dev/?trace={quote(files_url + m.group(1), safe="")}"'
                                    ' target="_blank" rel="noopener"', page)
    page = _HEADING.sub('<h1 class="report-brand-name">QualityHub test report</h1>', page, count=1)
    page = _RUN_NUMBER.sub(f'<span class="run-number">{public_id}</span>', page, count=1)
    extra = "".join(f'<p class="report-meta">{html.escape(line)}</p>' for line in details or [])
    return _META.sub(lambda m: f'{extra}<p class="report-meta">{" &middot; ".join([m.group(1), *meta])}</p>',
                     page, count=1)
