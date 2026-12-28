"""Independent stage queues. Each planet agent picks its own next eligible task."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from ondemand.catalog import MAX_TRANSIENT_FAILURES, stage_workers

STAGES = ("requirements", "planning", "development", "review", "qa", "reporting")
NEXT_STAGE = {
    "requirements": "planning",
    "planning": "development",
    "development": "review",
    "review": "qa",
    "qa": "reporting",
}
STAGE_LABELS = {
    "requirements": "Requirements",
    "planning": "Planning",
    "development": "Development",
    "review": "Review",
    "qa": "QA",
    "reporting": "Reporting",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Pipeline:
    """Scheduler for separate stage queues. A finished stage frees that agent at once."""

    def __init__(self, service, drain_on_dispatch: bool = True):
        self.service = service
        self.store = service.store
        self.drain_on_dispatch = drain_on_dispatch

    def enqueue_specification(self, row: dict, stage: str = "requirements") -> dict:
        public_id = str(row.get("brief") or f"QH-{row['id']}")
        return self.store.add_stage_task(
            "specification", int(row["id"]), public_id, stage,
            auto_mode=row.get("auto_mode"),
            organisation_id=row.get("organisation_id"),
            workspace_id=row.get("workspace_id"),
        )

    def enqueue_request(self, request, stage: str = "qa") -> dict:
        return self.store.add_stage_task(
            "request", int(request.id), request.public_id, stage,
            auto_mode=request.auto_mode,
            organisation_id=getattr(request, "organisation_id", None),
            workspace_id=getattr(request, "workspace_id", None),
        )

    def enqueue_development(self, row: dict, stage: str = "development") -> dict:
        return self.store.add_stage_task(
            "development", int(row["id"]), str(row.get("ticket") or f"DEV-{row['id']}"), stage,
            organisation_id=row.get("organisation_id"),
            workspace_id=row.get("workspace_id"),
        )

    def handoff(self, task: dict) -> dict | None:
        nxt = NEXT_STAGE.get(task["stage"])
        if not nxt:
            return None
        return self.store.add_stage_task(
            task["request_kind"], int(task["request_id"]), task["public_id"], nxt,
            auto_mode=task.get("auto_mode"),
            priority=int(task.get("priority") or 0),
            organisation_id=task.get("organisation_id"),
            workspace_id=task.get("workspace_id"),
        )

    def complete(self, task: dict, handoff: bool = True) -> None:
        self.store.update_stage_task(task["id"], status="completed", finished_at=_now())
        if handoff:
            self.handoff(task)

    def wait(self, task: dict) -> None:
        self.store.update_stage_task(task["id"], status="waiting")

    def fail(self, task: dict, error: str) -> None:
        retries = int(task.get("retry_count") or 0) + 1
        if retries <= MAX_TRANSIENT_FAILURES:
            self.store.update_stage_task(
                task["id"], status="queued", error=error, retry_count=retries, started_at=None,
            )
            return
        self.store.update_stage_task(
            task["id"], status="failed", error=error, retry_count=retries, finished_at=_now(),
        )

    def dispatch(self) -> None:
        if self.drain_on_dispatch:
            self.drain()
        else:
            self.dispatch_once()

    def drain(self) -> None:
        for _ in range(200):
            if not self.dispatch_once():
                return

    def dispatch_once(self) -> bool:
        """Each free worker takes one queued task. The next stage waits for the next cycle."""
        claimed = []
        for stage in STAGES:
            limit = stage_workers(stage)
            while True:
                task = self.store.claim_stage_task(stage, limit)
                if task is None:
                    break
                claimed.append(task)
        if self.drain_on_dispatch:
            for task in claimed:
                self.run_task(task)
        else:
            workers = [threading.Thread(target=self.run_task, args=(task,), daemon=True) for task in claimed]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
        return bool(claimed)

    def run_task(self, task: dict) -> None:
        try:
            runner = getattr(self.service, f"run_stage_{task['stage']}")
            runner(task)
        except Exception as exc:
            self.fail(task, str(exc) or "Stage failed")
            log = getattr(self.service, "log", None)
            if log is None:
                import logging
                log = logging.getLogger("ondemand")
            log.exception("stage task %s failed", task.get("id"))

    def recover(self) -> int:
        return self.store.recover_stage_tasks()
