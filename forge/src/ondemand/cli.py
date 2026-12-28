"""Run the proof of concept: serve the Slack endpoints, or post one form."""

import logging
import os
import threading
import time

import uvicorn

from ondemand.app import create_app, handle_interaction, interaction_links, run_key_for
from ondemand.slack_socket import listen
from ondemand.catalog import REVIEW_CHANNEL_ID, REVIEW_CHANNEL_NAME
from ondemand.gitlab import GitLabClient
from ondemand.runners import LocalRunner
from ondemand.service import Service
from ondemand.chat_router import ChatRouter
from ondemand.ide_chat import IdeChat
from ondemand.slack_api import SlackClient
from ondemand.teams_chat import TeamsChat
from ondemand.store import Store


def build_service() -> Service:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    database = os.environ.get("DATABASE_PATH", os.path.join(root, "state", "ondemand.sqlite"))
    os.makedirs(os.path.dirname(database), exist_ok=True)
    runner = None
    if os.environ.get("QH_RUNNER") == "local":
        runner = LocalRunner(
            canary_dir=os.environ["CANARY_DIR"],
            runs_dir=runs_dir(),
            base_url=os.environ.get("PUBLIC_URL", "http://127.0.0.1:8000"),
        )
    store = Store(database)
    from ondemand.admin import bootstrap_admin
    from ondemand.integrations import overlay_runtime_env
    bootstrap_admin(store)
    os.environ["FORGE_OVERLAY_INTEGRATIONS"] = "1"
    runtime = overlay_runtime_env(store=store)
    return Service(
        store=store,
        gitlab=GitLabClient(
            os.environ.get("GITLAB_TOKEN", ""),
            os.environ.get("GITLAB_API_BASE", "https://ci.example.com/api/v4"),
        ),
        slack=ChatRouter(_chat_client(runtime), IdeChat(store)),
        channel=os.environ.get("SLACK_CHANNEL", REVIEW_CHANNEL_ID),
        runner=runner,
        public_url=os.environ.get("PUBLIC_URL", ""),
        reports_dir=reports_dir(),
    )


def _chat_client(env: dict | None = None):
    """Slack is the default. Teams uses the same calls with an incoming webhook."""
    env = os.environ if env is None else env
    if env.get("QH_CHAT", "slack").strip().lower() == "teams":
        return TeamsChat(env.get("TEAMS_WEBHOOK_URL", ""))
    return SlackClient(env.get("SLACK_BOT_TOKEN", ""))


def reports_dir() -> str:
    path = os.path.join(os.path.dirname(runs_dir()), "reports")
    os.makedirs(path, exist_ok=True)
    return path


def runs_dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "state", "runs")
    os.makedirs(path, exist_ok=True)
    return path


def main(argv: list[str] | None = None) -> None:
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = argv if argv is not None else sys.argv
    command = args[1] if len(args) > 1 else "serve"
    if command not in {"serve", "form", "tick"}:
        from ondemand.ide_cli import main as ide_main
        raise SystemExit(ide_main(args[1:]))
    service = build_service()
    service.pipeline.drain_on_dispatch = False
    run_secret = os.environ.get("RUN_SECRET", "")
    base = os.environ.get("PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
    link_for = (lambda ts: f"{base}/run?ts={ts}&key={run_key_for(run_secret, ts)}") if run_secret else None
    if run_secret:
        service.cancel_link = lambda request: (f"{base}/cancel?id={request.public_id}"
                                               f"&key={run_key_for(run_secret, f'cancel:{request.public_id}')}")
    if command == "form":
        ts = service.post_form(link_for=link_for)
        print(f"Posted the Frontend Test form in #{REVIEW_CHANNEL_NAME} ({ts})")
        return
    if command == "tick":
        service.poll()
        return
    if command != "serve":
        raise SystemExit(f"Unknown command {command}. Use serve, form, or tick.")

    secret = os.environ.get("SLACK_SIGNING_SECRET", "")
    app = create_app(
        service,
        secret,
        run_secret=os.environ.get("RUN_SECRET", ""),
        requester_id=os.environ.get("SLACK_REQUESTER_ID", ""),
        runs_dir=runs_dir() if os.environ.get("QH_RUNNER") == "local" else None,
    )
    if requeued := service.store.requeue_unstarted():
        print(f"Put {requeued} job(s) that never started back in the queue")
    recovered = service.pipeline.recover()
    if recovered:
        print(f"Put {recovered} interrupted stage task(s) back on the queue")
    stop = threading.Event()

    def pipeline_loop() -> None:
        interval = float(os.environ.get("FORGE_PIPELINE_SECONDS", "1"))
        while not stop.is_set():
            try:
                service._fill_agent_slot()
            except Exception:
                logging.getLogger("ondemand").exception("pipeline dispatch failed")
            if stop.wait(interval):
                return

    def poll_loop() -> None:
        interval = int(os.environ.get("POLL_SECONDS", "20"))
        while not stop.is_set():
            try:
                service.poll()
            except Exception:
                logging.getLogger("ondemand").exception("poll failed")
            if stop.wait(interval):
                return

    def watch_loop() -> None:
        interval = int(os.environ.get("WATCH_SECONDS", "5"))
        while True:
            try:
                service.watch_channel(link_for)
            except Exception:
                logging.getLogger("ondemand").exception("channel watch failed")
            if stop.wait(interval):
                return

    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()
    threading.Thread(target=pipeline_loop, daemon=True).start()
    app_token = os.environ.get("SLACK_APP_TOKEN", "")
    if app_token and os.environ.get("QH_CHAT", "slack").strip().lower() != "teams":
        def on_interactive(payload: dict) -> None:
            try:
                error = handle_interaction(
                    service, payload, lambda ts, request: interaction_links(service, run_secret, ts, request))
                response_url = payload.get("response_url")
                if error and response_url:
                    service.slack.respond(response_url, error)
            except Exception:
                logging.getLogger("ondemand").exception("interaction failed")

        threading.Thread(target=listen, args=(app_token, on_interactive, stop), daemon=True).start()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
