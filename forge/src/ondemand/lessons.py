"""A failed auto-mode run keeps a short lesson for the next pass."""

import json
import re
from pathlib import Path


def record(root: Path, application: str, text: str) -> None:
    lesson = " ".join((text or "").split())
    if not lesson:
        return
    folder = Path(root) / _name(application) / "lessons"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", lesson.lower()).strip("-")[:60] or "lesson"
    (folder / f"{slug}.json").write_text(json.dumps({"text": lesson[:300]}))


def lines(root: Path, application: str) -> list[str]:
    folder = Path(root) / _name(application) / "lessons"
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json")):
        try:
            text = str(json.loads(path.read_text()).get("text") or "").strip()
        except ValueError:
            continue
        if text:
            found.append(text)
    return found[-3:]


def _name(application: str) -> str:
    return application if re.fullmatch(r"[a-z0-9-]+", application or "") else "storefront"
