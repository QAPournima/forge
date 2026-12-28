"""SQLite is the source of truth for this proof of concept."""

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from ondemand.catalog import APPLICATIONS, load_catalog
from ondemand.mobile_gate import JobPlan


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parent_status(statuses: list[str]) -> str | None:
    if any(status in ("queued", "running") for status in statuses):
        return None
    if statuses and all(status == "passed" for status in statuses):
        return "passed"
    if "failed" in statuses and "passed" in statuses:
        return "partially_passed"
    if "failed" in statuses:
        return "failed"
    if "passed" in statuses:
        return "partially_passed"
    if statuses and all(status == "skipped" for status in statuses):
        return "skipped"
    if "cancelled" in statuses:
        return "cancelled"
    return "failed"


@dataclass
class Request:
    id: int
    public_id: str
    requester: str
    status: str
    team: str
    application: str
    platforms: tuple
    areas: tuple
    environment: str
    test_type: str
    slack_channel: str
    form_message_ts: str
    permalink: str | None
    started_at: str | None = None
    finished_at: str | None = None
    thread_ts: str | None = None
    tests: tuple = ()
    plan_job_id: int | None = None
    plan_note: str | None = None
    plan_ticket: str | None = None
    plan_scenarios: int | None = None
    not_run: tuple = ()
    ai_rows: tuple = ()  # the planned rows an AI-written test covers in this run: {id, title, priority}
    ai_part: int | None = None  # 1 or 2 when a long plan is split into two runs
    auto_mode: str | None = None  # "1" runs the loop without approval; "retest" is the one automatic retest
    source: str | None = None

    @property
    def reply_ts(self) -> str:
        return self.thread_ts or self.form_message_ts


@dataclass
class Job:
    id: int
    request_id: int
    platform: str
    suite_id: str
    pool: str
    status: str
    pipeline_id: int | None
    pipeline_url: str | None
    retry_count: int
    failure_reason: str | None
    created_at: str | None = None
    result_json: str | None = None
    report_url: str | None = None
    cancel_requested_at: str | None = None


