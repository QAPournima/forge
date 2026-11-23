"""Turn a validation run's results.json into a Jira comment.

    .venv/bin/python scripts/post_validation.py path/to/results.json          # draft (default)
    .venv/bin/python scripts/post_validation.py path/to/results.json --post   # upload + post

The draft writes jira_comment_preview.md next to results.json and prints it,
with no network calls, so the comment can be reviewed before anything
reaches Jira. Only --post uploads the screenshots/video and posts.

--post also needs the user's approval written in progress.md (in the run
folder or a parent folder), as a line naming this exact run:

    APPROVED-POST MES-1234 20261005-153000 -- user said "yes post" (2026-10-05)

So a post can't happen from an approval that was only remembered, e.g.
after the session's context was compacted, or that was given for an older run.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from frontend_test.jira_client import JiraClient
from frontend_test.jira_report import build_report_adf, evidence_files, render_markdown, upload_evidence
from frontend_test.validation_report import ValidationReport

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_VARS = ("JIRA_BASE_URL", "ATLASSIAN_EMAIL", "ATLASSIAN_API_TOKEN")
_PROGRESS_SEARCH_DEPTH = 3  # run folder, stage folder, ticket folder, one more


def approval_line(report: ValidationReport, results: Path) -> str:
    """The line progress.md must contain before --post is allowed for this run.

    It names the stage too, so an approval for a preview run never covers a staging run that
    happens to have the same run-folder name.
    """
    return f"APPROVED-POST {report.ticket_key} {report.stage} {results.parent.name}"


def find_approval(report: ValidationReport, results: Path) -> Path | None:
    """Return the progress.md that records approval for this run, or None.

    A progress.md that can't be read, or isn't valid UTF-8, is skipped (with a note on stderr) and
    never counts as approval. The approval must be the whole line or be followed by whitespace, so
    "<run>-rerun" doesn't approve "<run>".
    """
    needed = approval_line(report, results)
    folder = results.resolve().parent
    for _ in range(_PROGRESS_SEARCH_DEPTH + 1):
        progress = folder / "progress.md"
        folder = folder.parent
        if not progress.is_file():
            continue
        try:
            text = progress.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            print(f"Skipped {progress}: not valid UTF-8, so it can't hold an approval.", file=sys.stderr)
            continue
        except OSError as e:
            print(f"Skipped {progress}: can't read it ({e.strerror or e}).", file=sys.stderr)
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if line == needed or line.startswith(needed) and line[len(needed)].isspace():
                return progress
    return None


def _client_from_env() -> JiraClient | None:
    load_dotenv(_REPO_ROOT / ".env")
    missing = [v for v in _ENV_VARS if not os.environ.get(v, "").strip()]
    if missing:
        print(f"Cannot post: missing {', '.join(missing)} (set them in .env).", file=sys.stderr)
        return None
    return JiraClient(os.environ["JIRA_BASE_URL"].strip(), os.environ["ATLASSIAN_EMAIL"].strip(),
                      os.environ["ATLASSIAN_API_TOKEN"].strip())


def main(argv=None, client_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", help="path to results.json")
    parser.add_argument("--post", action="store_true", help="upload evidence and post the comment (default: draft only)")
    args = parser.parse_args(argv)

    results = Path(args.results)
    report = ValidationReport.load(results)
    files = evidence_files(report)

    if not args.post:
        preview = render_markdown(report)
        preview_path = results.parent / "jira_comment_preview.md"
        preview_path.write_text(preview)
        print(f"DRAFT for {report.ticket_key} (nothing posted) -- preview saved to {preview_path}\n")
        print(preview)
        print("Files that --post will upload:")
        for f in files:
            print(f"  - {f}")
        print("\nAfter the user approves, add this line to progress.md (stage folder), with their words:")
        print(f'  {approval_line(report, results)} -- user said "<their words>" (<date>)')
        print(f"Then post: .venv/bin/python scripts/post_validation.py {results} --post")
        return 0

    if find_approval(report, results) is None:
        print("Cannot post: no recorded approval for this run (nothing was uploaded).", file=sys.stderr)
        print(f"Add this line to progress.md in {results.parent.parent} once the user has approved:", file=sys.stderr)
        print(f'  {approval_line(report, results)} -- user said "<their words>" (<date>)', file=sys.stderr)
        return 2

    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        print("Cannot post: these evidence files don't exist (nothing was uploaded):", file=sys.stderr)
        for f in missing:
            print(f"  - {f}", file=sys.stderr)
        return 2
    client = client_factory() if client_factory else _client_from_env()
    if client is None:
        return 2
    media = upload_evidence(client, report.ticket_key, files)
    rejected = [Path(p).name for p, m in media.items() if m is None]
    not_inline = [Path(p).name for p, m in media.items() if m is not None and not m.media_id]
    comment_id = client.post_comment(report.ticket_key, build_report_adf(report, media))
    print(f"Posted {report.verdict_line} to {report.ticket_key}: "
          f"{client.base_url}/browse/{report.ticket_key}?focusedCommentId={comment_id}")
    if rejected:
        print(f"Jira rejected these files (stated in the comment): {', '.join(rejected)}")
    if not_inline:
        print(f"Attached but not shown inline (linked in the comment): {', '.join(not_inline)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
