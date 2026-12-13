"""The web app's side of Claude review sessions, with Claude Code itself faked."""

import json
import os
import re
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
    # The button opens a list of the ways to start one. The usual way is first and says what it is.
    menu = html.split('data-id="PR2"')[1].split("</article>")[0].split('<details class="review-menu">')[1].split("</details>")[0]
    assert '<summary class="claude claude-start"' in menu and ">Review</summary>" in menu
    choices = re.split(r'class="choice(?: choice-(?:default|more))?"', menu)[1:]
    assert len(choices) == 3
    assert "Start a review the usual way: Full review, with opus at high effort" in choices[0]
    assert '<span class="choice-name">Full review</span><span class="choice-how">opus, high · default</span>' in choices[0]
    assert '<span class="choice-name">Quick</span><span class="choice-how">haiku, low</span>' in choices[1]
    assert menu.count('action="/pr/PR2/session"') == 2
    assert 'name="profile" value="review"' in menu and 'name="profile" value="quick"' in menu
    # And the last is the way to anything else: the form in the pull request's details.
    assert 'href="/pr/PR2" data-detail data-tab="details"' in choices[2] and "Another model or effort" in choices[2]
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
    # It says which pull request's session it is there: a session can be on several.
    assert f'href="/session/{session.id}/terminal?pr=PR2"' in html and f'data-terminal="{session.id}"' in html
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


# ------------------------------------------------------ the pending review


