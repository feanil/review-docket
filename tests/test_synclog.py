"""The top bar's age, the log of recent jobs behind it, and the panel the age opens."""

import json
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import review_docket
from review_docket import db, queries, synclog
from review_docket.ai import PassStats
from review_docket.config import parse_config
from review_docket.github import GitHubClient, GitHubError
from review_docket.sync import SyncStats
from review_docket.synclog import Attempt
from review_docket.web import SyncManager, create_app

NOW = datetime(2030, 1, 1, 14, 10, tzinfo=timezone.utc)
UTC = timezone.utc
FETCH = {"X-Requested-With": "fetch"}
SCRIPT = (Path(review_docket.__file__).parent / "static" / "app.js").read_text()


def ago(**span) -> str:
    return (NOW - timedelta(**span)).strftime(db.TIME_FORMAT)


# --------------------------------------------------------------------- the bar


def test_under_a_minute_the_age_is_now_and_never_0m():
    """The bar said "Synced 0m ago" for a page drawn within a minute of a sync, and "Synced just now" for one that
    heard of the sync as it ended. Both say "now", until the minute is up."""
    for seconds in (0, 1, 59):
        shown = synclog.bar(ago(seconds=seconds), None, 1200, False, NOW)
        assert (shown.words, shown.level, shown.label) == ("now", "ok", "Synced just now")
    shown = synclog.bar(ago(seconds=60), None, 1200, False, NOW)
    assert (shown.words, shown.label) == ("1m", "Synced 1 minute ago")
    assert synclog.bar(ago(minutes=4, seconds=30), None, 1200, False, NOW).words == "4m"


def test_the_bar_says_more_only_when_something_needs_you():
    stale = synclog.bar(ago(hours=3), None, 1200, False, NOW)
    assert (stale.words, stale.level, stale.label) == ("Last synced 3h ago", "stale", "Last synced 3 hours ago")
    assert synclog.bar(ago(minutes=20), None, 1200, False, NOW).words == "20m"        # twice the interval is not yet stale
    assert synclog.bar(ago(minutes=21), None, 1200, False, NOW).level == "stale"
    failed = synclog.bar(ago(hours=3), "sync", 1200, False, NOW)
    assert (failed.words, failed.level) == ("Sync failed", "failed")             # the reason before the age it causes
    assert synclog.bar(None, "sync", 1200, False, NOW).words == "Sync failed"
    assert synclog.bar(None, None, 1200, False, NOW).words == "Never synced"
    read = synclog.bar(ago(minutes=4), "read", 1200, False, NOW)
    assert (read.words, read.level) == ("Reading failed", "read-failed")
    budget = synclog.bar(ago(minutes=4), "budget", 1200, False, NOW)
    assert (budget.words, budget.level) == ("Reading stopped", "read-stopped")
    assert synclog.bar(ago(hours=3), "read", 1200, False, NOW).level == "stale"     # an old list matters more


def test_while_a_job_runs_the_bar_says_only_the_age():
    for failed in (None, "sync", "read"):
        shown = synclog.bar(ago(hours=3), failed, 1200, True, NOW)
        assert (shown.words, shown.level) == ("3h", "ok")
    assert synclog.bar(None, None, 1200, True, NOW).words == ""


def test_the_list_is_stale_after_two_intervals_or_an_hour_without_a_schedule():
    assert synclog.stale_after(10, True) == 1200
    assert synclog.stale_after(0, True) == 3600
    assert synclog.stale_after(10, False) == 3600


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run the page's script")
def test_the_page_words_the_age_as_the_server_does():
    """The server draws the bar's words with the page, and the page's script works them out again as time passes.
    Each says what the other would, at every turn of the units."""
    def function(name: str) -> str:
        head = f"  function {name}("
        return head.strip() + SCRIPT.split(head)[1].split("\n  }\n")[0] + "\n}\n"

    units = next(line for line in SCRIPT.splitlines() if "const AGE_UNITS = " in line).strip()
    spans = [0, 59, 60, 61, 119, 3599, 3600, 7199, 86399, 86400, 13 * 86400, 14 * 86400, 40 * 86400]
    cases = [
        {"last": None if seconds is None else ago(seconds=seconds), "failed": failed, "running": running, "stale": stale}
        for seconds in (None, *spans)
        for failed in (None, "sync", "read", "budget")
        for running in (False, True)
        for stale in (1200, 3600)
    ]
    harness = f"""
let syncBox;
{units}
{function("age")}
{function("describeAge")}
const now = {int(NOW.timestamp() * 1000)};
Date.now = () => now;
const out = {json.dumps(cases)}.map((c) => {{
  syncBox = {{ dataset: {{ last: c.last || "", failed: c.failed || "", running: String(c.running), staleAfter: String(c.stale) }} }};
  return describeAge();
}});
console.log(JSON.stringify(out));
"""
    said = json.loads(subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=True).stdout)
    for case, page in zip(cases, said, strict=True):
        server = synclog.bar(case["last"], case["failed"], case["stale"], case["running"], NOW)
        assert page == [server.words, server.level, server.label], case


