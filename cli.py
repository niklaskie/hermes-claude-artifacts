"""`hermes claude-artifacts ...`: doctor, list, publish, comments (for humans and install checks)."""

from __future__ import annotations

import json
import os
import subprocess

from . import core


def setup_argparse(parser) -> None:
    sub = parser.add_subparsers(dest="ca_cmd")
    sub.add_parser("doctor", help="Check the claude CLI, login and artifact access")
    sub.add_parser("list", help="List published artifacts and watch state")
    p = sub.add_parser("publish", help="Publish a file (no comment relay from the CLI)")
    p.add_argument("path")
    p.add_argument("--url", default=None, help="update this artifact in place")
    c = sub.add_parser("comments", help="Read comments on an artifact")
    c.add_argument("url")


def _doctor() -> int:
    cfg = core.load_config()
    ok = True

    def line(good: bool, label: str, detail: str = "", fix: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'OK  ' if good else 'FAIL'} {label}" + (f": {detail}" if detail else "")
              + (f"\n     fix: {fix}" if fix and not good else ""))

    exists = os.path.exists(cfg["claude_bin"])
    line(exists, "claude CLI", cfg["claude_bin"],
         "install Claude Code (https://claude.ai/install.sh) or set CLAUDE_ARTIFACTS_CLAUDE_BIN")
    status: dict = {}
    if exists:
        try:
            out = subprocess.run([cfg["claude_bin"], "auth", "status"], env=core.claude_env(cfg),
                                 capture_output=True, text=True, timeout=30)
            status = json.loads(out.stdout or "{}")
        except Exception as exc:  # noqa: BLE001
            status = {"error": str(exc)}
    logged = bool(status.get("loggedIn")) and status.get("authMethod") == "claude.ai"
    line(logged, "claude.ai login",
         f"{status.get('email', '?')} · {status.get('orgName', '-')} · "
         f"{status.get('subscriptionType', '?')}"
         + (f" (CLAUDE_CONFIG_DIR={cfg['claude_config_dir']})" if cfg.get("claude_config_dir") else ""),
         "run `claude auth login --claudeai` (Pro/Max/Team/Enterprise), or point "
         "CLAUDE_ARTIFACTS_CONFIG_DIR at a logged-in config dir")
    print(f"INFO model for publish/watch: {cfg['model']}")
    s = core.load_state()
    watched = [u for u, r in s["artifacts"].items() if r.get("watch")]
    print(f"INFO artifacts: {len(s['artifacts'])}, watched: {len(watched)}")
    print(json.dumps({"ok": ok, "email": status.get("email"), "org": status.get("orgName")}))
    return 0 if ok else 1


def handle(args) -> int:
    cmd = getattr(args, "ca_cmd", None)
    if cmd == "doctor" or cmd is None:
        return _doctor()
    if cmd == "list":
        print(json.dumps(list(core.load_state()["artifacts"].values()), indent=2))
        return 0
    cfg = core.load_config()
    if cmd == "publish":
        res = core.publish(args.path, args.url, os.getcwd(), cfg)
        if res.get("success"):
            core.update_artifact(res["url"], path=res["path"])
        print(json.dumps(res, indent=2))
        return 0 if res.get("success") else 1
    if cmd == "comments":
        res = core.read_comments(args.url, cfg)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("success") else 1
    return 2