def test_a_posted_review_is_said_on_the_row_and_in_the_details(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.draft(session.id)
    world.post_outcome = world.post_outcome.__class__(True, "Posted to GitHub as a pending review, with 1 comment on the lines.")
    world.finish(session.id)

    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert "Its review is on GitHub as a pending review." in row
    listed = client.get("/pr/PR2/sessions").text
    assert '<p class="fine">Posted to GitHub as a pending review, with 1 comment on the lines.</p>' in listed
    # It can be posted again, for when you have discarded that one and had Claude change the draft.
    assert f'action="/session/{session.id}/post"' in listed and "Post again as a pending review" in listed


def test_a_review_that_was_not_posted_says_why_and_offers_to_post_it(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.draft(session.id)
    world.post_outcome = world.post_outcome.__class__(False, "You already have a pending review on this pull request, so the draft was not posted.")
    world.finish(session.id)

    listed = client.get("/pr/PR2/sessions").text
    assert '<p class="session-error">You already have a pending review on this pull request, so the draft was not posted.</p>' in listed
    assert ">Post as a pending review</button>" in listed
    # The button says why not on the page, as any refused action does; once GitHub takes it, the note changes.
    refused = client.post(f"/session/{session.id}/post", headers=FETCH)
    assert refused.status_code == 409 and "already have a pending review" in refused.text
    world.post_outcome = world.post_outcome.__class__(True, "Posted to GitHub as a pending review.")
    assert client.post(f"/session/{session.id}/post", headers=FETCH).status_code == 204
    assert len(world.posted) == 3 and "Post again" in client.get("/pr/PR2/sessions").text
    assert client.post("/session/not-a-session/post", headers=FETCH).status_code == 404
    assert client.post(f"/session/{session.id}/post", headers={"Origin": "https://evil.example"}).status_code == 403


def test_why_a_sensitive_review_was_not_posted_is_hidden_while_masked(site):
    client, world = site
    client.post("/pr/PR4/session", headers=FETCH)
    session = only_session(world)
    world.draft(session.id)
    world.post_outcome = world.post_outcome.__class__(False, "GitHub did not take the pending review: src/secret_parser.py is not in the diff")
    world.finish(session.id)
    listed = client.get("/pr/PR4/sessions").text
    assert "secret_parser" not in listed and "Its review was not posted to GitHub. The reason is hidden while masked." in listed
    client.post("/sensitive", content="show=1", headers=FETCH)
    assert "secret_parser.py is not in the diff" in client.get("/pr/PR4/sessions").text
    # The draft of a sensitive pull request is kept with the notes that never leave this machine.
    assert world.config.data_dir in (world.config.notes_dir_for(sensitive=True) / "x").parents


# ------------------------------------------ the desktop window's strip and Claude panel

def test_a_pull_requests_standing_is_there_for_the_strip_over_its_panels(site):
    client, world = site
    standing = client.get("/pr/PR2/status").json()
    # As its row says it: asked to review, you have not started, and nobody knows since when.
    assert standing["tracked"] and (standing["lane"], standing["lane_title"]) == ("not_started", "Not started")
    assert standing["reason"] == "Your review was requested; you have not started."
    assert standing["times"].startswith("? | ") and standing["said"].startswith("Waiting for an unknown time, last updated")
    assert standing["review"] == ""
    # Where it is on GitHub, for the window to tell a link to it from any other. Only the window reads this.
    assert standing["github"] == "https://github.com/openedx/openedx-core/pull/2"
    assert client.get("/pr/PR4/status").json()["github"] == "https://github.com/openedx/openedx-core-ghsa-1234-abcd/pull/1"
    # A review that has started is the one its Claude panel shows.
    client.post("/pr/PR2/session", data={"profile": "quick"}, headers=FETCH)
    assert client.get("/pr/PR2/status").json()["review"] == only_session(world).id
    assert client.get("/pr/NOPE/status").status_code == 404


def test_a_claude_panel_with_no_review_offers_to_start_one_or_connect_a_session(site):
    client, _ = site
    page = client.get("/pr/PR2/claude").text
    assert 'id="claude-start" data-id="PR2"' in page and "No Claude session for this pull request yet." in page
    assert '<form method="post" action="/pr/PR2/session" data-start class="start">' in page
    assert '<option value="review" selected>Full review (opus, high)</option>' in page
    assert "Or connect a session you already have" in page and 'id="local-sessions"' in page
    # A masked pull request's panel names nothing of it.
    masked = client.get("/pr/PR4/claude").text
    assert "Secret fix" not in masked and "ghsa" not in masked.lower()
    assert client.get("/pr/NOPE/claude").status_code == 404


def test_a_review_started_from_a_page_that_asks_says_which_it_was(site):
    client, world = site
    answer = client.post("/pr/PR2/session", data={"profile": "quick"}, headers={**FETCH, "Accept": "application/json"})
    assert answer.json() == {"session": only_session(world).id}


def test_your_sessions_on_this_machine_are_offered_to_connect_with_sensitive_ones_masked(site, tmp_path):
    from review_docket.claude import LocalSession

    from .test_sessions import MINE, THEIRS, a_transcript

    client, world = site
    home = str(Path.home())
    world.local = [
        LocalSession(MINE, f"{home}/work/core", "feature-2", "Look at the cache", "2030-01-01T12:00:00Z"),
        LocalSession(THEIRS, "/srv/openedx-core-ghsa-1234-abcd", "fix", "Fix the secret thing", "2029-12-31T12:05:00Z"),
    ]
    offered = client.get("/claude/sessions", params={"pr": "PR2"}).json()["sessions"]
    mine, secret = offered
    assert mine == {
        "id": MINE, "title": "Look at the cache", "folder": "~/work/core", "branch": "feature-2", "hidden": False,
        "active": "5m", "on_branch": True, "here": False, "elsewhere": None,
    }
    assert (secret["title"], secret["folder"], secret["branch"], secret["hidden"], secret["active"]) == (None, None, None, True, "1d")
    client.cookies.set("show_sensitive", "1")
    assert client.get("/claude/sessions", params={"pr": "PR2"}).json()["sessions"][1]["title"] == "Fix the secret thing"
    client.cookies.clear()

    # Connected, it is this pull request's: a review in hand, shown in its Claude panel.
    a_transcript(world, tmp_path, MINE)
    answer = client.post("/pr/PR2/connect", data={"session": MINE}, headers={**FETCH, "Accept": "application/json"})
    assert answer.json() == {"session": MINE}
    assert [session.id for session in world.manager.store.for_pr("PR2")] == [MINE]
    assert client.get("/pr/PR2/status").json()["review"] == MINE
    offered = client.get("/claude/sessions", params={"pr": "PR2"}).json()["sessions"]
    assert offered[0]["here"] and offered[0]["elsewhere"] is None
    # Asked from another pull request's panel, it is already that one's.
    assert client.get("/claude/sessions", params={"pr": "PR4"}).json()["sessions"][0]["elsewhere"] == f"{CORE}#2"


def test_only_a_session_on_this_machine_can_be_connected_to_a_tracked_pull_request(site):
    from .test_sessions import ELSEWHERE

    client, _ = site
    assert client.post("/pr/PR2/connect", data={"session": "nonsense"}, headers=FETCH).status_code == 400
    refused = client.post("/pr/PR2/connect", data={"session": ELSEWHERE}, headers=FETCH)
    assert refused.status_code == 409 and "not on this machine" in refused.text
    assert client.post("/pr/NOPE/connect", data={"session": ELSEWHERE}, headers=FETCH).status_code == 404


# ------------------------------------------ a pull request's several sessions, in its Claude tab


def two_reviews(client, world):
    """Two reviews of PR2, both finished, the older first."""
    client.post("/pr/PR2/session", headers=FETCH)
    first = only_session(world)
    world.finish(first.id)
    world.now = "2030-01-01T12:01:00Z"
    client.post("/pr/PR2/session", data={"profile": "quick"}, headers=FETCH)
    second = next(session for session in world.manager.store.all() if session.id != first.id)
    world.finish(second.id)
    return first, second


def picker_of(html):
    return html.split('<div class="picker" id="picker"')[1].split("\n</div>")[0]


def test_the_claude_tab_shows_the_session_you_last_had_in_front_of_you(site):
    client, world = site
    first, second = two_reviews(client, world)
    # The one started last is the one asked for last: the tab shows it.
    assert client.get("/pr/PR2/status").json()["review"] == second.id
    # The tab's page says it has the first in front of you now.
    assert client.post("/pr/PR2/used", data={"session": first.id}, headers=FETCH).json() == {"changed": True}
    assert client.post("/pr/PR2/used", data={"session": first.id}, headers=FETCH).json() == {"changed": False}
    assert client.get("/pr/PR2/status").json()["review"] == first.id
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert f'data-tab-session="{first.id}"' in row
    # The row's own button still shows the session that matters most, which may be another.
    assert f'data-terminal="{second.id}"' in row
    # Only a session of the pull request's own, by its ID.
    assert client.post("/pr/PR4/used", data={"session": first.id}, headers=FETCH).status_code == 409
    assert client.post("/pr/PR2/used", data={"session": "nonsense"}, headers=FETCH).status_code == 404


def test_the_claude_tab_lists_its_sessions_and_the_ways_to_start_or_connect_another(site):
    client, world = site
    first, second = two_reviews(client, world)
    page = client.get(f"/session/{first.id}/terminal", params={"pr": "PR2"}).text
    assert "/static/claude-panel.js?v=" in page
    picker = picker_of(page)
    assert f'data-pr="PR2" data-session="{first.id}"' in picker
    # The one on show is named on the button, with how it was started; the list has both, newest first.
    summary = picker.split("<summary")[1].split("</summary>")[0]
    assert "Full review, with opus at high effort" in summary and '<span class="picker-count" aria-label="2 sessions">2</span>' in summary
    listed = re.findall(r'data-pick="([0-9a-f-]+)" data-pick-pr="PR2"', picker)
    assert listed == [second.id, first.id]
    assert f'href="/session/{second.id}/terminal?pr=PR2"' in picker
    assert picker.count('aria-current="true"') == 1 and f'data-pick="{first.id}" data-pick-pr="PR2" aria-current="true"' in picker
    # A state is named only for a session doing something or waiting on you: the one opened says nothing.
    assert ">Review ready</span>" in picker and ">Opened</span>" not in picker
    # Three ways to add one, each a dialog of the page's own.
    assert 'data-open-dialog="review-dialog">+ New review…' in picker
    assert 'data-open-dialog="blank-dialog">+ Blank session…' in picker
    assert 'data-open-dialog="connect-dialog">⇄ Connect a session you have…' in picker
    assert "shared-flag" not in picker                     # on no other pull request
    for dialog in ("review-dialog", "blank-dialog", "connect-dialog"):
        assert f'<dialog id="{dialog}" class="dialog' in page
    review = page.split('<dialog id="review-dialog"')[1].split("</dialog>")[0]
    assert '<form method="post" action="/pr/PR2/session" data-start class="start">' in review
    blank = page.split('<dialog id="blank-dialog"')[1].split("</dialog>")[0]
    assert '<form method="post" action="/pr/PR2/blank" data-start class="start">' in blank
    assert 'placeholder="Work on openedx-core#2"' in blank
    assert '<option value="opus" selected>opus</option>' in blank and '<option value="high" selected>high</option>' in blank
    connect = page.split('<dialog id="connect-dialog"')[1].split("</dialog>")[0]
    assert 'id="q"' in connect and 'id="local-sessions"' in connect
    assert picker_of(page) not in page.split("</header>")[1]          # the dialogs are not part of the list, which is redrawn

    # The page a pull request with no session has is only that: it has no list.
    assert "<div class=\"picker\"" not in client.get("/pr/PR2/claude").text
    # And the list alone, for the pages to keep it current.
    alone = client.get("/pr/PR2/claude/picker", params={"session": second.id}).text
    assert f'data-session="{second.id}"' in alone and alone.count("data-pick=") == 2
    assert client.get("/pr/NOPE/claude/picker").status_code == 404


def test_a_blank_session_is_started_from_its_dialog_and_goes_by_its_name(site):
    client, world = site
    asked = {**FETCH, "Accept": "application/json"}
    answer = client.post("/pr/PR2/blank", data={"name": "Draft the fix", "model": "sonnet", "effort": "low"}, headers=asked)
    session = only_session(world)
    assert answer.json() == {"session": session.id}
    assert (session.name, session.model, session.effort, session.state) == ("Draft the fix", "sonnet", "low", "finished")
    # Its Claude tab shows it, as for a review you start.
    assert client.get("/pr/PR2/status").json()["review"] == session.id
    picker = picker_of(client.get(f"/session/{session.id}/terminal", params={"pr": "PR2"}).text)
    assert '<span class="picker-how">Draft the fix</span>' in picker and '<span class="choice-how">Draft the fix</span>' in picker
    assert ">Blank session</span>" not in picker                 # nothing to say of its state: it waits for you
    # One without a name goes by the one it was given.
    client.post("/pr/PR2/blank", headers=asked)
    assert '<span class="choice-how">Work on openedx-core#2</span>' in client.get("/pr/PR2/claude/picker").text
    # Not while a first pass of the pull request runs, nor for one not tracked.
    client.post("/pr/PR2/session", headers=FETCH)
    refused = client.post("/pr/PR2/blank", headers=FETCH)
    assert refused.status_code == 409 and "first pass is over" in refused.text
    assert client.post("/pr/NOPE/blank", headers=FETCH).status_code == 404


def test_a_session_waiting_on_you_shows_on_the_list_while_another_is_in_front(site, tmp_path):
    client, world = site
    first, _ = two_reviews(client, world)
    picker = picker_of(client.get(f"/session/{first.id}/terminal", params={"pr": "PR2"}).text)
    # The newer review is ready and you have not opened it: the list's button says another needs you.
    assert 'class="picker-now others-need-you"' in picker


def test_a_session_of_yours_from_elsewhere_goes_by_the_name_claude_code_gives_it(site, tmp_path):
    from .test_sessions import MINE, a_transcript

    client, world = site
    a_transcript(world, tmp_path, MINE)
    worked = datetime(2030, 1, 1, 9, 5, tzinfo=timezone.utc).timestamp()      # its transcript was last written 3h ago
    os.utime(world.transcripts[MINE], (worked, worked))
    client.post("/pr/PR2/connect", data={"session": MINE}, headers=FETCH)
    client.post("/pr/PR2/session", headers=FETCH)
    started = next(session for session in world.manager.store.all() if session.id != MINE)
    world.finish(started.id)
    picker = picker_of(client.get(f"/session/{MINE}/terminal", params={"pr": "PR2"}).text)
    # Its name is on the button and in the list: the first thing you asked in it, with nothing better to go by.
    summary = picker.split("<summary")[1].split("</summary>")[0]
    assert '<span class="picker-how">Open a pull request for it.</span>' in summary
    mine = picker.split(f'data-pick="{MINE}"')[1].split("</a>")[0]
    assert '<span class="choice-how">Open a pull request for it.</span>' in mine
    # When it was last worked in, by its transcript, not when it began two days ago; and its ID, kept apart from a long name.
    assert f'<span class="choice-when">last worked in 3h ago · {MINE[:8]}</span>' in mine
    assert 'title="Open a pull request for it. You connected it here.' in mine and "A session of yours, with claude-opus-5-5." in mine
    # A review started here is still described by how it was started. With no transcript to go by, its record says when.
    theirs = picker.split(f'data-pick="{started.id}"')[1].split("</a>")[0]
    assert '<span class="choice-how">Full review, with opus at high effort</span>' in theirs
    assert f'<span class="choice-when">last worked in 5m ago · {started.id[:8]}</span>' in theirs
    # A name you give it in Claude Code takes the place of what you asked.
    with world.transcripts[MINE].open("a") as handle:
        handle.write(json.dumps({"type": "custom-title", "customTitle": "Cache the course outline", "sessionId": MINE}) + "\n")
    assert '<span class="choice-how">Cache the course outline</span>' in client.get("/pr/PR2/claude/picker", params={"session": MINE}).text


def test_the_name_of_a_session_on_a_sensitive_pull_request_is_masked_like_everything_else(site, tmp_path):
    from .test_sessions import MINE, THEIRS, a_transcript

    client, world = site
    a_transcript(world, tmp_path, MINE)
    client.post("/pr/PR2/connect", data={"session": MINE}, headers=FETCH)
    client.post("/pr/PR4/connect", data={"session": MINE}, headers=FETCH)        # on a sensitive one as well
    a_transcript(world, tmp_path, THEIRS)
    with world.transcripts[THEIRS].open("a") as handle:
        handle.write(json.dumps({"type": "custom-title", "customTitle": "Patch GHSA-abcd-1234 in the parser", "sessionId": THEIRS}) + "\n")
    client.post("/pr/PR2/connect", data={"session": THEIRS}, headers=FETCH)      # on PR2 alone, but named for an advisory
    masked = client.get("/pr/PR2/claude/picker", params={"session": MINE}).text
    assert "Open a pull request for it." not in masked and "ghsa" not in masked.lower()
    assert masked.count('<span class="choice-how">A session of yours, with claude-opus-5-5</span>') == 2
    client.cookies.set("show_sensitive", "1")
    shown = client.get("/pr/PR2/claude/picker", params={"session": MINE}).text
    assert '<span class="choice-how">Open a pull request for it.</span>' in shown
    assert '<span class="choice-how">Patch GHSA-abcd-1234 in the parser</span>' in shown


def test_a_session_on_several_pull_requests_is_flagged_with_a_way_to_each(site, tmp_path):
    from .test_sessions import MINE, a_transcript

    client, world = site
    a_transcript(world, tmp_path, MINE)
    client.post("/pr/PR2/connect", data={"session": MINE}, headers=FETCH)
    client.post("/pr/PR4/connect", data={"session": MINE}, headers=FETCH)
    page = client.get(f"/session/{MINE}/terminal", params={"pr": "PR2"}).text
    flag = page.split('<details class="shared-flag">')[1].split("</details>")[0]
    assert "⚠ Also on 1 other PR</summary>" in flag
    assert f'href="/session/{MINE}/terminal?pr=PR4" data-pick="{MINE}" data-pick-pr="PR4"' in flag
    # The other is sensitive, and masked like everywhere else.
    assert "A sensitive pull request" in flag and "ghsa" not in flag.lower() and "Secret fix" not in flag
    client.cookies.set("show_sensitive", "1")
    flag = client.get(f"/session/{MINE}/terminal", params={"pr": "PR2"}).text.split('<details class="shared-flag">')[1]
    assert f"{ADVISORY}#1" in flag and "Secret fix for the parser" in flag
    client.cookies.clear()

    # Shown for the other, it is that one's: its name, its list, its GitHub tab, and the flag points back.
    there = client.get(f"/session/{MINE}/terminal", params={"pr": "PR4"}).text
    assert 'data-pr="PR4"' in there and "<title>Claude: Sensitive pull request</title>" in there
    assert f"{CORE}#2" in there.split('<details class="shared-flag">')[1]
    # Asked for as a pull request whose session it is not, it is shown as the one it was connected to first.
    assert 'data-pr="PR2"' in client.get(f"/session/{MINE}/terminal", params={"pr": "NOPE"}).text
    assert 'data-pr="PR2"' in client.get(f"/session/{MINE}/terminal").text


def test_removing_a_session_from_one_pull_requests_list_leaves_it_on_the_others(site, tmp_path):
    from .test_sessions import MINE, a_transcript

    client, world = site
    a_transcript(world, tmp_path, MINE)
    client.post("/pr/PR2/connect", data={"session": MINE}, headers=FETCH)
    client.post("/pr/PR4/connect", data={"session": MINE}, headers=FETCH)
    detail = client.get("/pr/PR2").text
    assert f'action="/session/{MINE}/remove" data-async><input type="hidden" name="pr" value="PR2">' in detail
    assert client.post(f"/session/{MINE}/remove", data={"pr": "PR2"}, headers=FETCH).status_code == 204
    assert world.manager.store.for_pr("PR2") == [] and [s.id for s in world.manager.store.for_pr("PR4")] == [MINE]
    assert client.get("/pr/PR2/status").json()["review"] == "" and client.get("/pr/PR4/status").json()["review"] == MINE
    assert "shared-flag" not in client.get(f"/session/{MINE}/terminal", params={"pr": "PR4"}).text
    # From the last list it is on, it is gone.
    assert client.post(f"/session/{MINE}/remove", data={"pr": "PR4"}, headers=FETCH).status_code == 204
    assert world.manager.store.get(MINE) is None


def test_a_search_looks_through_all_your_sessions_for_every_word_but_not_inside_masked_ones(site):
    from review_docket.claude import LocalSession

    from .test_sessions import MINE, THEIRS

    client, world = site
    old = [LocalSession(f"{index:08x}-0000-4000-8000-000000000000", "/work/old", "main", f"Old session {index}", "2029-01-01T00:00:00Z")
           for index in range(40)]
    world.local = [
        LocalSession(MINE, "/work/core", "feature-2", "Look at the Cache", "2030-01-01T12:00:00Z"),
        LocalSession(THEIRS, "/srv/openedx-core-ghsa-1234-abcd", "fix", "Fix the cache injection", "2029-12-31T12:05:00Z"),
        *old,
    ]

    def found(words: str) -> list[str]:
        return [session["id"] for session in client.get("/claude/sessions", params={"pr": "PR2", "q": words}).json()["sessions"]]

    assert len(found("")) == 30                                  # the latest, without a search
    assert found("cache") == [MINE]                              # in any case; the masked one keeps its words to itself
    assert found("CACHE feature-2") == [MINE] and found("cache main") == []     # every word, anywhere in it
    assert found("core") == [MINE]                               # its folder
    assert found("session 39") == [old[39].id]                   # older than the 30 listed without a search
    assert len(found("old session")) == 30                       # and no more than those at once
    assert found(THEIRS[:8]) == [THEIRS]                         # a masked one is found by its ID alone
    client.cookies.set("show_sensitive", "1")
    assert found("injection") == [THEIRS]