# --------------------------------------------------------------------- the log


def test_the_log_keeps_the_latest_and_says_whether_the_last_sync_failed(tmp_path):
    path = tmp_path / "cache.db"
    for number in range(synclog.KEPT + 5):
        synclog.record(path, Attempt("sync", "schedule", ago(minutes=500 - number), 1.0, updated=number))
    conn = db.connect(path)
    try:
        log = synclog.recent(conn)
        assert len(log) == synclog.KEPT and log[0].updated == synclog.KEPT + 4 and log[-1].updated == 5
        assert not synclog.sync_failed(conn)
    finally:
        conn.close()
    synclog.record(path, Attempt("sync", "you", ago(minutes=1), 30.5, error="GitHub kept returning 502"))
    synclog.record(path, Attempt("read", "after-sync", ago(seconds=10), 4.0, updated=1))    # not a sync: no matter
    conn = db.connect(path)
    try:
        assert synclog.sync_failed(conn)
    finally:
        conn.close()


def test_the_github_client_counts_what_it_is_sent_and_keeps_its_hour():
    rate = {"cost": 1, "limit": 5000, "remaining": 4321, "resetAt": "2030-01-01T15:00:00Z"}
    body = json.dumps({"data": {"viewer": {"login": "me"}, "rateLimit": rate}})
    with GitHubClient("token", transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))) as github:
        github.query(queries.VIEWER)
        github.query(queries.VIEWER)
        assert synclog.traffic(github) == {
            "requests": 2, "bytes": 2 * len(body.encode()), "points": 2, "remaining": 4321, "quota": 5000,
            "reset_at": "2030-01-01T15:00:00Z",
        }
    assert "limit" in queries.RATE_LIMIT


# --------------------------------------------------------------------- the panel


def a_view(tmp_path, attempts, *, last_sync=None, state=None, stale_after=1200, scheduled=True):
    path = tmp_path / "cache.db"
    for attempt in attempts:
        synclog.record(path, attempt)
    conn = db.connect(path)
    try:
        if last_sync:
            db.set_meta(conn, "last_sync", last_sync)
            conn.commit()
        base = {"running": False, "phase": None, "progress": None, "read_error": None, "over_budget": False, "next_sync_at": None}
        return synclog.build_view(conn, {**base, **(state or {})}, stale_after=stale_after, scheduled=scheduled, now=NOW, zone=UTC)
    finally:
        conn.close()


def test_the_panel_leads_with_the_last_sync_and_what_followed_it(tmp_path):
    view = a_view(tmp_path, [
        Attempt("sync", "you", ago(minutes=20), 4.1, requests=16, bytes=202_000, tracked=61, updated=5),
        Attempt("refresh", "github", ago(minutes=9), 0.8, requests=1, bytes=24_000, updated=1),
        Attempt("sync", "schedule", ago(minutes=4), 3.24, requests=14, bytes=186_400, points=14, remaining=4912,
                quota=5000, reset_at="2030-01-01T14:41:00Z", tracked=61, updated=2),
        Attempt("read", "after-sync", ago(minutes=3), 41.0, updated=2, cost_usd=0.14),
    ], last_sync=ago(minutes=4), state={"next_sync_at": NOW.timestamp() + 360})
    assert (view.title, view.tone, view.doing) == ("Synced 4 minutes ago", "ok", "next in 6 min")
    assert view.facts == ("2:06 pm, on schedule. 61 tracked, 2 updated.", "3.2 s, 14 requests, 186 KB.")
    assert view.claude == synclog.Line("2:07 pm", "Claude then read 2 pull requests: 41 s, $0.14.", False)
    assert view.quota == synclog.Quota(2, "ok", "4,912 of 5,000 points left. Resets 2:41 pm, in 31 min.")
    assert view.earlier == (
        synclog.Line("2:01 pm", "One pull request, after a change on GitHub: updated. 0.8 s"),
        synclog.Line("1:50 pm", "As you asked. 5 updated. 4.1 s, 202 KB"),
    )


