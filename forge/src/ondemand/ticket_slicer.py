"""Turn an approved AI spec into ordered tickets. The prose is not read."""

from __future__ import annotations


def slice_tickets(ai_spec: dict, prd_status: str) -> list[dict]:
    if prd_status != "APPROVED":
        raise ValueError(f"prd_status must be APPROVED, got {prd_status}")
    spec = (ai_spec or {}).get("ai_execution_spec") or {}
    steps = ((spec.get("ticket_slicing_plan") or {}).get("sequence_order") or [])
    criteria = list(spec.get("acceptance_criteria") or [])
    paths = list(((spec.get("architecture_and_scope") or {}).get("target_paths") or []))
    restricted = list(((spec.get("architecture_and_scope") or {}).get("restricted_paths") or []))
    qh_id = str(spec.get("qh_id") or "QH")
    if not steps:
        raise ValueError("AI spec has no sequence_order")
    tickets = []
    used_paths: set[str] = set()
    for index, step in enumerate(steps, start=1):
        layer = str(step.get("layer") or f"step-{index}")
        path = _path_for(paths, index, layer, used_paths)
        used_paths.add(path)
        ac_ids = _criteria_for(criteria, index, len(steps))
        key = f"{qh_id}-{index}"
        tickets.append({
            "ticket_key": key,
            "order_index": index,
            "title": f"[{index}/{len(steps)}] {step.get('goal') or layer}",
            "target_paths": [path],
            "restricted_paths": restricted,
            "acceptance_criteria_ids": ac_ids,
            "verification_cmd": "pytest -q",
            "layer": layer,
        })
    scopes = [tuple(item["target_paths"]) for item in tickets]
    if len(scopes) != len(set(scopes)):
        raise ValueError("ticket scopes overlap")
    return tickets


def _path_for(paths: list, index: int, layer: str, used: set[str]) -> str:
    if index - 1 < len(paths):
        chosen = str(paths[index - 1])
    else:
        base = str(paths[0]).rstrip("/") if paths else "forge/src/ondemand"
        chosen = f"{base}/{layer}"
    if chosen in used:
        chosen = f"{chosen}/{layer}"
    return chosen


def _criteria_for(criteria: list, index: int, count: int) -> list[str]:
    if not criteria:
        return []
    if index - 1 < len(criteria):
        return [str(criteria[index - 1].get("id"))]
    return [str(criteria[-1].get("id"))]
