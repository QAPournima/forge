"""Validate rules shared with the canary's ticket_ci (a test pins them equal): QualityHub never imports the AI client."""

import math

SPLIT_OVER_MINUTES = 45


def estimate_minutes(n_catalog_files: int, n_generated: int) -> float:
    return n_catalog_files * 2 + n_generated * 90 * 2 / 60 + min(3, n_generated) * 5


def needs_split(n_catalog_files: int, n_generated: int) -> bool:
    return estimate_minutes(n_catalog_files, n_generated) > SPLIT_OVER_MINUTES


def limit_status(limit: dict) -> str:
    reason = str((limit or {}).get("reason") or "").strip()
    if (limit or {}).get("kind") == "data":
        return f"Skipped: Limitation to run with data – please provide the required test data for testing ({reason})"
    return f"Skipped: Won't be able to cover this validation due to a limitation not reachable by the QA AI agent ({reason})"


def is_ai_row(row: dict) -> bool:
    return isinstance(row, dict) and not (row.get("test") or row.get("limit") or row.get("category") == "signal")


def ai_rows(scenarios: list) -> list[dict]:
    """Rows an AI-written test will cover, P1 first (the order qh_generate uses)."""
    return sorted((r for r in scenarios if is_ai_row(r)), key=lambda r: str(r.get("priority") or "P3"))


def split_ai_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    cut = math.ceil(len(rows) / 2)
    return rows[:cut], rows[cut:]


def limit_lines(scenarios: list) -> list[str]:
    """One line per row that is checked by hand: only that row stops, the rest runs."""
    return [f"{r['id'] + ' ' if r.get('id') else ''}{r.get('title') or 'Untitled scenario'}: {limit_status(r['limit'])}"
            for r in scenarios if isinstance(r, dict) and isinstance(r.get("limit"), dict)]