def test_the_panel_lists_only_the_latest_ten_before_the_last_sync(tmp_path):
    """No more than fit without scrolling. The log keeps more, so that the last sync is found among them."""
    view = a_view(tmp_path, [
        *(Attempt("sync", "schedule", ago(minutes=200 - number), 1.0, tracked=4, updated=number) for number in range(15)),
        Attempt("sync", "schedule", ago(minutes=4), 1.0, tracked=4, updated=0),
    ], last_sync=ago(minutes=4))
    assert synclog.SHOWN == 10 and synclog.KEPT > synclog.SHOWN
    assert [line.words.split(" ")[0] for line in view.earlier] == [str(number) for number in range(14, 4, -1)]


def test_after_a_failure_the_panel_says_why_and_how_old_the_list_is(tmp_path):
    view = a_view(tmp_path, [
        Attempt("sync", "schedule", ago(minutes=14), 1.4, requests=4, bytes=41_000, tracked=61, updated=0),
        Attempt("sync", "schedule", ago(minutes=4), 31.0, requests=6, error="GitHub kept returning 502: Bad Gateway"),
    ], last_sync=ago(minutes=14))
    assert (view.bar.words, view.failed, view.title, view.tone) == ("Sync failed", "sync", "Sync failed", "failed")
    assert view.facts == ("2:06 pm: GitHub kept returning 502: Bad Gateway.", "31 s, 6 requests. The list is from 1:56 pm.")
    assert view.earlier == (synclog.Line("1:56 pm", "No changes. 1.4 s, 41 KB"),)
    page = a_view(tmp_path / "page", [
        Attempt("sync", "schedule", ago(minutes=4), 31.0, error="GitHub kept returning 502: <html><title>Unicorn!</title>\n<p>Sorry.</p></html>"),
    ])
    assert page.facts[0] == "2:06 pm: GitHub kept returning 502: Unicorn! Sorry."


def test_the_panel_says_what_a_job_under_way_is_doing_or_that_nothing_syncs_by_itself(tmp_path):
    reading = a_view(tmp_path / "a", [], last_sync=ago(minutes=1), state={"running": True, "phase": "read", "progress": "3 of 12"})
    assert reading.doing == "Claude is reading 3 of 12…"
    assert a_view(tmp_path / "b", [], state={"running": True, "phase": "sync"}).doing == "Syncing now…"
    alone = a_view(tmp_path / "c", [], last_sync=ago(hours=2), stale_after=3600, scheduled=False)
    assert (alone.doing, alone.title, alone.tone) == ("syncs when you ask", "Last synced 2 hours ago", "stale")
    assert alone.facts == ("The list is from 12:10 pm.",)
    assert a_view(tmp_path / "d", []).title == "Never synced"


def test_a_reading_that_failed_is_said_under_the_heading_and_github_near_its_limit_in_amber(tmp_path):
    view = a_view(tmp_path, [
        Attempt("sync", "schedule", ago(minutes=30), 3.0, remaining=900, quota=5000, reset_at="2030-01-01T14:41:00Z",
                tracked=4, updated=0),
        Attempt("read", "you", ago(minutes=2), 1.0, error="Not logged in"),
    ], last_sync=ago(minutes=30), state={"read_error": "Not logged in"}, stale_after=3600)
    assert (view.bar.words, view.failed) == ("Reading failed", "read")
    assert view.claude == synclog.Line("2:08 pm", "Claude could not read: Not logged in.", True)
    later = a_view(tmp_path / "later", [
        Attempt("sync", "schedule", ago(minutes=30), 3.0, tracked=4, updated=1),
        Attempt("read", "after-change", ago(minutes=20), 9.0, updated=1, cost_usd=0.05),
        Attempt("sync", "schedule", ago(minutes=4), 3.0, tracked=4, updated=0),
    ], last_sync=ago(minutes=4))
    assert later.claude is None          # a reading before the last sync goes with the rest, a name kept as it is
    assert later.earlier[0].words == "After a change on GitHub. Claude read 1 pull request: 9.0 s, $0.05."
    assert (view.quota.percent, view.quota.level) == (82, "near")


