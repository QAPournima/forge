"""Passing AI tests are kept in a folder named for the application.

The next validate on that application reads the folder first. A saved test that
fails is replaced, so the next run starts from the updated scenario.
"""

import json
import re
from pathlib import Path


def load_scenarios(root: Path, application: str) -> list[dict]:
    folder = Path(root) / _name(application)
    if not folder.is_dir():
        return []
    rows = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except ValueError:
            continue
        title = str(data.get("title") or "").strip()
        if title:
            rows.append({
                "id": str(data.get("id") or path.stem),
                "title": title,
                "priority": str(data.get("priority") or "P2"),
                "action": "generate",
            })
    return rows


def record(root: Path, application: str, rows: tuple | list, passed: bool) -> int:
    """Write each passing row. A failed row is written only when that file already exists."""
    folder = Path(root) / _name(application)
    folder.mkdir(parents=True, exist_ok=True)
    written = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "Untitled scenario")
        path = folder / f"{_slug(title)}.json"
        if passed:
            path.write_text(json.dumps({
                "id": str(row.get("id") or _slug(title)),
                "title": title,
                "priority": str(row.get("priority") or "P2"),
                "application": _name(application),
                "status": "passed",
            }))
            written += 1
        elif path.exists():
            try:
                data = json.loads(path.read_text())
            except ValueError:
                data = {"title": title}
            data["status"] = "replaced"
            data["body"] = f"Replaced after a failed run. {title}"
            path.write_text(json.dumps(data))
            written += 1
    return written


def _name(application: str) -> str:
    return application if re.fullmatch(r"[a-z0-9-]+", application or "") else "storefront"


def _slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "scenario"
