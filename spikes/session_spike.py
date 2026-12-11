#!/usr/bin/env python3
"""Spike: drive a Claude Code session from an outside process.

Answers four questions for the Review Docket:

1. Can we start a session under a session ID that we choose?
2. Do hooks reach a local HTTP listener, and what do they carry?
3. Does the result report cost, model, and token usage?
4. Can the same session then be opened in the Claude desktop app?

Usage:
    python3 spikes/session_spike.py                 # questions 1-3
    python3 spikes/session_spike.py --open-desktop  # also question 4
    python3 spikes/session_spike.py --resume <id> --open-desktop   # reopen only
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import subprocess
import sys
import threading
import uuid

HOOK_EVENTS = ["SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "Notification"]


def start_listener() -> tuple[http.server.HTTPServer, list[dict]]:
    """Start a local HTTP listener that records every hook POST it receives."""
    received: list[dict] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 (http.server's naming)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            try:
                received.append(json.loads(body))
            except json.JSONDecodeError:
                received.append({"_unparsed": body[:200].decode(errors="replace")})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, received


def outside_env() -> dict[str, str]:
    """The environment an outside app would have: nothing inherited from a parent Claude session."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CLAUDE", "ANTHROPIC", "MCP_"))
    }


def run_headless(args: argparse.Namespace, session_id: str) -> None:
    server, received = start_listener()
    url = f"http://127.0.0.1:{server.server_address[1]}/hooks"
    settings = {
        "hooks": {event: [{"hooks": [{"type": "http", "url": url}]}] for event in HOOK_EVENTS}
    }
    command = [
        "claude", "-p",
        "--session-id", session_id,
        "--name", args.name,
        "--model", args.model,
        "--effort", args.effort,
        "--output-format", "stream-json", "--verbose",
        "--settings", json.dumps(settings),
        args.prompt,
    ]
    proc = subprocess.run(
        command, cwd=args.cwd, env=outside_env(), capture_output=True, text=True, timeout=300
    )
    server.shutdown()

    events = []
    for line in proc.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass

    print(f"exit code: {proc.returncode}")
    if proc.returncode != 0:
        print("stderr:", proc.stderr[-600:])
    kinds = [e.get("type", "?") + (f"/{e['subtype']}" if e.get("subtype") else "") for e in events]
    print("stream events:", ", ".join(kinds))

    init = next((e for e in events if e.get("subtype") == "init"), {})
    print("init reports session_id:", init.get("session_id"), "| model:", init.get("model"))
    print("  matches the ID we chose:", init.get("session_id") == session_id)

    result = next((e for e in events if e.get("type") == "result"), None)
    if result:
        wanted = ["subtype", "is_error", "result", "num_turns", "duration_ms", "total_cost_usd"]
        print("result:", json.dumps({k: result.get(k) for k in wanted}))
        print("result keys:", ", ".join(sorted(result)))
        print("usage:", json.dumps(result.get("usage")))
        print("modelUsage:", json.dumps(result.get("modelUsage")))

    print(f"hook POSTs received: {len(received)}")
    for hook in received:
        print(f"  {hook.get('hook_event_name')}: keys = {', '.join(sorted(hook))}")


def open_in_desktop(session_id: str, cwd: str) -> None:
    proc = subprocess.run(
        ["claude", "--desktop", "--resume", session_id],
        cwd=cwd, env=outside_env(), capture_output=True, text=True, timeout=60,
    )
    print(f"--desktop exit code: {proc.returncode}")
    print("stdout:", proc.stdout.strip()[-400:])
    print("stderr:", proc.stderr.strip()[-400:])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--model", default="haiku")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--name", default="review-docket spike (safe to delete)")
    parser.add_argument("--prompt", default="Reply with exactly: spike ok")
    parser.add_argument("--resume", help="skip the headless run and use this session ID")
    parser.add_argument("--open-desktop", action="store_true")
    args = parser.parse_args()

    session_id = args.resume or str(uuid.uuid4())
    print(f"session id: {session_id}")
    if not args.resume:
        run_headless(args, session_id)
    if args.open_desktop:
        open_in_desktop(session_id, args.cwd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