def test_a_quota_figure_from_before_github_s_hour_reset_is_not_shown_as_current(tmp_path):
    view = a_view(tmp_path, [
        Attempt("sync", "schedule", ago(hours=2), 3.0, remaining=0, quota=5000, reset_at="2030-01-01T12:41:00Z"),
    ], last_sync=ago(hours=2))
    assert view.quota == synclog.Quota(None, "ok", "Reset 12:41 pm, after these figures.")


# --------------------------------------------------------------------- the app


def settle(manager):
    for _ in range(500):
        if not manager.snapshot(None)["running"]:
            return
        threading.Event().wait(0.01)


def test_each_job_leaves_a_line_and_the_page_shows_them(tmp_path):
    config = parse_config({"ai": {"enabled": True}}, base_dir=tmp_path)
    reads = iter([PassStats(read=2, cost_usd=0.14), PassStats()])

    def run(full):
        conn = db.connect(config.cache_db_path)
        db.set_meta(conn, "last_sync", db.utc_now())
        conn.commit()
        conn.close()
        return SyncStats(tracked=4, fetched=2, requests=7, cost=3, remaining=4990)

    manager = SyncManager(config, run=run, read=lambda only, force, progress: next(reads), refresh=lambda pr_id: False)
    client = TestClient(create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",)))
    client.post("/sync", headers=FETCH)
    settle(manager)
    manager.refresh("PR1")
    client.post("/sync", headers=FETCH)
    settle(manager)

    conn = db.connect(config.cache_db_path)
    try:
        log = synclog.recent(conn)
    finally:
        conn.close()
    # The second sync's reading read nothing, which is most of them, and left no line.
    assert [(attempt.job, attempt.cause) for attempt in log] == [
        ("sync", "you"), ("refresh", "github"), ("read", "after-sync"), ("sync", "you"),
    ]
    assert (log[0].tracked, log[0].updated, log[0].requests, log[0].points, log[0].remaining) == (4, 2, 7, 3, 4990)

    state = client.get("/sync/status").json()
    assert (state["failed"], state["stale_after"]) == (None, 3600)
    page = client.get("/").text
    assert '<span id="sync-text">now</span>' in page and "0m" not in page.split('<header class="bar">')[1].split("</header>")[0]
    panel = client.get("/sync/details").text
    assert "Synced just now" in panel and "as you asked. 4 tracked, 2 updated." in panel
    assert "One pull request, after a change on GitHub: no changes." in panel
    assert "Claude read 2 pull requests: " in panel and "syncs when you ask" in panel


def test_a_failed_sync_and_a_failed_fetch_are_logged_and_the_bar_says_so(tmp_path):
    config = parse_config({}, base_dir=tmp_path)

    def fail(full):
        raise GitHubError("GitHub kept returning 502: Bad Gateway")

    def refuse(pr_id):
        raise GitHubError("GitHub rejected the token (401).")

    manager = SyncManager(config, run=fail, refresh=refuse)
    client = TestClient(create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",)))
    client.post("/sync", headers=FETCH)
    settle(manager)
    with pytest.raises(GitHubError):
        manager.refresh("PR1")

    assert client.get("/sync/status").json()["failed"] == "sync"
    page = client.get("/").text
    assert '<span id="sync-text">Sync failed</span>' in page and 'data-level="failed"' in page
    panel = client.get("/sync/details").text
    assert "GitHub kept returning 502: Bad Gateway." in panel and "Nothing has synced yet." in panel
    assert "Could not fetch one pull request: GitHub rejected the token (401)." in panel
