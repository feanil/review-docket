"""The web app's side of Claude's readings, with Claude itself faked."""

import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from review_docket import db
from review_docket.ai import ReadingPass
from review_docket.sync import Syncer, SyncStats
from review_docket.web import SyncManager, create_app

from .test_ai import CORE, FakeAnalyst, a_cache, comment

FETCH = {"X-Requested-With": "fetch"}
# The conversations in the cache are from early December 2026. Without a fixed clock these
# tests would start failing once those dates were old enough to count as stalled.
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def make_site(tmp_path, **ai_settings):
    config, conn, github = a_cache(tmp_path, **ai_settings)
    analyst = FakeAnalyst(next_move="author", confidence="high", reason="Alice says she is <b>still</b> working on the tests.", waiting_on="@alice")

    def read(only, force, progress):
        local = db.connect(config.cache_db_path)
        try:
            return ReadingPass(config, local, analyst).run(only=only, force=force, progress=progress)
        finally:
            local.close()

    manager = SyncManager(config, run=lambda full: SyncStats(tracked=3), read=read)
    app = create_app(config, sync_manager=manager, background_sync=False, watch_sessions=False,
                     allowed_hosts=("testserver",), clock=lambda: NOW)
    return TestClient(app), config, conn, github, analyst, manager


@pytest.fixture
def site(tmp_path):
    return make_site(tmp_path)


def settle(client):
    for _ in range(400):
        state = client.get("/sync/status").json()
        if not state["running"]:
            return state
        time.sleep(0.005)
    raise AssertionError("the background work never finished")


def lane(html, name, following):
    return html.split(f'id="lane-{name}"')[1].split(f'id="lane-{following}"')[0]


def test_a_reading_moves_the_row_and_says_where_it_came_from(site):
    client, config, conn, _, analyst, _ = site
    # By the rules, Alice replied and pushed since my review: my turn.
    assert "/pr/PR1" in lane(client.get("/").text, "your_turn", "ready")
    ReadingPass(config, conn, analyst).run()

    html = client.get("/").text
    theirs = lane(html, "their_turn", "blocked")
    assert "/pr/PR1" in theirs
    assert "Alice says she is &lt;b&gt;still&lt;/b&gt; working on the tests." in theirs       # escaped, like everything else
    assert "Claude's reading" in theirs
    assert "The rules alone say: @alice pushed 2 commits and replied once since you requested changes" in theirs
    # The unstarted one is marked too: its row now says the author is not ready.
    assert html.count('class="tag tag-read"') == 2
    # And there is no filter in the left rail for rows a reading changed.
    assert "Changed by Claude" not in html and "read=1" not in html


def test_the_detail_panel_shows_the_reading_its_evidence_and_its_effect(site):
    client, config, conn, _, analyst, _ = site
    assert "Not read yet." in client.get("/pr/PR1").text
    ReadingPass(config, conn, analyst).run()
    html = client.get("/pr/PR1").text
    assert "Claude's reading of the conversation" in html
    assert "It is the author&#39;s move." in html and "Waiting on @alice." in html and "high confidence" in html
    assert "“Addressed everything, ready for another look.”" in html
    assert f'href="https://github.com/{CORE}/pull/1#c-E4"' in html
    assert "This reading decided the lane." in html
    assert "by claude-test-1, for $0.02" in html
    assert "Read again" in html
    # The unstarted one was read too, but a reading never starts a review for you.
    other = client.get("/pr/PR2").text
    assert "not ready yet" in other and "This reading is shown on the row" in other


def test_an_out_of_date_reading_is_shown_but_not_used(site):
    client, config, conn, github, analyst, _ = site
    ReadingPass(config, conn, analyst).run()
    github.prs["PR1"]["timelineItems"]["nodes"].append(comment("E9", "alice", "2026-12-04T00:00:00Z", "Okay, now it really is ready."))
    github.prs["PR1"]["updatedAt"] = "2026-12-04T00:00:00Z"
    Syncer(config, conn, github).run()

    assert "/pr/PR1" in lane(client.get("/").text, "your_turn", "ready")       # back to what the rules say
    detail = client.get("/pr/PR1").text
    assert "Out of date: the pull request has changed since Claude read it" in detail
    assert "This reading decided the lane." not in detail


