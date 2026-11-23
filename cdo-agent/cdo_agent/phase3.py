"""Phase 3 steps: rerun the person's canary check on the MR preview and on staging, review, post. No Claude calls."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from cdo_agent import gate1, gitlab, validation


def _runner():
    from cdo_agent import runner   # late import: runner imports this module
    return runner


def _thread(ctx, st) -> tuple[str, str]:
    g = st.gate1
    if not g.get("ts"):
        ch, ts = ctx.dm(f":test_tube: *{st.key}* validation\n{ctx.url(st.key)}")
        g.update({"channel": ch, "ts": ts, "last_seen_ts": ts})
    return g["channel"], g["ts"]


def _label(stage: str) -> str:
    """The Aircall web app preview is the staging web app. Slack never shows the preview or Hydra link."""
    return "staging web app" if stage == "preview" else stage


def _say(ctx, st, text: str) -> str:
    _, ts = ctx.dm(text, _thread(ctx, st))
    return ts


def _tell_once(ctx, st, note_id: str, text: str) -> None:
    told = st.watch.setdefault("told", [])
    if note_id not in told:
        _say(ctx, st, text)
        told.append(note_id)


def _project(ctx, st) -> tuple[str, dict]:
    projects = ctx.cfg.validation.projects
    name = st.watch.get("project") or st.watch.get("repo")
    if name and name in projects:
        return name, projects[name]
    raise RuntimeError(f"validation project {name!r} is not in validation.projects in config/settings.yaml")


def _seen(g: dict, ts: str | None) -> None:
    """Move the reply baseline forward, never back."""
    if ts and float(ts) > float(g.get("last_seen_ts") or 0):
        g["last_seen_ts"] = ts


def _go_staging(ctx, st) -> None:
    st.step, st.watch["stage_since"] = "waiting_staging", ctx.now.isoformat()


def _closed(ctx, st, mr: dict) -> bool:
    """A closed MR will never deploy: go back to watching so a new MR with the key can be found."""
    if mr.get("state") != "closed":
        return False
    _tell_once(ctx, st, f"mr_closed_{mr['iid']}", f"The MR {mr.get('web_url', '')} was closed without merging; "
                                                  f"I'll look for a new MR with {st.key}.")
    w = st.watch
    st.step, w["mr"] = "watching", None
    for k in ("preview_url", "failed", "stage_since", "merged_seen"):
        w.pop(k, None)
    scoped = {"preview_wait", "preview_missed", "not_merged", "staging_wait", "no_trusted_preview", "no_mr"}
    w["told"] = [n for n in w.get("told", []) if n not in scoped and not n.startswith("no_trusted_preview_")]
    return True


def _replies(ctx, st):
    g = st.gate1
    if not g.get("ts"):
        return [], None
    replies = ctx.slack.replies(g["channel"], g["ts"])
    return replies, gate1.latest_decision(replies, ctx.slack_user_id, after_ts=g.get("last_seen_ts", g["ts"]), plan=False)


def _overdue(ctx, since_iso: str | None) -> bool:
    return bool(since_iso) and ctx.now - datetime.fromisoformat(since_iso) > timedelta(hours=ctx.cfg.validation.max_wait_hours)


def step_watching(ctx, st) -> None:
    w = st.watch
    if _skip_requested(ctx, st):
        st.step = "validated"
        _say(ctx, st, "OK, I stopped watching this ticket.")
        return
    if not w.get("check"):
        replies, _ = _replies(ctx, st)
        for r in replies:
            if r.get("user") == ctx.slack_user_id and not r.get("bot_id"):
                spec = gate1.parse_check_reply(r.get("text", ""))
                if spec:
                    try:
                        validation.parse_check(spec)
                    except ValueError:
                        _tell_once(ctx, st, f"bad_check_{r.get('ts')}",
                                   f"I can't use `{spec}`. Reply `check: frontend:<path.py>` or `check: backend:<module>`.")
                        continue
                    w["check"] = spec
        if not w.get("check"):
            _tell_once(ctx, st, "ask_check", f"Which check proves the fix for {st.key}? Reply `check: frontend:<path.py>` "
                                             f"(a script in the Frontend Test) or `check: backend:<module>`.")
            return
    if w.get("repo") and w["repo"] not in ctx.cfg.validation.projects:
        known = ", ".join("staging web app" if name == "hydra" else name for name in ctx.cfg.validation.projects)
        shown = "staging web app" if w["repo"] == "hydra" else w["repo"]
        _tell_once(ctx, st, f"unknown_repo_{w['repo']}",
                   f"I don't know the repo `{shown}` (known: {known}). "
                   f"Watch again with a known `--repo`, or reply `skip`.")
        return
    names = [w["repo"]] if w.get("repo") else list(ctx.cfg.validation.projects)
    for name in names:
        p = ctx.cfg.validation.projects[name]
        mr = gitlab.find_mr(ctx.gitlab_api, p["path"], st.key)
        if mr and mr.get("state") != "closed":
            w.update(mr=mr, project=name, stage_since=ctx.now.isoformat())
            st.step = "waiting_preview" if p.get("preview_marker") else "waiting_staging"
            where = "the staging web app" if name == "hydra" or p.get("preview_marker") else "staging"
            _say(ctx, st, f"Found the fix MR: {mr['web_url']}. I'll check it on {where} with `{w['check']}`.")
            return
    if _overdue(ctx, w.get("since")):
        _tell_once(ctx, st, "no_mr", f"No MR with {st.key} yet. I keep watching; reply `skip` in this thread to stop.")


def _skip_requested(ctx, st) -> bool:
    _, d = _replies(ctx, st)
    if d and d.action == "skip":
        st.gate1["last_seen_ts"] = d.ts
        return True
    return False


def step_waiting_preview(ctx, st) -> None:
    w = st.watch
    name, p = _project(ctx, st)
    if _skip_requested(ctx, st):
        _go_staging(ctx, st)
        return
    mr = gitlab.get_mr(ctx.gitlab_api, p["path"], w["mr"]["iid"])
    w["mr"] = mr
    if _closed(ctx, st, mr):
        return
    if mr["state"] == "merged":
        _tell_once(ctx, st, "preview_missed",
                   "The MR was merged before the staging web app was ready; I'll check staging.")
        _go_staging(ctx, st)
        return
    if mr["pipeline"] == "failed":
        _tell_once(ctx, st, f"pipeline_failed_{mr['sha']}", f"The MR pipeline failed ({mr['web_url']}); waiting for a new one.")
    elif mr["pipeline"] == "success":
        url, trusted = gitlab.preview_url(ctx.gitlab_api, p["path"], mr["iid"], p["preview_marker"], p["preview_hosts"])
        if url and not trusted:
            _tell_once(ctx, st, f"untrusted_{url}",
                       "The staging web app link is not on the trusted list, so I did not log in. "
                       "Add its host to validation.preview_hosts, or reply `skip`.")
        elif url:
            w["preview_url"] = url  # the trusted URL; a rerun uses this one, never a newer untrusted comment
            _run_stage(ctx, st, "preview", url)
            return
    if _overdue(ctx, w.get("stage_since")):
        _tell_once(ctx, st, "preview_wait",
                   "The staging web app wasn't ready in time; I'll check staging after the merge.")
        _go_staging(ctx, st)


def step_waiting_staging(ctx, st) -> None:
    w = st.watch
    name, p = _project(ctx, st)
    _, d = _replies(ctx, st)
    if d and d.action == "skip":
        st.gate1["last_seen_ts"] = d.ts
        st.step = "validated"
        return
    rerun = bool(d and d.action == "change")
    if rerun:
        st.gate1["last_seen_ts"] = d.ts
    mr = gitlab.get_mr(ctx.gitlab_api, p["path"], w["mr"]["iid"])
    w["mr"] = mr
    if _closed(ctx, st, mr):
        return
    if mr["state"] != "merged" or not mr.get("merge_commit_sha"):
        if rerun:
            _say(ctx, st, f"{mr.get('web_url', 'The MR')} is not merged yet, so staging doesn't have the fix; "
                          f"I'll run the staging check once it is merged and deployed.")
        if _overdue(ctx, w.get("stage_since")):
            _tell_once(ctx, st, "not_merged", f"{mr.get('web_url', 'The MR')} is not merged after "
                                              f"{ctx.cfg.validation.max_wait_hours:g} hours; I keep watching. "
                                              f"Reply `skip` to stop.")
        return
    w.setdefault("merged_seen", ctx.now.isoformat())
    if rerun:  # the person asked: run now, whatever the deploy job says (e.g. it was redeployed another way)
        _run_stage(ctx, st, "staging", p.get("staging_url", ""))
        return
    status = gitlab.staging_status(ctx.gitlab_api, p["path"], mr["merge_commit_sha"], p["staging_job"])
    if status == "success":
        _run_stage(ctx, st, "staging", p.get("staging_url", ""))
    elif status == "failed":
        _tell_once(ctx, st, f"staging_failed_{mr['merge_commit_sha']}",
                   f"The staging deploy for {mr['web_url']} failed; I'll wait for you. Reply `change: rerun` to run "
                   f"the staging check anyway once staging has the fix, or `skip`.")
    elif _overdue(ctx, w["merged_seen"]):
        _tell_once(ctx, st, "staging_wait", "Staging hasn't deployed this merge yet; I keep watching. "
                                            "Reply `change: rerun` to run the staging check now, or `skip`.")


def _passed(verdict: str | None) -> bool:
    return bool(verdict) and verdict.startswith("Validation PASSED")


def _postable(verdict: str | None) -> bool:
    """PASSED and FAILED are results worth posting; PARTIAL (scenarios that could not run) waits for the person."""
    return _passed(verdict) or (bool(verdict) and verdict.startswith("Validation FAILED"))


def _target_mismatch(results: Path, *, stage: str, ticket: str, build: str) -> str | None:
    """The check must have run against the target it was given; otherwise its report would be about something else."""
    try:
        data = json.loads(Path(results).read_text())
    except (OSError, ValueError) as e:
        return f"I couldn't read its results.json ({e})."
    got_stage, got_ticket, got_build = data.get("stage"), data.get("ticket_key"), data.get("build")
    wrong = got_stage != stage or got_ticket != ticket or (stage == "preview" and got_build and got_build != build)
    if not wrong:
        return None
    built = f" / build {got_build}" if stage == "preview" and got_build else ""
    want = f" / build {build}" if stage == "preview" and got_build else ""
    return (f"The check ignored the target; it wrote stage {_label(str(got_stage or ''))} / ticket {got_ticket}{built} "
            f"(expected stage {_label(stage)} / ticket {ticket}{want}).")


def _run_stage(ctx, st, stage: str, base_url: str | None, reply_ts: str = "") -> None:
    w, v = st.watch, ctx.cfg.validation
    if ctx.reassigned(st, _thread(ctx, st), f"run the {_label(stage)} check")[0]:
        return
    if stage == "preview":
        _, p = _project(ctx, st)
        # The check logs in with real staging test accounts: never against a URL that is not on the trusted list.
        if not base_url or not gitlab.host_trusted(base_url, p["preview_hosts"]):
            _tell_once(ctx, st, f"no_trusted_preview_{reply_ts}" if reply_ts else "no_trusted_preview",
                       "I don't have a trusted staging web app link for this MR, so I did not run the check (it logs in "
                       "with real test accounts). Add the host to validation.preview_hosts, or reply `skip`.")
            return
    out_dir = ctx.store.dir(st.key) / "validation" / stage / ctx.now.strftime("%Y%m%d-%H%M%S")
    build = w["mr"].get("sha") or ""
    run = validation.run_check(w["check"], canary_root=v.canary_root, stage=stage, base_url=base_url, out_dir=out_dir,
                               mr_url=w["mr"]["web_url"], build=build, timeout_s=v.check_timeout_minutes * 60,
                               run=ctx.run_proc)
    w.setdefault("runs", {})[stage] = str(out_dir)
    w.setdefault("verdict", {})[stage] = ""  # nothing from an earlier run can be posted for this one
    w["failed"] = True
    error = None if run.ok else f"The {stage} check failed.\n```{run.tail[-1500:]}```"
    if error is None:
        bad = _target_mismatch(run.results, stage=stage, ticket=st.key, build=build)
        error = f"The {stage} check didn't count. {bad}" if bad else None
    if error is None:
        try:
            text, verdict = validation.draft_report(run.results, canary_root=v.canary_root, run=ctx.run_proc)
        except (RuntimeError, OSError) as e:
            error = f"The {stage} check ran, but I couldn't draft its report.\n```{str(e)[-1500:]}```"
    if error:
        # The step moves to review only after the person was told and the reply baseline moved past this message,
        # so no earlier reply (e.g. the Gate 1 approve) can act on this run.
        _seen(st.gate1, _say(ctx, st, f":x: {error}\nReply `change: rerun` to run it again, or `skip`."))
        st.step = f"{stage}_review"
        return
    w["failed"], w["verdict"][stage] = False, verdict
    if _postable(verdict):
        ask = "Reply `approve` to post it to Jira, `change: rerun`, or `skip`."
    else:
        ask = ("Only a PASSED or FAILED report is posted, so this one won't be posted to Jira. "
               "Reply `change: rerun` or `skip`.")
    _seen(st.gate1, _say(ctx, st, f"*Validation report ({_label(stage)}):* {verdict}\n{ask}"))
    for msg in gate1.draft_messages(text):
        _seen(st.gate1, _say(ctx, st, msg.replace("Draft Jira comment", "Draft Jira validation report")))
    st.step = f"{stage}_review"
    mode = ctx.cfg.attention.get("validation_report", "always_ask")
    if (mode == "just_tell_me" and _postable(verdict)) or (mode == "ask_when_unsure" and _passed(verdict)):
        _post(ctx, st, stage, approved_text="", setting=mode)


def _not_postable(ctx, st, stage: str) -> bool:
    w = st.watch
    if w.get("failed"):
        _say(ctx, st, "This run failed, so there is nothing to post. Reply `change: rerun` or `skip`.")
        return True
    verdict = (w.get("verdict") or {}).get(stage)
    if not _postable(verdict):
        _say(ctx, st, f"This report is {verdict or 'not ready'}; only a PASSED or FAILED report is posted, so there "
                      f"is nothing to post. Reply `change: rerun` or `skip`.")
        return True
    return False


def _post(ctx, st, stage: str, approved_text: str, setting: str | None = None) -> None:
    """The only external write. Same owner check as Gate 1, and at most one post per run folder: the marker is
    saved before posting, so a failure after the post (or a crash) never leads to a second post."""
    w = st.watch
    if _not_postable(ctx, st, stage):
        return
    if ctx.reassigned(st, _thread(ctx, st))[0]:
        return
    run_folder = w["runs"][stage]
    if ctx.dry_run:
        _say(ctx, st, "Approved, but nothing was posted to Jira.")
    elif w.get("posted", {}).get(stage) == run_folder:
        _say(ctx, st, f"I already sent the {_label(stage)} report for this run to Jira (if that attempt failed, its outcome "
                      f"is unknown), so I did not post it again. Please check {ctx.url(st.key)}. "
                      f"Reply `change: rerun` to make a new run that can be posted.")
    else:
        w.setdefault("posted", {})[stage] = run_folder
        ctx.store.save(st)  # never post twice, even if a later call fails
        try:
            url = validation.post_report(Path(run_folder) / "results.json", ticket=st.key, stage=stage,
                                         approved_text=approved_text, setting=setting,
                                         today=ctx.now.date().isoformat(), canary_root=ctx.cfg.validation.canary_root,
                                         run=ctx.run_proc)
        except RuntimeError as e:
            st.log(f"{stage} validation report post failed: {e}", ctx.now)
            _say(ctx, st, f":warning: Posting the {_label(stage)} report failed or its outcome is unknown "
                          f"({str(e)[-300:]}). Please check {ctx.url(st.key)} in Jira. I won't send this run again; "
                          f"reply `change: rerun` to make a new run that can be posted, or `skip`.")
            return
        _say(ctx, st, f"Posted the {_label(stage)} validation report: {url or ctx.url(st.key)}")
    st.log(f"{stage} validation report done ({approved_text or f'setting {setting}'})", ctx.now)
    if stage == "preview":
        _go_staging(ctx, st)
    else:
        st.step = "validated"


def _review(ctx, st, stage: str) -> None:
    replies, d = _replies(ctx, st)
    g = st.gate1
    if d is None:  # free text: Haiku reads it; change / question reruns, anything else is the hint below
        r = _runner()
        w = r.Waiting(plan=False, hint="", what="the report is not posted", replies="`approve`, `change: rerun`",
                      jira=False)
        d = r._by_intent(ctx, st, replies, _thread(ctx, st), w, can_ack=False)
    if d is None:
        hinted = max(g.get("hinted_ts") or "0", g.get("last_seen_ts") or g.get("ts") or "0", key=float)
        unknown = gate1.unrecognised_replies(replies, ctx.slack_user_id, after_ts=hinted, plan=False)
        if unknown:
            postable = not st.watch.get("failed") and _postable((st.watch.get("verdict") or {}).get(stage))
            _say(ctx, st, "I didn't act on that. Reply " + ("`approve` to post the report, " if postable else "")
                 + "`change: rerun`, or `skip`.")
            g["hinted_ts"] = unknown[-1]["ts"]
        return
    g["last_seen_ts"] = d.ts
    if d.action == "skip":
        if stage == "preview":
            _go_staging(ctx, st)
        else:
            st.step = "validated"
        _say(ctx, st, f"OK, no {stage} report.")
        return
    if d.action == "change":
        _, p = _project(ctx, st)
        if stage == "staging":
            _run_stage(ctx, st, stage, p.get("staging_url", ""))
            return
        mr = gitlab.get_mr(ctx.gitlab_api, p["path"], st.watch["mr"]["iid"])
        st.watch["mr"] = mr
        if _closed(ctx, st, mr):
            return
        if mr["state"] == "merged":
            _say(ctx, st, "The MR is merged now, so I'll check staging once it is deployed instead of the staging web app.")
            _go_staging(ctx, st)
            return
        if mr["pipeline"] != "success":
            # a report must name a commit whose pipeline (and preview) was actually built
            _say(ctx, st, f"The MR pipeline for {(mr.get('sha') or '')[:8]} is {mr['pipeline']}; I'll rerun the "
                          f"staging web app check when it's green.")
            st.step, st.watch["stage_since"] = "waiting_preview", ctx.now.isoformat()
            return
        _run_stage(ctx, st, stage, st.watch.get("preview_url"), d.ts)  # the trusted URL of the first run, never re-read
        return
    _post(ctx, st, stage, approved_text=d.text)  # _post refuses a failed or not-PASSED run


def step_preview_review(ctx, st) -> None:
    _review(ctx, st, "preview")


def step_staging_review(ctx, st) -> None:
    _review(ctx, st, "staging")


STEPS = {"watching": step_watching, "waiting_preview": step_waiting_preview, "preview_review": step_preview_review,
         "waiting_staging": step_waiting_staging, "staging_review": step_staging_review}
