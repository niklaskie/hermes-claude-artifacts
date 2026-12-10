"""claude-artifacts: publish real claude.ai artifacts from Hermes and get their comments back.

Tools
  claude_artifact_publish   publish or update a file as a private claude.ai artifact
  claude_artifact_comments  read the comments on an artifact now
  claude_artifact_watch     start/stop relaying an artifact's comments into this session

Comments that viewers send to Claude ("Send to Claude" / @claude) wake one long-lived
`claude` process in the gateway; the plugin injects each one into the Hermes session that
published the artifact (needs `plugins.entries.claude-artifacts.allow_gateway_injection: true`).
"""

from __future__ import annotations

import json
import logging
import os

from . import core

log = logging.getLogger("claude_artifacts")

_relay: core.Relay | None = None


def _session_key() -> str:
    try:
        from gateway.session_context import bound_session_key, get_session_env
        return bound_session_key() or get_session_env("HERMES_SESSION_KEY", "")
    except Exception:
        return os.environ.get("HERMES_SESSION_KEY", "")


def _ok(**kw) -> str:
    return json.dumps({"success": True, **kw})


def _err(msg: str) -> str:
    return json.dumps({"success": False, "error": msg})


PUBLISH_SCHEMA = {
    "name": "claude_artifact_publish",
    "description": (
        "Publish a self-contained file (HTML, Markdown, SVG, JSX) as a private claude.ai artifact "
        "via the user's logged-in Claude Code CLI, or update an existing artifact in place by "
        "passing its url. Returns the https://claude.ai/artifact/<id> link. The artifact starts "
        "private; the user shares it from the page. By default the plugin also watches it, so "
        "comments viewers send to Claude come back into this session as a new message."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File to publish (absolute or relative to "
                     "the session's working directory). Its <title>/heading names the artifact."},
            "url": {"type": "string", "description": "Existing artifact URL to update in place."},
            "watch": {"type": "boolean", "description": "Relay comments into this session "
                      "(default true)."},
        },
        "required": ["path"],
    },
}

COMMENTS_SCHEMA = {
    "name": "claude_artifact_comments",
    "description": "Read the current comment threads on a claude.ai artifact (read-only).",
    "parameters": {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "https://claude.ai/artifact/<id>"}},
        "required": ["url"],
    },
}

WATCH_SCHEMA = {
    "name": "claude_artifact_watch",
    "description": (
        "Start or stop relaying a claude.ai artifact's comments into this session, or list "
        "what is watched. action: watch | unwatch | list."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["watch", "unwatch", "list"]},
            "url": {"type": "string"},
        },
        "required": ["action"],
    },
}


def register(ctx) -> None:
    global _relay

    def inject(text: str, session_key: str) -> bool:
        return bool(ctx.inject_message(text, session_key=session_key))

    _relay = core.Relay(inject)

    def _cwd() -> str:
        try:
            return ctx.session_cwd() or os.getcwd()
        except Exception:
            return os.getcwd()

    def _ensure_quiet() -> None:
        try:
            _relay.ensure()
        except Exception as exc:  # noqa: BLE001
            log.warning("claude-artifacts: watcher start failed: %s", exc)

    def handle_publish(args: dict, **kw) -> str:
        try:
            cfg = core.load_config()
            watch = args.get("watch")
            watch = cfg.get("watch_by_default", True) if watch is None else bool(watch)
            key = _session_key()
            res = core.publish(str(args.get("path") or ""), args.get("url") or None, _cwd(), cfg,
                               publisher=_relay.publish if (watch and key) else None)
            if not res.get("success"):
                return json.dumps(res)
            core.update_artifact(res["url"], path=res["path"], session_key=key or None,
                                 session_id=kw.get("session_id") or None,
                                 conversation_id=kw.get("conversation_id") or None,
                                 watch=watch, owner_pid=os.getpid(),
                                 updated_at=__import__("time").time())
            note = ""
            if watch:
                if not key:
                    note = "Not watching: this call has no session key to route comments to."
                    core.update_artifact(res["url"], watch=False)
                else:
                    _ensure_quiet()
                    note = ("Watching for comments sent to Claude; they will arrive here as a "
                            "new message.")
            return json.dumps({**res, "watching": bool(watch and key), "note": note})
        except Exception as exc:  # noqa: BLE001
            return _err(f"publish failed: {exc}")

    def handle_comments(args: dict, **kw) -> str:
        url = str(args.get("url") or "")
        if not core.URL_RE.fullmatch(url):
            return _err("url must be a https://claude.ai/artifact/<id> link")
        try:
            return json.dumps(core.read_comments(url, core.load_config()))
        except Exception as exc:  # noqa: BLE001
            return _err(str(exc))

    def handle_watch(args: dict, **kw) -> str:
        action, url = args.get("action"), str(args.get("url") or "")
        if action == "list":
            s = core.load_state()
            return _ok(artifacts=list(s["artifacts"].values()), relay=_relay.status(),
                       undelivered=s.get("undelivered", [])[-20:])
        if not core.URL_RE.fullmatch(url):
            return _err("url must be a https://claude.ai/artifact/<id> link")
        if action == "unwatch":
            core.update_artifact(url, watch=False)
            if not core.watched_urls():
                _relay.stop()
            elif _relay.watcher:
                _relay.stop()
                _ensure_quiet()
            return _ok(url=url, watching=False)
        key = _session_key()
        if not key:
            return _err("this call has no session key to route comments to")
        core.update_artifact(url, watch=True, session_key=key, owner_pid=os.getpid())
        _ensure_quiet()
        return _ok(url=url, watching=True)

    for schema, handler in ((PUBLISH_SCHEMA, handle_publish), (COMMENTS_SCHEMA, handle_comments),
                            (WATCH_SCHEMA, handle_watch)):
        ctx.register_tool(name=schema["name"], toolset="claude_artifacts", schema=schema,
                          handler=handler)

    # Resume watches after a gateway restart: the first session activity in the gateway
    # (where injection is possible) starts the watcher again. Cheap no-op otherwise.
    def _resume(**_kw) -> None:
        mgr = getattr(ctx, "_manager", None)
        if mgr is not None and not (getattr(mgr, "has_gateway_message_injector", False)
                                    or getattr(mgr, "has_tui_message_injector", False)):
            return
        if _relay.watcher is None or not _relay.watcher.running():
            # Re-arming may re-publish files (seconds); never block the user's turn on it.
            import threading
            threading.Thread(target=_ensure_quiet, name="claude-artifacts-resume",
                             daemon=True).start()

    ctx.register_hook("on_session_start", _resume)
    ctx.register_hook("pre_llm_call", _resume)

    from . import cli
    ctx.register_cli_command(name="claude-artifacts", help="claude.ai artifacts for Hermes",
                             setup_fn=cli.setup_argparse, handler_fn=cli.handle)
