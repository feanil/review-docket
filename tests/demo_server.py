"""Serve Review Docket over made-up pull requests, for trying a change in a browser.

    uv run python -m tests.demo_server [--port 8651] [--home FOLDER]

Everything it reads and writes is in a folder of its own: a new temporary one each time,
removed when it stops, or --home to keep one between runs. It never reads your
configuration, never calls GitHub, and never runs Claude: readings and review sessions are
both off. So it is safe to leave running. `review-docket serve` is
not: it uses your own data, syncs with GitHub and has Claude read in the background, and
two of those over one data folder fight (see cli.hold_data_lock). .claude/launch.json
starts this one for previews.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEMO_PORT = 8651
CORE = "openedx/openedx-core"
PLATFORM = "openedx/openedx-platform"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.demo_server", description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or DEMO_PORT))
    parser.add_argument("--home", type=Path, help="keep the demo's files here between runs (default: a new temporary folder)")
    args = parser.parse_args(argv)
    home = (args.home or Path(tempfile.mkdtemp(prefix="review-docket-demo-"))).resolve()
    try:
        return serve(home, args.port)
    finally:
        if args.home is None:
            shutil.rmtree(home, ignore_errors=True)


def serve(home: Path, port: int) -> int:
    home.mkdir(parents=True, exist_ok=True)
    # Before anything looks for a configuration or a data folder: nothing of yours is read or written.
    os.environ["XDG_CONFIG_HOME"] = str(home / "xdg-config")
    os.environ["XDG_DATA_HOME"] = str(home / "xdg-data")
    os.environ.pop("REVIEW_DOCKET_CONFIG", None)

    from review_docket import cli
    from review_docket.config import parse_config

    config = parse_config(
        {
            "paths": {"data_dir": "data", "state_dir": "state"},
            "server": {"sync_minutes": 0},       # and no [sessions] notes_dir: a review would run Claude for real
            "ai": {"enabled": False},
        },
        base_dir=home,
    )
    if not config.cache_db_path.exists():
        seed(config)
    print(f"Demo data in {home}")
    return cli.run_serve(config, port=port, background_sync=False, usage=demo_usage(config))


DEMO_SCOPE = "demo0fable"


def demo_usage(config):
    """The Claude usage meter, shown as though Claude were on, with made-up figures: its checks never run Claude."""
    from review_docket.usage import UsageKeeper

    keeper = UsageKeeper(config, on=True, run=demo_check)
    if keeper.report is None:
        # As a first pass on Fable would have given them some minutes ago, which names Fable's own limit.
        keeper.note(demo_figures(claimed=True), model="claude-fable-5-2", at=time.time() - 6 * 60)
    return keeper


def demo_check(arguments: list[str], prompt: str) -> str:
    """What a check on Haiku prints, after about as long as one takes."""
    time.sleep(1.5)
    lines = (
        {"type": "system", "subtype": "init", "model": "claude-haiku-5-5"},
        {"type": "rate_limit_event", "rate_limit_info": demo_figures(claimed=False)},
        {"type": "result", "subtype": "success", "is_error": False, "result": "OK"},
    )
    return "\n".join(json.dumps(line) for line in lines)


def demo_figures(*, claimed: bool) -> dict:
    """A 5-hour window a third spent, a week half spent, and Fable's own week past 75%."""
    now = time.time()
    week = now + 4 * 86400 + 3600
    fable = {"utilization": 0.81, "resets_at": week, "at_limit": False}
    return {
        "status": "allowed",
        "unifiedWindows": {
            "five_hour": {"utilization": 0.38, "resetsAt": now + 72 * 60, "status": "allowed"},
            "seven_day": {"utilization": 0.48, "resetsAt": week, "status": "allowed"},
        },
        "usageScopes": {"claimed": {"usage_scope": DEMO_SCOPE, **fable}, "others": {}} if claimed else {"others": {DEMO_SCOPE: fable}},
        "overageStatus": "allowed",
        "isUsingOverage": False,
    }