class Store:
    def __init__(self, path):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._init()

    def _init(self) -> None:
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY,
                public_id TEXT UNIQUE NOT NULL,
                requester TEXT NOT NULL,
                status TEXT NOT NULL,
                team TEXT NOT NULL,
                application TEXT NOT NULL,
                platforms TEXT NOT NULL,
                areas TEXT NOT NULL,
                environment TEXT NOT NULL,
                test_type TEXT NOT NULL,
                slack_channel TEXT NOT NULL,
                form_message_ts TEXT NOT NULL,
                permalink TEXT,
                started_at TEXT,
                finished_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS requests_form
                ON requests(slack_channel, form_message_ts);
            CREATE TABLE IF NOT EXISTS forms (
                slack_channel TEXT NOT NULL,
                message_ts TEXT NOT NULL,
                requester TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (slack_channel, message_ts)
            );
            CREATE TABLE IF NOT EXISTS watch_cursor (
                slack_channel TEXT PRIMARY KEY,
                last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS followers (
                request_id INTEGER NOT NULL,
                user_id TEXT NOT NULL,
                PRIMARY KEY (request_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY,
                slack_channel TEXT NOT NULL,
                message_ts TEXT NOT NULL,
                requester TEXT NOT NULL,
                text TEXT NOT NULL,
                pipeline_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS validate_forms (
                slack_channel TEXT NOT NULL,
                message_ts TEXT NOT NULL,
                requester TEXT NOT NULL,
                source_ts TEXT NOT NULL,
                source_text TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (slack_channel, message_ts)
            );
            CREATE TABLE IF NOT EXISTS specifications (
                id INTEGER PRIMARY KEY,
                requester TEXT NOT NULL,
                slack_channel TEXT NOT NULL,
                thread_ts TEXT NOT NULL,
                brief TEXT NOT NULL,
                mr_url TEXT,
                status TEXT NOT NULL,
                seen_ts TEXT,
                review_ts TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS developments (
                id INTEGER PRIMARY KEY,
                requester TEXT NOT NULL,
                slack_channel TEXT NOT NULL,
                thread_ts TEXT NOT NULL,
                ticket TEXT NOT NULL,
                summary TEXT NOT NULL,
                mr_url TEXT,
                status TEXT NOT NULL,
                seen_ts TEXT,
                review_ts TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS support_cases (
                id INTEGER PRIMARY KEY,
                requester TEXT NOT NULL,
                slack_channel TEXT NOT NULL,
                thread_ts TEXT NOT NULL,
                problem TEXT NOT NULL,
                account TEXT,
                test_data TEXT,
                steps TEXT NOT NULL,
                expected TEXT,
                actual TEXT,
                status TEXT NOT NULL,
                public_id TEXT,
                seen_ts TEXT,
                review_ts TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bugs (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL,
                requester TEXT NOT NULL,
                bug_key TEXT,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY,
                request_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                suite_id TEXT NOT NULL,
                pool TEXT NOT NULL,
                status TEXT NOT NULL,
                pipeline_id INTEGER,
                pipeline_url TEXT,
                retry_count INTEGER NOT NULL DEFAULT 0,
                failure_reason TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT
            );
        """)
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(jobs)")}
        for column in ("result_json", "report_url", "cancel_requested_at"):
            if column not in columns:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(requests)")}
        for column in ("thread_ts", "tests", "plan_job_id", "plan_note", "plan_ticket", "plan_scenarios", "not_run",
                       "ai_rows", "ai_part", "auto_mode", "source"):
            if column not in columns:
                self.conn.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT")
        for table in ("forms", "plans", "specifications", "validate_forms", "developments", "support_cases", "bugs"):
            table_columns = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            if table_columns and "source" not in table_columns:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN source TEXT")
        if "card_ts" not in {row["name"] for row in self.conn.execute("PRAGMA table_info(plans)")}:
            self.conn.execute("ALTER TABLE plans ADD COLUMN card_ts TEXT")
        if "closed_at" not in {row["name"] for row in self.conn.execute("PRAGMA table_info(forms)")}:
            self.conn.execute("ALTER TABLE forms ADD COLUMN closed_at TEXT")
        bug_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(bugs)")}
        for column in ("details", "seen_ts", "review_ts"):
            if column not in bug_columns:
                self.conn.execute(f"ALTER TABLE bugs ADD COLUMN {column} TEXT")
        spec_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(specifications)")}
        for column in ("auto_mode", "confluence_page_id", "confluence_version", "prd_status", "ticket_queue", "ai_spec"):
            if column not in spec_columns:
                self.conn.execute(f"ALTER TABLE specifications ADD COLUMN {column} TEXT")
        self.conn.commit()
        from ondemand.migrate import apply_migrations
        apply_migrations(self.conn)
        revision_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(specification_revisions)")}
        if revision_columns and "proposed_fix" not in revision_columns:
            self.conn.execute("ALTER TABLE specification_revisions ADD COLUMN proposed_fix TEXT")
            self.conn.commit()
        for table in ("requests", "specifications", "developments", "bugs", "support_cases"):
            table_columns = {row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")}
            if table_columns and "requester_name" not in table_columns:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN requester_name TEXT")
        ide_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(ide_messages)")}
        if ide_columns and "blocks" not in ide_columns:
            self.conn.execute("ALTER TABLE ide_messages ADD COLUMN blocks TEXT")
        self.conn.commit()

    def _default_tenant_locked(self) -> tuple[int | None, int | None]:
        org = self.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()
        if org is None:
            return None, None
        workspace = self.conn.execute(
            "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = 'default'",
            (org["id"],),
        ).fetchone()
        return org["id"], None if workspace is None else workspace["id"]

    def _request_tenant_locked(self, request_id: int) -> tuple[int | None, int | None, int | None]:
        row = self.conn.execute(
            "SELECT organisation_id, workspace_id, project_id FROM requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        if row is not None and row["organisation_id"] is not None:
            return row["organisation_id"], row["workspace_id"], row["project_id"]
        org_id, workspace_id = self._default_tenant_locked()
        project_id = None if row is None else row["project_id"]
        return org_id, workspace_id, project_id

    def by_form(self, channel: str, message_ts: str) -> Request | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM requests WHERE slack_channel = ? AND form_message_ts = ?",
                (channel, message_ts),
            ).fetchone()
        return self._request(row) if row else None

    def by_run(self, run_id: int) -> Request | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT r.* FROM requests r JOIN jobs j ON j.request_id = r.id WHERE j.pipeline_id = ?",
                (run_id,),
            ).fetchone()
        return self._request(row) if row else None

    def get(self, request_id: int) -> Request:
        with self._lock:
            row = self.conn.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()
        return self._request(row)

    def get_public(self, public_id: str) -> Request | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM requests WHERE public_id = ?", (public_id,)).fetchone()
        return self._request(row) if row else None

    def latest_matching(self, suite, since: str, platforms: list[str] | None = None,
                        application: str | None = None) -> Request | None:
        """The newest same-suite request that is queued, running, or finished after `since`.

        `platforms` is the list about to be stored. The canary suite's own platform is only the
        fallback for a caller that has not chosen yet.
        """
        chosen = [suite.platform] if platforms is None else list(platforms)
        app_id = application if application in APPLICATIONS else suite.application_id
        with self._lock:
            row = self.conn.execute(
                """SELECT * FROM requests
                   WHERE team = ? AND application = ? AND platforms = ? AND environment = ? AND test_type = ?
                     AND status != 'cancelled'
                     AND (status IN ('queued', 'running') OR finished_at >= ?)
                   ORDER BY id DESC LIMIT 1""",
                (suite.team_id, app_id, json.dumps(chosen),
                 suite.environment, suite.test_type, since),
            ).fetchone()
        return self._request(row) if row else None

    def add_validate_form(self, channel: str, message_ts: str, requester: str, source_ts: str, source_text: str,
                          source: str = "") -> None:
        with self._lock:
            org_id, workspace_id = self._default_tenant_locked()
            self.conn.execute(
                "INSERT OR REPLACE INTO validate_forms (slack_channel, message_ts, requester, source_ts, source_text, created_at, organisation_id, workspace_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (channel, message_ts, requester, source_ts, source_text, _now(), org_id, workspace_id, source or None),
            )
            self.conn.commit()

    def drop_validate_form(self, channel: str, message_ts: str) -> None:
        with self._lock:
            self.conn.execute(
                "DELETE FROM validate_forms WHERE slack_channel = ? AND message_ts = ?",
                (channel, message_ts),
            )
            self.conn.commit()

    def validate_form(self, channel: str, message_ts: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM validate_forms WHERE slack_channel = ? AND message_ts = ?",
                (channel, message_ts),
            ).fetchone()
        return dict(row) if row else None

    def add_form(self, channel: str, message_ts: str, requester: str, source: str = "") -> None:
        with self._lock:
            org_id, workspace_id = self._default_tenant_locked()
            self.conn.execute("INSERT OR REPLACE INTO forms (slack_channel, message_ts, requester, created_at, organisation_id, workspace_id, source) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?)", (channel, message_ts, requester, _now(), org_id, workspace_id, source or None))
            self.conn.commit()

    def form_source(self, channel: str, message_ts: str) -> str:
        with self._lock:
            row = self.conn.execute("SELECT source FROM forms WHERE slack_channel = ? AND message_ts = ?",
                                    (channel, message_ts)).fetchone()
        return str(row["source"] or "") if row else ""

    def form_channel(self, message_ts: str) -> str | None:
        with self._lock:
            for table, column in (
                ("forms", "message_ts"),
                ("validate_forms", "message_ts"),
                ("requests", "form_message_ts"),
            ):
                row = self.conn.execute(
                    f"SELECT slack_channel FROM {table} WHERE {column} = ? ORDER BY rowid DESC LIMIT 1",
                    (message_ts,),
                ).fetchone()
                if row and row["slack_channel"]:
                    return row["slack_channel"]
        return None

    def form_requester(self, channel: str, message_ts: str) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT requester FROM forms WHERE slack_channel = ? AND message_ts = ?",
                                    (channel, message_ts)).fetchone()
        return row["requester"] if row else None

    def close_form(self, channel: str, message_ts: str) -> Request | None:
        """Closes the form unless a request already started from it; returns that request instead."""
        with self._lock:
            started = self.conn.execute("SELECT * FROM requests WHERE slack_channel = ? AND form_message_ts = ?",
                                        (channel, message_ts)).fetchone()
            if started:
                return self._request(started)
            # Forms posted without a requester have no row yet.
            org_id, workspace_id = self._default_tenant_locked()
            self.conn.execute("INSERT INTO forms (slack_channel, message_ts, requester, created_at, closed_at, organisation_id, workspace_id) "
                              "VALUES (?, ?, '', ?, ?, ?, ?) ON CONFLICT DO UPDATE SET closed_at = "
                              "COALESCE(closed_at, excluded.closed_at)",
                              (channel, message_ts, _now(), _now(), org_id, workspace_id))
            self.conn.commit()
        return None

    def form_closed(self, channel: str, message_ts: str) -> bool:
        with self._lock:
            return self._closed(channel, message_ts)

    def _closed(self, channel: str, message_ts: str) -> bool:
        row = self.conn.execute("SELECT closed_at FROM forms WHERE slack_channel = ? AND message_ts = ?",
                                (channel, message_ts)).fetchone()
        return bool(row and row["closed_at"])

    def watch_cursor(self, channel: str) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT last_seen FROM watch_cursor WHERE slack_channel = ?",
                                    (channel,)).fetchone()
        return row["last_seen"] if row else None

    def set_watch_cursor(self, channel: str, last_seen: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO watch_cursor VALUES (?, ?)", (channel, last_seen))
            self.conn.commit()

    def add_plan(self, channel: str, message_ts: str, requester: str, text: str, pipeline_id: int, source: str = "") -> int:
        with self._lock:
            org_id, workspace_id = self._default_tenant_locked()
            cursor = self.conn.execute("INSERT INTO plans (slack_channel, message_ts, requester, text, pipeline_id,"
                                       " status, created_at, organisation_id, workspace_id, source) VALUES (?, ?, ?, ?, ?, 'planning', ?, ?, ?, ?)",
                                       (channel, message_ts, requester, text, pipeline_id, _now(), org_id, workspace_id, source or None))
            self.conn.commit()
            return cursor.lastrowid

    def set_plan_card(self, plan_id: int, ts: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE plans SET card_ts = ? WHERE id = ?", (ts, plan_id))
            self.conn.commit()

    def plans_since(self, requester: str, since: str) -> int:
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM plans WHERE requester = ? AND created_at >= ?",
                                     (requester, since)).fetchone()[0]

    def planning(self) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self.conn.execute("SELECT * FROM plans WHERE status = 'planning'")]

    def add_bug(self, request_id: int, requester: str) -> dict:
        with self._lock:
            existing = self.conn.execute("SELECT * FROM bugs WHERE request_id = ?", (request_id,)).fetchone()
            if existing:
                return dict(existing)
            org_id, workspace_id, project_id = self._request_tenant_locked(request_id)
            source_row = self.conn.execute(
                "SELECT source, slack_channel FROM requests WHERE id = ?", (request_id,)
            ).fetchone()
            source = ""
            if source_row is not None:
                source = str(source_row["source"] or "")
                channel = str(source_row["slack_channel"] or "")
                if not source and channel.startswith("WORKSPACE"):
                    source = "workspace"
                elif not source and channel == "IDE":
                    source = "ide"
                elif not source and channel:
                    source = "slack"
            cursor = self.conn.execute(
                "INSERT INTO bugs (request_id, requester, status, created_at, organisation_id, workspace_id, project_id, source) "
                "VALUES (?, ?, 'offered', ?, ?, ?, ?, ?)",
                (request_id, requester, _now(), org_id, workspace_id, project_id, source or None),
            )
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM bugs WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)

    def bug(self, request_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM bugs WHERE request_id = ?", (request_id,)).fetchone()
        return dict(row) if row else None

    def set_bug(self, bug_id: int, status: str, bug_key: str | None = None) -> None:
        with self._lock:
            if bug_key is None:
                self.conn.execute("UPDATE bugs SET status = ? WHERE id = ?", (status, bug_id))
            else:
                self.conn.execute("UPDATE bugs SET status = ?, bug_key = ? WHERE id = ?", (status, bug_key, bug_id))
            self.conn.commit()

    def update_bug(self, bug_id: int, **fields) -> None:
        allowed = {"status", "bug_key", "details", "seen_ts", "review_ts", "reviewed_by", "reviewed_at", "review_decision"}
        pairs = [(key, value) for key, value in fields.items() if key in allowed]
        if not pairs:
            return
        sql = ", ".join(f"{key} = ?" for key, _value in pairs)
        with self._lock:
            self.conn.execute(f"UPDATE bugs SET {sql} WHERE id = ?", [value for _key, value in pairs] + [bug_id])
            self.conn.commit()

    def bugs_awaiting_review(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM bugs WHERE status IN ('review_findings', 'review_fix', 'review_mr', "
                "'note_findings', 'note_fix', 'note_mr', 'offer_validate') ORDER BY id",
            ).fetchall()
        return [dict(row) for row in rows]

    def open_fix(self, requester: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM bugs WHERE requester = ? AND status IN "
                "('fixing', 'review_findings', 'review_fix', 'review_mr', "
                "'note_findings', 'note_fix', 'note_mr', 'offer_validate') ORDER BY id DESC LIMIT 1",
                (requester,),
            ).fetchone()
        return dict(row) if row else None

    def add_development(self, requester: str, channel: str, thread_ts: str, ticket: str, summary: str,
                         limit: int | None = None, open_statuses: tuple[str, ...] = (),
                         spec_statuses: tuple[str, ...] = ()) -> dict | None:
        with self._lock:
            status = "plan"
            if limit is not None and (open_statuses or spec_statuses):
                if self._busy_locked(spec_statuses, open_statuses) >= limit:
                    status = "queued"
            org_id, workspace_id = self._default_tenant_locked()
            cursor = self.conn.execute(
                "INSERT INTO developments (requester, slack_channel, thread_ts, ticket, summary, status, created_at, organisation_id, workspace_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (requester, channel, thread_ts, ticket, summary, status, _now(), org_id, workspace_id,
                 "workspace" if str(channel).startswith("WORKSPACE") else ("ide" if channel == "IDE" else ("slack" if channel else None))),
            )
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM developments WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)

    def add_support_case(self, requester: str, channel: str, thread_ts: str, case: dict,
                         status: str, public_id: str) -> dict:
        steps = json.dumps(list(case.get("steps") or []))
        with self._lock:
            cursor = self.conn.execute(
                """INSERT INTO support_cases (
                    requester, slack_channel, thread_ts, problem, account, test_data, steps,
                    expected, actual,                     status, public_id, created_at, organisation_id, workspace_id, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    requester, channel, thread_ts, case.get("problem") or "", case.get("account") or "",
                    case.get("test_data") or "", steps, case.get("expected") or "", case.get("actual") or "",
                    status, public_id, _now(), *self._default_tenant_locked(),
                    "workspace" if str(channel).startswith("WORKSPACE") else ("ide" if channel == "IDE" else ("slack" if channel else None)),
                ),
            )
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM support_cases WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return self._support(row)

    def support_case(self, case_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM support_cases WHERE id = ?", (case_id,)).fetchone()
        return self._support(row) if row else None

    def support_awaiting_details(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM support_cases WHERE status = 'needs_details' ORDER BY id",
            ).fetchall()
        return [self._support(row) for row in rows]

    def update_support_case(self, case_id: int, **fields) -> None:
        allowed = {"problem", "account", "test_data", "steps", "expected", "actual", "status", "public_id", "seen_ts", "review_ts"}
        pairs = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "steps" and not isinstance(value, str):
                value = json.dumps(list(value or []))
            pairs.append((key, value))
        if not pairs:
            return
        sql = ", ".join(f"{key} = ?" for key, _value in pairs)
        with self._lock:
            self.conn.execute(f"UPDATE support_cases SET {sql} WHERE id = ?", [value for _key, value in pairs] + [case_id])
            self.conn.commit()

    def _support(self, row) -> dict:
        data = dict(row)
        try:
            data["steps"] = json.loads(data.get("steps") or "[]")
        except ValueError:
            data["steps"] = []
        return data

    def add_specification(self, requester: str, channel: str, thread_ts: str, brief: str,
                           limit: int | None = None, open_statuses: tuple[str, ...] = (),
                           status: str = "prd", source: str = "") -> dict | None:
        with self._lock:
            if limit is not None:
                marks = ",".join("?" * len(open_statuses))
                open_count = self.conn.execute(
                    f"SELECT COUNT(*) AS n FROM specifications WHERE status IN ({marks})",
                    open_statuses,
                ).fetchone()["n"]
                if open_count >= limit:
                    return None
            org_id, workspace_id = self._default_tenant_locked()
            cursor = self.conn.execute(
                "INSERT INTO specifications (requester, slack_channel, thread_ts, brief, status, created_at, organisation_id, workspace_id, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (requester, channel, thread_ts, brief, status, _now(), org_id, workspace_id, source or None),
            )
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM specifications WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)

    def specification_by_thread(self, thread_ts: str) -> dict | None:
        if not thread_ts:
            return None
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE thread_ts = ? ORDER BY id DESC LIMIT 1",
                (thread_ts,),
            ).fetchone()
        return dict(row) if row else None

    def specification(self, spec_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM specifications WHERE id = ?", (spec_id,)).fetchone()
        return dict(row) if row else None

    def set_requester_name(self, table: str, row_id: int, name: str) -> None:
        if table not in {"requests", "specifications", "developments", "bugs", "support_cases"}:
            return
        cleaned = (name or "").strip()
        if not cleaned:
            return
        with self._lock:
            self.conn.execute(
                f"UPDATE {table} SET requester_name = ? WHERE id = ?",
                (cleaned, row_id),
            )
            self.conn.commit()

    def update_specification(self, spec_id: int, **fields) -> None:
        allowed = {
            "status", "mr_url", "seen_ts", "review_ts", "auto_mode",
            "confluence_page_id", "confluence_version", "prd_status", "ticket_queue", "ai_spec", "jira_id",
            "finished_at", "approver", "approved_at", "requester_name",
        }
        pairs = [(key, value) for key, value in fields.items() if key in allowed]
        if not pairs:
            return
        sql = ", ".join(f"{key} = ?" for key, _value in pairs)
        with self._lock:
            self.conn.execute(
                f"UPDATE specifications SET {sql} WHERE id = ?",
                [value for _key, value in pairs] + [spec_id],
            )
            self.conn.commit()

    def save_specification_revision(
        self,
        specification_id: int,
        version: int,
        *,
        status: str = "",
        requested_by: str = "",
        change_note: str = "",
        approved_by: str = "",
        proposed_fix: str = "",
        created_at: str = "",
    ) -> None:
        stamp = created_at or datetime.now(timezone.utc).isoformat()
        with self._lock:
            self.conn.execute(
                """INSERT INTO specification_revisions (
                    specification_id, version, status, requested_by, change_note, approved_by, proposed_fix, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(specification_id, version) DO UPDATE SET
                    status = excluded.status,
                    requested_by = CASE WHEN excluded.requested_by != '' THEN excluded.requested_by ELSE specification_revisions.requested_by END,
                    change_note = CASE WHEN excluded.change_note != '' THEN excluded.change_note ELSE specification_revisions.change_note END,
                    approved_by = CASE WHEN excluded.approved_by != '' THEN excluded.approved_by ELSE specification_revisions.approved_by END,
                    proposed_fix = CASE WHEN excluded.proposed_fix != '' THEN excluded.proposed_fix ELSE specification_revisions.proposed_fix END
                """,
                (specification_id, int(version), status, requested_by, change_note, approved_by, proposed_fix, stamp),
            )
            self.conn.commit()

    def specification_revisions(self, specification_id: int) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                """SELECT * FROM specification_revisions
                   WHERE specification_id = ? ORDER BY version""",
                (specification_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def specifications_with_status(self, statuses: tuple[str, ...]) -> list[dict]:
        if not statuses:
            return []
        marks = ",".join("?" * len(statuses))
        with self._lock:
            rows = self.conn.execute(
                f"SELECT * FROM specifications WHERE status IN ({marks}) ORDER BY id",
                statuses,
            ).fetchall()
        return [dict(row) for row in rows]

    def specifications_awaiting(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM specifications WHERE status IN "
                "('prd', 'WAITING_PRD_APPROVAL', 'tickets', 'code', 'note_prd', 'note_tickets', 'note_code', 'offer_qa', 'auto') ORDER BY id",
            ).fetchall()
        return [dict(row) for row in rows]

    def open_specification(self, requester: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE requester = ? AND status IN "
                "('prd', 'WAITING_PRD_APPROVAL', 'tickets', 'code', 'note_prd', 'note_tickets', 'note_code', 'offer_qa', 'auto') "
                "ORDER BY id DESC LIMIT 1",
                (requester,),
            ).fetchone()
        return dict(row) if row else None

    def specification_by_review(self, review_ts: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE review_ts = ? ORDER BY id DESC LIMIT 1",
                (review_ts,),
            ).fetchone()
        return dict(row) if row else None

    def development(self, dev_id: int) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM developments WHERE id = ?", (dev_id,)).fetchone()
        return dict(row) if row else None

    def update_development(self, dev_id: int, **fields) -> None:
        allowed = {"status", "summary", "mr_url", "seen_ts", "review_ts"}
        pairs = [(key, value) for key, value in fields.items() if key in allowed]
        if not pairs:
            return
        sql = ", ".join(f"{key} = ?" for key, _value in pairs)
        with self._lock:
            self.conn.execute(
                f"UPDATE developments SET {sql} WHERE id = ?",
                [value for _key, value in pairs] + [dev_id],
            )
            self.conn.commit()

    def agents_busy(self, spec_statuses: tuple[str, ...], dev_statuses: tuple[str, ...]) -> int:
        with self._lock:
            return self._busy_locked(spec_statuses, dev_statuses)

    def _busy_locked(self, spec_statuses: tuple[str, ...], dev_statuses: tuple[str, ...]) -> int:
        total = 0
        if spec_statuses:
            marks = ",".join("?" * len(spec_statuses))
            total += self.conn.execute(
                f"SELECT COUNT(*) AS n FROM specifications WHERE status IN ({marks})",
                spec_statuses,
            ).fetchone()["n"]
            extra = tuple(
                status for status in ("tickets", "code", "offer_qa")
                if status not in spec_statuses
            )
            if extra:
                extra_marks = ",".join("?" * len(extra))
                total += self.conn.execute(
                    f"""SELECT COUNT(*) AS n FROM specifications
                        WHERE auto_mode = '1' AND status IN ({extra_marks})""",
                    extra,
                ).fetchone()["n"]
        if dev_statuses:
            marks = ",".join("?" * len(dev_statuses))
            total += self.conn.execute(
                f"SELECT COUNT(*) AS n FROM developments WHERE status IN ({marks})",
                dev_statuses,
            ).fetchone()["n"]
        return int(total)

    def claim_specification(self, spec_id: int, limit: int, auto: bool,
                            spec_statuses: tuple[str, ...], dev_statuses: tuple[str, ...]) -> tuple[str, dict | None]:
        """Take an agent for this specification, or queue it. The check and the write are one step."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE id = ?", (spec_id,),
            ).fetchone()
            if row is None:
                self.conn.commit()
                return "missing", None
            if row["status"] == "queued":
                self.conn.commit()
                return "queued", dict(row)
            if row["status"] != "choose":
                self.conn.commit()
                return "started", dict(row)
            if self._busy_locked(spec_statuses, dev_statuses) >= limit:
                mode = "1" if auto else None
                self.conn.execute(
                    "UPDATE specifications SET status = 'queued', auto_mode = ? WHERE id = ?",
                    (mode, spec_id),
                )
                self.conn.commit()
                updated = self.conn.execute(
                    "SELECT * FROM specifications WHERE id = ?", (spec_id,),
                ).fetchone()
                return "queued", dict(updated)
            mode = "1" if auto else None
            status = "auto" if auto else "prd"
            self.conn.execute(
                "UPDATE specifications SET status = ?, auto_mode = ? WHERE id = ?",
                (status, mode, spec_id),
            )
            self.conn.commit()
            updated = self.conn.execute(
                "SELECT * FROM specifications WHERE id = ?", (spec_id,),
            ).fetchone()
        return "run", dict(updated)

    def thread_has_active_request(self, thread_ts: str, except_id: int | None = None) -> bool:
        if not thread_ts:
            return False
        with self._lock:
            rows = self.conn.execute(
                "SELECT id, status FROM requests WHERE thread_ts = ?",
                (thread_ts,),
            ).fetchall()
        return any(
            row["id"] != except_id and row["status"] in ("queued", "running")
            for row in rows
        )

    def specification_queue_position(self, spec_id: int) -> int:
        with self._lock:
            ahead = self.conn.execute(
                "SELECT COUNT(*) AS n FROM specifications WHERE status = 'queued' AND id <= ?",
                (spec_id,),
            ).fetchone()["n"]
        return int(ahead)

    def oldest_queued_specification(self) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE status = 'queued' ORDER BY created_at, id LIMIT 1",
            ).fetchone()
        return dict(row) if row else None

    def promote_queued_specification(self, limit: int, spec_statuses: tuple[str, ...],
                                     dev_statuses: tuple[str, ...] = ()) -> dict | None:
        """Start the oldest queued specification when an agent is free."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            if self._busy_locked(spec_statuses, dev_statuses) >= limit:
                self.conn.commit()
                return None
            row = self.conn.execute(
                "SELECT * FROM specifications WHERE status = 'queued' ORDER BY created_at, id LIMIT 1",
            ).fetchone()
            if row is None:
                self.conn.commit()
                return None
            status = "auto" if row["auto_mode"] == "1" else "prd"
            self.conn.execute(
                "UPDATE specifications SET status = ? WHERE id = ? AND status = 'queued'",
                (status, row["id"]),
            )
            self.conn.commit()
            updated = self.conn.execute(
                "SELECT * FROM specifications WHERE id = ?", (row["id"],),
            ).fetchone()
        return dict(updated) if updated else None

    def oldest_queued_development(self) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM developments WHERE status = 'queued' ORDER BY created_at, id LIMIT 1",
            ).fetchone()
        return dict(row) if row else None

    def development_queue_position(self, dev_id: int) -> int:
        with self._lock:
            ahead = self.conn.execute(
                "SELECT COUNT(*) AS n FROM developments WHERE status = 'queued' AND id <= ?",
                (dev_id,),
            ).fetchone()["n"]
        return int(ahead)

    def promote_queued_development(self, limit: int, open_statuses: tuple[str, ...],
                                   spec_statuses: tuple[str, ...] = ()) -> dict | None:
        """Start the oldest queued development when fewer than `limit` agents are busy."""
        if not open_statuses:
            return None
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            if self._busy_locked(spec_statuses, open_statuses) >= limit:
                self.conn.commit()
                return None
            row = self.conn.execute(
                "SELECT * FROM developments WHERE status = 'queued' ORDER BY id LIMIT 1",
            ).fetchone()
            if row is None:
                self.conn.commit()
                return None
            self.conn.execute(
                "UPDATE developments SET status = 'plan' WHERE id = ? AND status = 'queued'",
                (row["id"],),
            )
            self.conn.commit()
            updated = self.conn.execute(
                "SELECT * FROM developments WHERE id = ?", (row["id"],),
            ).fetchone()
        return dict(updated) if updated else None

    def developments_awaiting(self) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM developments WHERE status IN "
                "('plan', 'change', 'note_plan', 'note_change', 'offer_test') ORDER BY id",
            ).fetchall()
        return [dict(row) for row in rows]

    def open_development(self, requester: str) -> dict | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM developments WHERE requester = ? AND status IN "
                "('plan', 'change', 'note_plan', 'note_change', 'offer_test') ORDER BY id DESC LIMIT 1",
                (requester,),
            ).fetchone()
        return dict(row) if row else None

    def finish_plan(self, plan_id: int, status: str) -> None:
        with self._lock:
            self.conn.execute("UPDATE plans SET status = ? WHERE id = ?", (status, plan_id))
            self.conn.commit()

    def add_follower(self, request_id: int, user_id: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO followers (request_id, user_id) VALUES (?, ?)",
                              (request_id, user_id))
            self.conn.commit()

    def followers(self, request_id: int) -> list[str]:
        with self._lock:
            rows = self.conn.execute("SELECT user_id FROM followers WHERE request_id = ? ORDER BY rowid",
                                     (request_id,)).fetchall()
        return [row["user_id"] for row in rows]

    def job(self, job_id: int) -> Job | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job(row) if row else None

    def create(self, requester: str, channel: str, form_ts: str, permalink: str, suite, thread_ts: str | None = None,
               tests: tuple = (), plan_job_id: int | None = None, plan_note: str | None = None,
               plan_ticket: str | None = None, plan_scenarios: int | None = None,
               not_run: tuple = (), ai_rows: tuple = (), ai_part: int | None = None,
               jobs: tuple[JobPlan, ...] | None = None, application: str | None = None,
               team: str | None = None, auto_mode: str | None = None, source: str | None = None) -> Request | None:
        """None when the form was closed, checked under the same lock as close_form."""
        with self._lock:
            existing = self.conn.execute(
                "SELECT * FROM requests WHERE slack_channel = ? AND form_message_ts = ?",
                (channel, form_ts),
            ).fetchone()
            if existing:
                return self._request(existing)
            if self._closed(channel, form_ts):
                return None
            next_id = self.conn.execute("SELECT COALESCE(MAX(id), 1000) + 1 AS n FROM requests").fetchone()["n"]
            public_id = f"QH-{next_id}"
            now = _now()
            app_id = application if application in APPLICATIONS else suite.application_id
            team_id = team if team in load_catalog().get("teams", {}) else suite.team_id
            org_id, workspace_id = self._default_tenant_locked()
            try:
                self.conn.execute(
                    """INSERT INTO requests (
                        id, public_id, requester, status, team, application, platforms, areas,
                        environment, test_type, slack_channel, form_message_ts, permalink, created_at,
                        thread_ts, tests, plan_job_id, plan_note, plan_ticket, plan_scenarios, not_run,
                        ai_rows, ai_part, auto_mode, organisation_id, workspace_id, source
                    ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        next_id, public_id, requester, team_id, app_id,
                        json.dumps([job.platform for job in jobs] if jobs is not None else [suite.platform]),
                        json.dumps([suite.area_id]),
                        suite.environment, suite.test_type, channel, form_ts, permalink, now,
                        thread_ts, json.dumps(list(tests)), str(plan_job_id) if plan_job_id else None, plan_note,
                        plan_ticket, None if plan_scenarios is None else str(plan_scenarios), json.dumps(list(not_run)),
                        json.dumps(list(ai_rows)), str(ai_part) if ai_part else None, auto_mode,
                        org_id, workspace_id, source or None,
                    ),
                )
                self._insert_jobs_locked(next_id, suite, jobs, now)
                if jobs is not None:
                    self._set_parent_locked(next_id, now)
                self.conn.commit()
            except sqlite3.IntegrityError:
                self.conn.rollback()
                row = self.conn.execute(
                    "SELECT * FROM requests WHERE slack_channel = ? AND form_message_ts = ?",
                    (channel, form_ts),
                ).fetchone()
                return self._request(row)
            row = self.conn.execute("SELECT * FROM requests WHERE id = ?", (next_id,)).fetchone()
        return self._request(row)

    def part_one(self, thread_ts: str, plan_job_id: int) -> Request | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM requests WHERE thread_ts = ? AND plan_job_id = ? AND ai_part = '1'",
                                    (thread_ts, str(plan_job_id))).fetchone()
        return self._request(row) if row else None

    def jobs(self, request_id: int) -> list[Job]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE request_id = ? ORDER BY id", (request_id,)
            ).fetchall()
        return [self._job(row) for row in rows]

    def jobs_for_public(self, public_id: str) -> list[Job]:
        request = self.get_public(public_id)
        if request is None:
            return []
        return self.jobs(request.id)

    def queue_position(self, job_id: int, pool: str) -> int:
        with self._lock:
            ahead = self.conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE pool = ? AND status = 'queued' AND id < ?",
                (pool, job_id),
            ).fetchone()["n"]
        return ahead + 1

    def claim_next(self, pool: str, limit: int) -> Job | None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            running = self.conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE pool = ? AND status = 'running'",
                (pool,),
            ).fetchone()["n"]
            if running >= limit:
                self.conn.commit()
                return None
            row = self.conn.execute(
                """SELECT jobs.id FROM jobs
                   JOIN requests ON requests.id = jobs.request_id
                   WHERE jobs.pool = ? AND jobs.status = 'queued'
                     AND NOT (
                       requests.ai_part = '2'
                       AND EXISTS (
                         SELECT 1 FROM requests earlier
                         WHERE earlier.plan_job_id = requests.plan_job_id
                           AND earlier.plan_job_id IS NOT NULL
                           AND earlier.ai_part = '1'
                           AND earlier.status IN ('queued', 'running')
                       )
                     )
                   ORDER BY jobs.created_at, jobs.id LIMIT 1""",
                (pool,),
            ).fetchone()
            if row is None:
                self.conn.commit()
                return None
            now = _now()
            updated = self.conn.execute(
                "UPDATE jobs SET status = 'running', started_at = ? WHERE id = ? AND status = 'queued'",
                (now, row["id"]),
            )
            self.conn.commit()
            if updated.rowcount != 1:
                return None
            claimed = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        return self._job(claimed)

    def attach_pipeline(self, job_id: int, pipeline_id: int, pipeline_url: str) -> None:
        now = _now()
        with self._lock:
            self.conn.execute(
                "UPDATE jobs SET pipeline_id = ?, pipeline_url = ? WHERE id = ?",
                (pipeline_id, pipeline_url, job_id),
            )
            self.conn.execute(
                """UPDATE requests
                   SET status = 'running', started_at = COALESCE(started_at, ?)
                   WHERE id = (SELECT request_id FROM jobs WHERE id = ?)""",
                (now, job_id),
            )
            self.conn.commit()

    def record_transient_failure(self, job_id: int, reason: str, limit: int) -> str:
        """Requeue one job until `limit` transient failures, then fail it through the parent rollup.

        A requeued job is queued, so the rollup leaves the parent as it is while any job is still
        queued or running. It does not copy this job's queued status onto the request.
        """
        with self._lock:
            current = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            count = current["retry_count"] + 1
            if count > limit:
                self._fail_locked(job_id, reason, count)
                outcome = "failed"
            else:
                self.conn.execute(
                    "UPDATE jobs SET status = 'queued', retry_count = ?, failure_reason = ? WHERE id = ?",
                    (count, reason, job_id),
                )
                self._set_parent_locked(current["request_id"], _now())
                outcome = "queued"
            self.conn.commit()
        return outcome

    def fail(self, job_id: int, reason: str) -> None:
        with self._lock:
            current = self.conn.execute(
                "SELECT retry_count FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            self._fail_locked(job_id, reason, current["retry_count"])
            self.conn.execute(
                "UPDATE jobs SET result_json = ? WHERE id = ?",
                ('{"passed": 0, "scenarios": []}', job_id),
            )
            self.conn.commit()

    def _fail_locked(self, job_id: int, reason: str, retry_count: int) -> None:
        now = _now()
        self.conn.execute(
            """UPDATE jobs
               SET status = 'failed', failure_reason = ?, retry_count = ?, finished_at = ?
               WHERE id = ?""",
            (reason, retry_count, now, job_id),
        )
        request_id = self.conn.execute(
            "SELECT request_id FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()["request_id"]
        self._set_parent_locked(request_id, now)

    def _insert_jobs_locked(self, request_id: int, suite, jobs: tuple[JobPlan, ...] | None, now: str) -> None:
        org_id, workspace_id, project_id = self._request_tenant_locked(request_id)
        if jobs is None:
            self.conn.execute(
                """INSERT INTO jobs (
                    request_id, platform, suite_id, pool, status, retry_count, created_at,
                    organisation_id, workspace_id, project_id
                ) VALUES (?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)""",
                (request_id, suite.platform, suite.area_id, suite.pool, now, org_id, workspace_id, project_id),
            )
            return
        for job in jobs:
            if job.status == "skipped":
                self.conn.execute(
                    """INSERT INTO jobs (
                        request_id, platform, suite_id, pool, status, retry_count,
                        failure_reason, created_at, finished_at, organisation_id, workspace_id, project_id
                    ) VALUES (?, ?, ?, ?, 'skipped', 0, ?, ?, ?, ?, ?, ?)""",
                    (request_id, job.platform, suite.area_id, job.pool, job.reason, now, now,
                     org_id, workspace_id, project_id),
                )
            else:
                self.conn.execute(
                    """INSERT INTO jobs (
                        request_id, platform, suite_id, pool, status, retry_count, created_at,
                        organisation_id, workspace_id, project_id
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)""",
                    (request_id, job.platform, suite.area_id, job.pool, job.status, now,
                     org_id, workspace_id, project_id),
                )

    def _set_parent_locked(self, request_id: int, now: str) -> None:
        rows = self.conn.execute(
            "SELECT status FROM jobs WHERE request_id = ?", (request_id,)
        ).fetchall()
        status = parent_status([row["status"] for row in rows])
        if status is None:
            return
        self.conn.execute(
            "UPDATE requests SET status = ?, finished_at = ? WHERE id = ?",
            (status, now, request_id),
        )

    def queued_jobs(self, pool: str) -> list[Job]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE pool = ? AND status = 'queued' ORDER BY created_at, id", (pool,)
            ).fetchall()
        return [self._job(row) for row in rows]

    def requeue_unstarted(self) -> int:
        """Jobs claimed but never started (service stopped in between) go back to the queue."""
        with self._lock:
            n = self.conn.execute(
                "UPDATE jobs SET status = 'queued', started_at = NULL WHERE status = 'running' AND pipeline_id IS NULL"
            ).rowcount
            self.conn.commit()
        return n

    def running_with_pipeline(self) -> list[Job]:
        with self._lock:
            rows = self.conn.execute(
                """SELECT * FROM jobs
                   WHERE status = 'running' AND pipeline_id IS NOT NULL
                   ORDER BY id"""
            ).fetchall()
        return [self._job(row) for row in rows]

    def complete(self, job_id: int, status: str, result_json: str | None = None,
                 report_url: str | None = None, reason: str | None = None) -> bool:
        now = _now()
        with self._lock:
            updated = self.conn.execute(
                """UPDATE jobs
                   SET status = ?, finished_at = ?, result_json = ?, report_url = ?,
                       failure_reason = COALESCE(?, failure_reason)
                   WHERE id = ? AND status = 'running'""",
                (status, now, result_json, report_url, reason, job_id),
            )
            if updated.rowcount != 1:
                self.conn.commit()
                return False
            request_id = self.conn.execute(
                "SELECT request_id FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()["request_id"]
            self._set_parent_locked(request_id, now)
            self.conn.commit()
        return True

    def mark_cancelling(self, job_id: int) -> None:
        with self._lock:
            self.conn.execute("UPDATE jobs SET cancel_requested_at = COALESCE(cancel_requested_at, ?) WHERE id = ?",
                              (_now(), job_id))
            self.conn.commit()

    def cancel_queued(self, job_id: int) -> bool:
        now = _now()
        with self._lock:
            updated = self.conn.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE id = ? AND status = 'queued'",
                (now, job_id),
            )
            if updated.rowcount == 1:
                request_id = self.conn.execute(
                    "SELECT request_id FROM jobs WHERE id = ?", (job_id,)
                ).fetchone()["request_id"]
                self._set_parent_locked(request_id, now)
            self.conn.commit()
        return updated.rowcount == 1

    def _request(self, row) -> Request:
        return Request(
            id=row["id"],
            public_id=row["public_id"],
            requester=row["requester"],
            status=row["status"],
            team=row["team"],
            application=row["application"],
            platforms=tuple(json.loads(row["platforms"])),
            areas=tuple(json.loads(row["areas"])),
            environment=row["environment"],
            test_type=row["test_type"],
            slack_channel=row["slack_channel"],
            form_message_ts=row["form_message_ts"],
            permalink=row["permalink"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            thread_ts=row["thread_ts"],
            tests=tuple(json.loads(row["tests"] or "[]")),
            plan_job_id=int(row["plan_job_id"]) if row["plan_job_id"] else None,
            plan_note=row["plan_note"],
            plan_ticket=row["plan_ticket"],
            plan_scenarios=int(row["plan_scenarios"]) if row["plan_scenarios"] else None,
            not_run=tuple(json.loads(row["not_run"] or "[]")),
            ai_rows=tuple(json.loads(row["ai_rows"] or "[]")),
            ai_part=int(row["ai_part"]) if row["ai_part"] else None,
            auto_mode=row["auto_mode"] or None,
            source=row["source"] if "source" in row.keys() else None,
        )

    def _job(self, row) -> Job:
        return Job(
            id=row["id"],
            request_id=row["request_id"],
            platform=row["platform"],
            suite_id=row["suite_id"],
            pool=row["pool"],
            status=row["status"],
            pipeline_id=row["pipeline_id"],
            pipeline_url=row["pipeline_url"],
            retry_count=row["retry_count"],
            failure_reason=row["failure_reason"],
            created_at=row["created_at"],
            result_json=row["result_json"],
            report_url=row["report_url"],
            cancel_requested_at=row["cancel_requested_at"],
        )

    def add_stage_task(self, request_kind: str, request_id: int, public_id: str, stage: str,
                       auto_mode: str | None = None, priority: int = 0,
                       organisation_id: int | None = None, workspace_id: int | None = None) -> dict:
        """Queue one stage task unless that request already has this stage open."""
        with self._lock:
            existing = self.conn.execute(
                """SELECT * FROM stage_tasks
                   WHERE request_kind = ? AND request_id = ? AND stage = ?
                     AND status IN ('queued', 'running', 'waiting')
                   ORDER BY id DESC LIMIT 1""",
                (request_kind, request_id, stage),
            ).fetchone()
            if existing:
                return dict(existing)
            if organisation_id is None or workspace_id is None:
                organisation_id, workspace_id = self._default_tenant_locked()
            cursor = self.conn.execute(
                """INSERT INTO stage_tasks (
                    request_kind, request_id, public_id, stage, status, priority, auto_mode,
                    created_at, organisation_id, workspace_id
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)""",
                (request_kind, request_id, public_id, stage, int(priority), auto_mode,
                 _now(), organisation_id, workspace_id),
            )
            self.conn.commit()
            row = self.conn.execute("SELECT * FROM stage_tasks WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)

    def claim_stage_task(self, stage: str, limit: int) -> dict | None:
        """Take the next eligible task for this stage when a worker is free."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            running = self.conn.execute(
                "SELECT COUNT(*) AS n FROM stage_tasks WHERE stage = ? AND status = 'running'",
                (stage,),
            ).fetchone()["n"]
            if int(running) >= limit:
                self.conn.commit()
                return None
            row = self.conn.execute(
                """SELECT * FROM stage_tasks
                   WHERE stage = ? AND status = 'queued'
                   ORDER BY priority DESC, id ASC LIMIT 1""",
                (stage,),
            ).fetchone()
            if row is None:
                self.conn.commit()
                return None
            now = _now()
            self.conn.execute(
                "UPDATE stage_tasks SET status = 'running', started_at = ? WHERE id = ? AND status = 'queued'",
                (now, row["id"]),
            )
            self.conn.commit()
            updated = self.conn.execute("SELECT * FROM stage_tasks WHERE id = ?", (row["id"],)).fetchone()
        return dict(updated) if updated else None

    def update_stage_task(self, task_id: int, **fields) -> None:
        allowed = {"status", "error", "started_at", "finished_at", "auto_mode", "retry_count"}
        pairs = [(key, value) for key, value in fields.items() if key in allowed]
        if not pairs:
            return
        sql = ", ".join(f"{key} = ?" for key, _value in pairs)
        with self._lock:
            self.conn.execute(
                f"UPDATE stage_tasks SET {sql} WHERE id = ?",
                [value for _key, value in pairs] + [task_id],
            )
            self.conn.commit()

    def stage_tasks_for(self, request_kind: str, request_id: int) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                """SELECT * FROM stage_tasks
                   WHERE request_kind = ? AND request_id = ? ORDER BY id""",
                (request_kind, request_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def recover_stage_tasks(self) -> int:
        """A worker that stopped mid-stage puts that task back on its queue."""
        with self._lock:
            updated = self.conn.execute(
                """UPDATE stage_tasks SET status = 'queued', started_at = NULL
                   WHERE status = 'running'"""
            )
            self.conn.commit()
        return int(updated.rowcount)

    def stage_queue_rows(self, stage: str, statuses: tuple[str, ...], limit: int = 12) -> list[dict]:
        marks = ",".join("?" for _ in statuses)
        with self._lock:
            rows = self.conn.execute(
                f"""SELECT * FROM stage_tasks WHERE stage = ? AND status IN ({marks})
                    ORDER BY priority DESC, id ASC LIMIT ?""",
                (stage, *statuses, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]
