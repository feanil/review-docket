"""The web app's side of Claude review sessions, with Claude Code itself faked."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from review_docket import db
from review_docket.sync import Syncer
from review_docket.web import SyncManager, create_app

from .fakes import FakeGitHub, pr_node
from .test_sessions import World, said

CORE = "openedx/openedx-core"
ADVISORY = "openedx/openedx-core-ghsa-1234-abcd"
FETCH = {"X-Requested-With": "fetch"}
ME = {"__typename": "User", "login": "me"}


@pytest.fixture
def site(tmp_path):
    """A web app over two pull requests waiting for my review, one of them sensitive."""
    world = World(tmp_path)
    github = FakeGitHub()
    github.add_pr(
        pr_node("PR2", CORE, 2, title="Add a cache", author={"__typename": "User", "login": "bob"},
                reviewRequests={"nodes": [{"requestedReviewer": ME}]}),
        "review-requested:@me",
    )
    github.add_pr(
        pr_node("PR4", ADVISORY, 1, title="Secret fix for the parser", private=True,
                reviewRequests={"nodes": [{"requestedReviewer": ME}]}),
        "review-requested:@me",
    )
    conn = db.connect(world.config.cache_db_path)
    Syncer(world.config, conn, github).run()
    conn.close()
    app = create_app(
        world.config,
        sync_manager=SyncManager(world.config, run=lambda full: "ok"),
        session_manager=world.manager,
        background_sync=False,
        watch_sessions=False,
        allowed_hosts=("testserver",),
        clock=lambda: datetime(2030, 1, 1, 12, 5, tzinfo=timezone.utc),     # the fake world's own time
    )
    return TestClient(app), world


def lane(html, name, following):
    return html.split(f'id="lane-{name}"')[1].split(f'id="lane-{following}"')[0]


def only_session(world):
    (session,) = world.manager.store.all()
    return session


def test_every_row_offers_a_review_and_says_what_one_click_starts(site):
    client, _ = site
    html = client.get("/").text
    assert html.count('class="claude claude-start"') == 2
    assert "Start a Claude review: Full review, with opus at high effort" in html
    detail = client.get("/pr/PR2").text
    assert "No Claude session for this pull request yet." in detail
    assert '<option value="review" selected>Full review (opus, high)</option>' in detail
    assert '<option value="quick">Quick (haiku, low)</option>' in detail
    assert "Start review" in detail


def test_reviews_are_not_offered_until_a_notes_folder_is_configured(tmp_path):
    from review_docket.config import parse_config

    config = parse_config({}, base_dir=tmp_path)
    client = TestClient(create_app(config, background_sync=False, watch_sessions=False, allowed_hosts=("testserver",)))
    assert "claude-start" not in client.get("/").text
    assert client.post("/pr/PR2/session", headers=FETCH).status_code == 404     # nothing is tracked here at all


def test_starting_a_review_moves_the_pull_request_to_your_turn(site):
    client, world = site
    before = client.get("/sessions/status").json()
    assert before["moving"] is False
    assert "/pr/PR2" in client.get("/").text.split('id="lane-not_started"')[1]

    assert client.post("/pr/PR2/session", headers=FETCH).status_code == 204
    assert len(world.launched) == 1
    after = client.get("/sessions/status").json()
    assert after["moving"] is True and after["version"] != before["version"]

    html = client.get("/").text
    mine = lane(html, "your_turn", "ready")
    assert "/pr/PR2" in mine and "Claude started a first pass" in mine
    assert 'class="claude claude-running"' in mine
    assert "Claude: 1 working" in html
    assert f'data-sessions="{after["version"]}"' in html

    session = only_session(world)
    world.write(session.id, said(input_tokens=10))
    world.finish(session.id, cost=1.5)
    html = client.get("/").text
    assert "Review ready" in html and "$1.50" in html
    assert "Claude: 1 ready for you" in html
    # The row's button is now the way to the session's terminal, beside the list.
    assert f'href="/session/{session.id}/terminal"' in html and f'data-terminal="{session.id}"' in html
    assert f'action="/session/{session.id}/open"' not in html
    assert "1 of 2 pull requests" in client.get("/?session=1").text


def test_the_form_can_choose_a_profile_model_and_effort(site):
    client, world = site
    sent = client.post("/pr/PR2/session", content="profile=quick&model=sonnet&effort=xhigh", headers=FETCH)
    assert sent.status_code == 204
    command = world.launched[0]["command"]
    assert command[command.index("--model") + 1] == "sonnet"
    assert command[command.index("--effort") + 1] == "xhigh"
    # Blank choices mean "as the profile says".
    client.post("/pr/PR4/session", content="profile=quick&model=&effort=", headers=FETCH)
    command = world.launched[1]["command"]
    assert command[command.index("--model") + 1] == "haiku"


def test_refusals_come_back_as_a_sentence_for_the_page_to_show(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    again = client.post("/pr/PR2/session", headers=FETCH)
    assert (again.status_code, again.text) == (409, "A review of this pull request is already running.")
    assert client.post("/pr/PR2/session", content="effort=extreme", headers=FETCH).status_code == 409
    assert client.post("/pr/NOPE/session", headers=FETCH).status_code == 404

    session = only_session(world)
    still = client.post(f"/session/{session.id}/open", headers=FETCH)
    assert still.status_code == 409 and "still running" in still.text
    assert client.post("/session/not-a-session/open", headers=FETCH).status_code == 404
    assert client.post("/session/00000000-0000-0000-0000-000000000000/stop", headers=FETCH).status_code == 409


def test_open_stop_and_remove(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)

    assert client.post(f"/session/{session.id}/stop", headers=FETCH).status_code == 204
    assert world.signals
    world.runs[session.id].code = -15
    world.manager.tick()
    assert "You stopped the first pass." in client.get("/pr/PR2/sessions").text

    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    assert client.post(f"/session/{session.id}/open", headers=FETCH).status_code == 204
    assert world.handed_over[0][1] == session.id

    assert client.post(f"/session/{session.id}/remove", headers=FETCH).status_code == 204
    assert world.manager.store.all() == []
    assert "claude-start" in client.get("/").text


def test_the_session_list_says_when_it_is_worth_watching(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.write(session.id, said(input_tokens=10))
    world.manager.tick()
    running = client.get("/pr/PR2/sessions").text
    assert "<html" not in running and 'data-live="true"' in running
    assert "$ git diff" in running and ">Stop<" in running and "Open in terminal" not in running

    world.finish(session.id)
    finished = client.get("/pr/PR2/sessions").text
    assert 'data-live="false"' in finished
    assert "Open in terminal" in finished and "Draft is ready." in finished and ">Stop<" not in finished
    # Both places a session can be carried on, the terminal first. Nothing is running, so nothing to end.
    assert finished.index("Open in terminal") < finished.index("Open in desktop app")
    assert f'action="/session/{session.id}/open"' in finished and "End terminal" not in finished
    assert client.get("/pr/NOPE/sessions").status_code == 404


def test_what_claude_wrote_is_escaped(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.write(session.id, {"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "echo '<script>alert(1)</script>'"}}]}})
    world.manager.tick()
    html = client.get("/pr/PR2").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_a_sensitive_review_gives_nothing_away_while_masked(site):
    client, world = site
    world.checkout_error = f"`git fetch` failed: could not read {ADVISORY}"
    client.post("/pr/PR4/session", headers=FETCH)          # fails, and its error names the repository
    world.checkout_error = None
    client.post("/pr/PR4/session", headers=FETCH)
    running = world.manager.store.in_states("running")[0]
    world.write(running.id, {"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "name": "Read", "input": {"file_path": f"/code/{ADVISORY}/parser.py"}}]}})
    world.manager.tick()

    for path in ("/", "/pr/PR4", "/pr/PR4/sessions", "/?session=1"):
        html = client.get(path).text
        assert "ghsa" not in html and "Secret fix" not in html, path
    masked = client.get("/pr/PR4/sessions").text
    assert "The reason is hidden while masked." in masked and "Reviewing" in masked

    client.post("/sensitive", content="show=1", headers=FETCH)
    shown = client.get("/pr/PR4/sessions").text
    assert f"/code/{ADVISORY}/parser.py" in shown and "could not read" in shown


def test_another_site_cannot_start_or_open_anything(site):
    client, world = site
    crossed = client.post("/pr/PR2/session", headers={"Origin": "https://evil.example"})
    assert crossed.status_code == 403
    assert world.launched == [] and world.manager.store.all() == []
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.finish(session.id)
    for action in ("open", "stop", "remove"):
        refused = client.post(f"/session/{session.id}/{action}", headers={"Sec-Fetch-Site": "cross-site"})
        assert refused.status_code == 403
    assert world.handed_over == [] and world.manager.store.get(session.id) is not None


def test_a_plain_form_post_still_works_without_the_page_script(site):
    client, world = site
    sent = client.post("/pr/PR2/session", content="profile=review", headers={"Referer": "http://testserver/?group=epic"}, follow_redirects=False)
    assert (sent.status_code, sent.headers["location"]) == (303, "/?group=epic")
    assert len(world.launched) == 1