def seed(config, now: datetime | None = None) -> None:
    """Fill the demo's cache with a sync of made-up pull requests, one or more in each lane."""
    from review_docket import db
    from review_docket.sync import Syncer

    from .fakes import FakeGitHub, pr_node

    now = now or datetime.now(timezone.utc)

    def ago(days: float = 0, hours: float = 0) -> str:
        return (now - timedelta(days=days, hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    me = {"__typename": "User", "login": "me"}
    github = FakeGitHub(viewer="me")
    github.add_pr(
        pr_node("D1", CORE, 101, title="feat: add a cache for content libraries", author={"login": "alice"},
                createdAt=ago(1), updatedAt=ago(1), reviewRequests={"nodes": [{"requestedReviewer": me}]},
                body="Adds a small cache in front of the library lookups.\n\nCloses #90."),
        "review-requested:@me",
    )
    github.add_pr(
        pr_node(
            "D2", CORE, 102, title="fix: parse dates in the importer", author={"login": "bob"},
            createdAt=ago(6), updatedAt=ago(hours=3),
            viewerLatestReview={"reviewState": "CHANGES_REQUESTED", "submittedAt": ago(4), "reviewCommit": {"oid": "old"}},
            latestOpinionatedReviews={"nodes": [{"author": me, "reviewState": "CHANGES_REQUESTED", "submittedAt": ago(4)}]},
            timelineItems={"totalCount": 3, "nodes": [
                _review("E1", "me", ago(4), "CHANGES_REQUESTED", "A few things inline."),
                _commit("E2", ago(hours=5), "Use the tokenizer", "bob"),
                _comment("E3", "bob", ago(hours=3), "Addressed everything, ready for another look."),
            ]},
        ),
        "reviewed-by:@me",
    )
    github.add_pr(
        pr_node(
            "D3", PLATFORM, 2001, title="refactor: move grading signals into their own app", author={"login": "carol"},
            createdAt=ago(9), updatedAt=ago(2),
            # Reviewed at the head commit: nothing pushed since, so it is the author's turn.
            viewerLatestReview={"reviewState": "CHANGES_REQUESTED", "submittedAt": ago(2), "reviewCommit": {"oid": "sha-2001"}},
            latestOpinionatedReviews={"nodes": [{"author": me, "reviewState": "CHANGES_REQUESTED", "submittedAt": ago(2)}]},
            timelineItems={"totalCount": 1, "nodes": [_review("E4", "me", ago(2), "CHANGES_REQUESTED", "The tests need a look.")]},
        ),
        "reviewed-by:@me",
    )
    github.add_pr(
        pr_node(
            "D7", PLATFORM, 2003, title="fix: keep the course outline in order after a move", author={"login": "frank"},
            createdAt=ago(5), updatedAt=ago(1), reviewDecision="REVIEW_REQUIRED",       # the repository wants two approvals
            viewerLatestReview={"reviewState": "APPROVED", "submittedAt": ago(1), "reviewCommit": {"oid": "sha-2003"}},
            latestOpinionatedReviews={"nodes": [{"author": me, "reviewState": "APPROVED", "submittedAt": ago(1)}]},
            timelineItems={"totalCount": 1, "nodes": [_review("E6", "me", ago(1), "APPROVED")]},
        ),
        "reviewed-by:@me",
    )
    github.add_pr(
        pr_node(
            "D4", CORE, 103, title="docs: explain how to run the importer", author={"login": "me"}, viewerDidAuthor=True,
            createdAt=ago(3), updatedAt=ago(1), reviewDecision="APPROVED",
            latestOpinionatedReviews={"nodes": [{"author": {"__typename": "User", "login": "dana"}, "reviewState": "APPROVED",
                                                 "submittedAt": ago(1)}]},
            timelineItems={"totalCount": 1, "nodes": [_review("E5", "dana", ago(1), "APPROVED", "Looks good.")]},
        ),
        "author:@me",
    )
    github.add_pr(
        pr_node("D5", PLATFORM, 2002, title="feat: let staff export grades as CSV", author={"login": "erin"},
                createdAt=ago(70), updatedAt=ago(45), reviewRequests={"nodes": [{"requestedReviewer": me}]}),
        "review-requested:@me",
    )
    github.add_pr(
        pr_node("D6", CORE, 104, title="chore: upgrade the test requirements", author={"login": "me"}, viewerDidAuthor=True,
                isDraft=True, createdAt=ago(2), updatedAt=ago(hours=8)),
        "author:@me",
    )
    conn = db.connect(config.cache_db_path)
    try:
        stats = Syncer(config, conn, github).run()
    finally:
        conn.close()
    seed_log(config, now, stats)


def seed_log(config, now: datetime, stats) -> None:
    """Made-up lines for the log the top bar's age opens: a morning of syncs, one that failed, a pull request fetched
    after a change on GitHub, a reading, and last, the sync that seeded the demo."""
    from review_docket import synclog
    from review_docket.synclog import Attempt

    def ago(minutes: float) -> str:
        return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    hour = (now + timedelta(minutes=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        Attempt("sync", "start", ago(185), 5.8, requests=18, bytes=412_000, points=18, tracked=6, updated=6),
        Attempt("sync", "schedule", ago(175), 1.3, requests=4, bytes=39_000, points=4, tracked=6, updated=0),
        Attempt("sync", "schedule", ago(165), 31.2, requests=6, error="GitHub kept returning 502: Bad Gateway"),
        Attempt("sync", "schedule", ago(155), 3.9, requests=12, bytes=188_000, points=12, tracked=6, updated=3),
        Attempt("read", "after-sync", ago(154), 52.0, updated=3, cost_usd=0.24),
        Attempt("sync", "you", ago(40), 4.1, requests=14, bytes=202_000, points=14, tracked=6, updated=2),
        Attempt("refresh", "github", ago(12), 0.8, requests=1, bytes=24_000, points=1, updated=1),
        Attempt("read", "after-change", ago(11), 14.0, updated=1, cost_usd=0.06, failed=0),
        Attempt("sync", "start", ago(0), 2.6, requests=stats.requests, bytes=96_000, points=stats.cost,
                remaining=4_870, quota=5_000, reset_at=hour, tracked=stats.tracked, updated=stats.fetched),
    ]
    for line in lines:
        synclog.record(config.cache_db_path, line)


def _comment(event_id: str, who: str, at: str, body: str) -> dict:
    return {"__typename": "IssueComment", "id": event_id, "author": {"__typename": "User", "login": who},
            "createdAt": at, "url": f"https://github.com/{CORE}/pull/102#c-{event_id}", "body": body}


def _review(event_id: str, who: str, at: str, state: str, body: str = "") -> dict:
    return {"__typename": "PullRequestReview", "id": event_id, "author": {"__typename": "User", "login": who},
            "reviewState": state, "submittedAt": at, "createdAt": at, "url": f"https://github.com/{CORE}/pull/102#r-{event_id}",
            "body": body, "reviewCommit": {"oid": "old"}, "comments": {"totalCount": 0}}


def _commit(event_id: str, at: str, message: str, who: str) -> dict:
    return {"__typename": "PullRequestCommit", "id": event_id,
            "prCommit": {"oid": event_id, "committedDate": at, "messageHeadline": message, "author": {"name": who, "user": {"login": who}}}}


if __name__ == "__main__":
    sys.exit(main())