def test_read_again_queues_one_pull_request(site):
    client, _, _, _, analyst, _ = site
    before = client.get("/sync/status").json()["generation"]
    asked = client.post("/pr/PR1/read", headers=FETCH)
    assert asked.status_code == 200
    state = settle(client)
    assert state["generation"] == before + 1 and state["read_error"] is None
    assert state["read_summary"] == "Claude read 1."
    assert len(analyst.prompts) == 1 and "Fix the parser" in analyst.prompts[0]
    assert "/pr/PR1" in lane(client.get("/").text, "their_turn", "blocked")
    assert client.post("/pr/NOPE/read", headers=FETCH).status_code == 404


def test_a_sync_is_followed_by_a_reading_pass(site):
    client, _, _, _, analyst, _ = site
    client.post("/sync", headers=FETCH)
    state = settle(client)
    assert state["summary"] == "3 tracked, 0 refetched." and state["read_summary"] == "Claude read 2."
    assert state["generation"] == 2                          # one for the sync, one for the reading
    assert len(analyst.prompts) == 2
    client.post("/sync", headers=FETCH)
    settle(client)
    assert len(analyst.prompts) == 2                         # nothing changed, so nothing was read again


def test_a_failed_pass_is_reported_beside_the_sync(site):
    """The top bar says so in two words, and the panel its age opens says why."""
    client, _, _, _, analyst, _ = site
    analyst.fail_with = "Not logged in"
    client.post("/read", headers=FETCH)
    state = settle(client)
    assert state["read_error"] == "Not logged in" and state["error"] is None and state["failed"] == "read"
    html = client.get("/").text
    assert '<span id="sync-text">Reading failed</span>' in html and 'data-level="read-failed"' in html
    assert '<p class="sync-claude is-failed">Claude could not read: Not logged in.</p>' in html
    assert "Claude could not read this" in client.get("/pr/PR1").text


def test_sensitive_pull_requests_are_withheld_unless_allowed(site, tmp_path):
    client, _, _, _, analyst, _ = site
    refused = client.post("/pr/PR4/read", headers=FETCH)
    assert refused.status_code == 409 and "sensitive" in refused.text
    assert "this pull request is sensitive" in client.get("/pr/PR4").text
    assert analyst.prompts == []

    client, config, conn, _, analyst, _ = make_site(tmp_path / "allowed", sensitive=True)
    analyst.answer.update(next_move="outside", reason="Bob says the SQL injection fix waits on the embargo date.", waiting_on="the embargo date")
    ReadingPass(config, conn, analyst).run(only="PR4")
    for path in ("/", "/pr/PR4"):
        html = client.get(path).text
        assert "SQL injection" not in html and "embargo" not in html and "ghsa" not in html, path
    assert "/pr/PR4" in lane(client.get("/").text, "blocked", "stalled")        # the lane is still corrected
    assert "Its reasons are hidden while masked." in client.get("/").text
    client.post("/sensitive", content="show=1", headers=FETCH)
    assert "Bob says the SQL injection fix waits on the embargo date." in client.get("/pr/PR4").text


def test_nothing_about_readings_shows_when_the_feature_is_off(tmp_path):
    client, config, conn, _, analyst, _ = make_site(tmp_path, enabled=False)
    ReadingPass(config, conn, analyst).run()                 # readings exist, but the feature is off
    html = client.get("/").text
    assert "Claude's reading" not in html
    assert "/pr/PR1" in lane(html, "your_turn", "ready")
    assert "Claude's reading" not in client.get("/pr/PR1").text
    assert client.post("/pr/PR1/read", headers=FETCH).status_code == 409
    assert client.post("/read", headers=FETCH).status_code == 409
    client.post("/sync", headers=FETCH)
    assert settle(client)["read_summary"] is None and analyst.prompts.__len__() == 2


def test_another_site_cannot_spend_your_money_on_readings(site):
    client, _, _, _, analyst, _ = site
    assert client.post("/read", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/pr/PR1/read", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    settle(client)
    assert analyst.prompts == []
