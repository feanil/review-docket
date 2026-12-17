"""The web app's side of Claude review sessions, with Claude Code itself faked."""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from review_docket import db
from review_docket.sync import Syncer, SyncStats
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
    return _site(tmp_path)


def _site(tmp_path, **settings):
    world = World(tmp_path, **settings)
    github = FakeGitHub()
    # Asked for the day before the fake world's own time, so that neither has been quiet long enough to stall.
    recent = {"createdAt": "2029-12-31T09:00:00Z", "updatedAt": "2029-12-31T09:00:00Z"}
    github.add_pr(
        pr_node("PR2", CORE, 2, title="Add a cache", author={"__typename": "User", "login": "bob"},
                reviewRequests={"nodes": [{"requestedReviewer": ME}]}, **recent),
        "review-requested:@me",
    )
    github.add_pr(
        pr_node("PR4", ADVISORY, 1, title="Secret fix for the parser", private=True,
                reviewRequests={"nodes": [{"requestedReviewer": ME}]}, **recent),
        "review-requested:@me",
    )
    conn = db.connect(world.config.cache_db_path)
    Syncer(world.config, conn, github).run()
    conn.close()
    app = create_app(
        world.config,
        sync_manager=SyncManager(world.config, run=lambda full: SyncStats()),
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


def bar(client, pr_id, session_id=""):
    """The parts of a pull request's Claude tab's bar that are redrawn: its list of sessions, and the session menu."""
    return client.get(f"/pr/{pr_id}/claude/picker", params={"session": session_id}).text


def session_menu(html):
    """What the session menu says of the session on show, and the actions it offers."""
    return html.split('<details class="session-menu">')[1]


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
    # One form, whose buttons each send their profile.
    assert menu.count('action="/pr/PR2/session"') == 1 and menu.count("<form") == 1
    assert 'name="profile" value="review"' in menu and 'name="profile" value="quick"' in menu
    assert "<fieldset" not in menu and 'name="environment"' not in menu       # none is set up, so none is offered
    # And the last is the way to anything else: the form in the pull request's Claude tab.
    assert 'href="/pr/PR2/claude"' in choices[2] and "data-claude" in choices[2] and "Another model or effort" in choices[2]
    panel = client.get("/pr/PR2/claude").text
    assert "No Claude session for this pull request yet." in panel
    assert '<option value="review" selected>Full review (opus, high)</option>' in panel
    assert '<option value="quick">Quick (haiku, low)</option>' in panel
    assert "Start review" in panel
    # The details have no part about Claude's sessions: those are the Claude tab's.
    detail = client.get("/pr/PR2").text
    assert "Claude review" not in detail and "session-list" not in detail and "Start review" not in detail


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


def test_the_form_starts_a_profiles_review_or_the_default_one_with_another_model_and_effort(site):
    client, world = site
    # A profile is all it sends: its model and effort are the profile's.
    assert client.post("/pr/PR2/session", content="profile=quick", headers=FETCH).status_code == 204
    command = world.launched[0]["command"]
    assert (command[command.index("--model") + 1], command[command.index("--effort") + 1]) == ("haiku", "low")
    # Other sends no profile, and a model and effort, both: the default profile's review with those.
    assert client.post("/pr/PR4/session", content="profile=&model=sonnet&effort=xhigh", headers=FETCH).status_code == 204
    command = world.launched[1]["command"]
    assert (command[command.index("--model") + 1], command[command.index("--effort") + 1]) == ("sonnet", "xhigh")
    assert {session.profile for session in world.manager.store.all()} == {"quick", "review"}
    # One without the other is refused, with why.
    refused = client.post("/pr/PR4/session", content="profile=&model=sonnet&effort=", headers=FETCH)
    assert refused.status_code == 409 and "Choose both a model and an effort" in refused.text


@pytest.fixture
def site_with_environments(tmp_path):
    """The same web app, with two environments that a review can be given."""
    folder = tmp_path / "src"
    folder.mkdir()
    environments = {
        "box": {"label": "Dev box", "add_dirs": [str(folder)], "allowed_tools": ["Bash(docker exec *)"],
                "prompt": "The code is at /mnt/pr-{number} in the box."},
        "clones": {"label": "My clones", "add_dirs": [str(folder)]},
    }
    return _site(tmp_path, environments=environments)


def test_environments_are_offered_unticked_beside_every_way_of_starting_a_review(site_with_environments):
    client, _ = site_with_environments
    html = client.get("/").text
    menu = html.split('data-id="PR2"')[1].split("</article>")[0].split('<details class="review-menu">')[1].split("</details>")[0]
    # Above the profiles, in the one form, so that what is ticked goes with whichever profile is chosen.
    using = menu.split('<fieldset class="choice-using">')[1].split("</fieldset>")[0]
    assert menu.index("choice-using") < menu.index("choice-default")
    assert "<legend>Using</legend>" in using
    assert '<input type="checkbox" name="environment" value="box"> Dev box' in using
    assert '<input type="checkbox" name="environment" value="clones"> My clones' in using
    assert "checked" not in using
    # The Claude tab's form has them too, with its profiles and with another model and effort.
    panel = client.get("/pr/PR2/claude").text
    form = panel.split('class="start"')[1].split("</form>")[0]
    assert '<fieldset class="start-using">' in form and "checked" not in form
    assert '<input type="checkbox" name="environment" value="box"> Dev box' in form


def test_the_form_gives_a_review_the_environments_ticked(site_with_environments):
    client, world = site_with_environments
    sent = client.post("/pr/PR2/session", content="environment=box&environment=clones&profile=quick", headers=FETCH)
    assert sent.status_code == 204
    (session,) = world.manager.store.all()
    assert (session.profile, session.environments) == ("quick", (("box", "Dev box"), ("clones", "My clones")))
    assert world.launched[0]["prompt"].endswith("The code is at /mnt/pr-2 in the box.\n")
    # The session's menu in its Claude tab says what it was given.
    assert "Quick using Dev box and My clones, with haiku at low effort." in bar(client, "PR2", session.id)
    # None ticked, none given; one that is not set up is refused, with why.
    assert client.post("/pr/PR4/session", content="profile=quick", headers=FETCH).status_code == 204
    assert {s.environments for s in world.manager.store.all()} == {(("box", "Dev box"), ("clones", "My clones")), ()}
    world.manager.store.update(session.id, state="stopped")
    refused = client.post("/pr/PR2/session", content="environment=tutor", headers=FETCH)
    assert refused.status_code == 409 and "There is no environment called 'tutor'" in refused.text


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
    assert "You stopped the first pass." in session_menu(bar(client, "PR2", session.id))

    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    assert client.post(f"/session/{session.id}/open", headers=FETCH).status_code == 204
    assert world.handed_over[0][1] == session.id

    assert client.post(f"/session/{session.id}/remove", headers=FETCH).status_code == 204
    assert world.manager.store.all() == []
    assert "claude-start" in client.get("/").text


def test_the_session_menu_says_what_is_known_and_offers_what_can_be_done(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.write(session.id, said(input_tokens=10))
    world.manager.tick()
    running = session_menu(bar(client, "PR2", session.id))
    assert "Claude started a first pass" in running
    # How it was set up, then when it started, on a line of its own.
    assert '<p class="fine">Full review, with claude-opus-5-5 at high effort.</p>\n        <p class="fine">Started 5m ago.</p>' in running
    # While its first pass runs, the bar's own Stop is the only thing to do with it: the rest are hidden, as is the line for a refusal.
    assert running.count(" hidden>") == 3 and "hidden>Move to desktop app<" in running and "hidden>End session<" in running
    assert "data-remove" not in running and "data-post" not in running

    world.finish(session.id)
    html = bar(client, "PR2", session.id)
    finished = session_menu(html)
    assert "Claude finished a first pass" in finished
    assert "Draft is ready." not in finished and "first pass</summary>" not in finished   # nor what it said at the end of it
    assert finished.count(" hidden>") == 1          # only the line that says why an action was refused, until one is
    assert ">Move to desktop app<" in finished and ">End session<" in finished
    assert f'data-remove="{session.id}"' in finished and ">Remove from this PR's list<" in finished
    assert "Cost: For the first pass, as Claude Code reported it." in finished
    # What it has cost is beside the menu, on the bar.
    assert '<span class="term-cost" title="For the first pass, as Claude Code reported it.">$1.50</span>' in html
    assert client.get("/pr/NOPE/claude/picker").status_code == 404


def test_what_claude_wrote_is_escaped(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.finish(session.id, subtype="error_during_execution", is_error=True, result="It broke. <script>alert(1)</script>")
    html = bar(client, "PR2", session.id)
    assert "<script>alert(1)</script>" not in html
    assert "It broke. &lt;script&gt;alert(1)&lt;/script&gt;" in html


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

    failed = next(session for session in world.manager.store.all() if session.state == "failed")
    for path in ("/", "/pr/PR4", "/?session=1", f"/pr/PR4/claude/picker?session={failed.id}",
                 f"/pr/PR4/claude/picker?session={running.id}", f"/session/{running.id}/first-pass"):
        html = client.get(path).text
        assert "ghsa" not in html and "Secret fix" not in html, path
    masked = bar(client, "PR4", failed.id)
    assert "It failed. The reason is hidden while masked." in session_menu(masked) and ">Reviewing</span>" in masked

    client.post("/sensitive", content="show=1", headers=FETCH)
    assert "could not read" in session_menu(bar(client, "PR4", failed.id))
    assert f"/code/{ADVISORY}/parser.py" in client.get(f"/session/{running.id}/first-pass").text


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
    menu = session_menu(bar(client, "PR2", session.id))
    assert '<p class="fine">Posted to GitHub as a pending review, with 1 comment on the lines.</p>' in menu
    # It can be posted again, for when you have discarded that one and had Claude change the draft.
    assert f'data-post="{session.id}"' in menu and "Post again as a pending review" in menu


def test_a_review_that_was_not_posted_says_why_and_offers_to_post_it(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.draft(session.id)
    world.post_outcome = world.post_outcome.__class__(False, "You already have a pending review on this pull request, so the draft was not posted.")
    world.finish(session.id)

    menu = session_menu(bar(client, "PR2", session.id))
    assert '<p class="session-error">You already have a pending review on this pull request, so the draft was not posted.</p>' in menu
    assert ">Post as a pending review</button>" in menu
    # The button says why not in the menu, as any refused action does; once GitHub takes it, the note changes.
    refused = client.post(f"/session/{session.id}/post", headers=FETCH)
    assert refused.status_code == 409 and "already have a pending review" in refused.text
    world.post_outcome = world.post_outcome.__class__(True, "Posted to GitHub as a pending review.")
    assert client.post(f"/session/{session.id}/post", headers=FETCH).status_code == 204
    assert len(world.posted) == 3 and "Post again" in bar(client, "PR2", session.id)
    assert client.post("/session/not-a-session/post", headers=FETCH).status_code == 404
    assert client.post(f"/session/{session.id}/post", headers={"Origin": "https://evil.example"}).status_code == 403


def test_a_stuck_session_has_a_button_in_the_bar_to_set_it_back_to_idle(site):
    client, world = site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.finish(session.id)
    assert "data-clear" not in bar(client, "PR2", session.id)

    world.manager.store.update(session.id, later_state="quiet", later_at="2030-01-01T12:30:00.000Z")
    html = bar(client, "PR2", session.id)
    assert "Stuck?" in html
    assert f'class="not-stuck" data-clear="{session.id}"' in html.split('<details class="session-menu">')[0]
    assert client.post(f"/session/{session.id}/clear", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post(f"/session/{session.id}/clear", headers=FETCH).status_code == 204
    html = bar(client, "PR2", session.id)
    assert "Stuck?" not in html and "data-clear" not in html
    assert "You set it back to idle." in session_menu(html)
    assert client.post("/session/not-a-session/clear", headers=FETCH).status_code == 404
    assert client.post("/session/00000000-0000-0000-0000-000000000000/clear", headers=FETCH).status_code == 409


def test_why_a_sensitive_review_was_not_posted_is_hidden_while_masked(site):
    client, world = site
    client.post("/pr/PR4/session", headers=FETCH)
    session = only_session(world)
    world.draft(session.id)
    world.post_outcome = world.post_outcome.__class__(False, "GitHub did not take the pending review: src/secret_parser.py is not in the diff")
    world.finish(session.id)
    menu = session_menu(bar(client, "PR4", session.id))
    assert "secret_parser" not in menu and "Its review was not posted to GitHub. The reason is hidden while masked." in menu
    client.post("/sensitive", content="show=1", headers=FETCH)
    assert "secret_parser.py is not in the diff" in bar(client, "PR4", session.id)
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


def test_what_the_rows_session_is_doing_is_there_for_the_mark_on_the_claude_tab(site):
    client, world = site
    assert client.get("/pr/PR2/status").json()["claude"] is None             # no session: no mark
    client.post("/pr/PR2/session", data={"profile": "quick"}, headers=FETCH)
    session = only_session(world)
    # As the row says it: its kind, which the mark is drawn from, its label and its sentence, for the tab's tooltip.
    claude = client.get("/pr/PR2/status").json()["claude"]
    assert (claude["kind"], claude["label"]) == ("running", "Reviewing")
    assert claude["sentence"].startswith("Claude started a first pass")
    world.finish(session.id)
    claude = client.get("/pr/PR2/status").json()["claude"]
    assert (claude["kind"], claude["label"]) == ("ready", "Review ready")
    assert claude["sentence"].startswith("Claude finished a first pass") and claude["sentence"].endswith("You have not looked at it yet.")


def test_a_claude_panel_with_no_review_offers_to_start_one_or_a_blank_session_or_connect_one(site, tmp_path):
    from review_docket.config import parse_config

    client, world = site
    page = client.get("/pr/PR2/claude").text
    assert 'id="claude-start" data-id="PR2"' in page and "No Claude session for this pull request yet." in page
    assert '<form method="post" action="/pr/PR2/session" data-start class="start">' in page
    assert '<option value="review" selected>Full review (opus, high)</option>' in page
    # The profiles, each with what it uses, and then Other, for a model and effort of your own: both, and only then.
    review = page.split('action="/pr/PR2/session"')[1].split("</form>")[0]
    about = "The Full review profile&#39;s review, with the model and effort you choose"
    assert f'<option value="" title="{about}">Other model and effort…</option>\n    </select>' in review
    # The model and effort are side by side under the profile, put away until Other is chosen.
    pair = review.split(f'<div class="start-pair" data-other title="{about}" hidden>')[1].split("</div>")[0]
    for name in ("model", "effort"):
        field = pair.split(f'<select name="{name}"')[1].split("</select>")[0]
        assert field.startswith(" required disabled>") and '<option value="" disabled selected>Choose…</option>' in field
    # On the page, the form ends with the button that starts one, and nothing to cancel: there is no dialog to shut.
    assert review.rstrip().endswith('<button type="submit" class="primary">Start review</button>\n</div>')
    assert "data-close-dialog" not in review and "dialog-error" not in review
    assert "As the profile says" not in page
    assert "Or connect a session you already have" in page and 'id="local-sessions"' in page
    # A blank session comes between the two, in the same dialog as the terminal's page opens from its list.
    order = [page.index(mark) for mark in ('id="start-heading"', 'id="blank-heading"', 'id="connect-heading"')]
    assert order == sorted(order)
    blank_section = page.split('id="blank-heading"')[1].split("</section>")[0]
    assert '<button type="button" data-open-dialog="blank-dialog">Blank session…</button>' in blank_section
    dialog = page.split('<dialog id="blank-dialog"')[1].split("</dialog>")[0]
    assert '<form method="post" action="/pr/PR2/blank" data-start class="start">' in dialog
    assert 'placeholder="Work on openedx-core#2"' in dialog
    assert '<option value="opus" selected>opus</option>' in dialog and '<option value="high" selected>high</option>' in dialog
    first, second = two_reviews(client, world)
    terminal = client.get(f"/session/{first.id}/terminal", params={"pr": "PR2"}).text
    assert terminal.split('<dialog id="blank-dialog"')[1].split("</dialog>")[0] == dialog
    # What each section is for is its heading's tooltip, not words on the page.
    headings = dict(re.findall(r'<h2 id="(\w+)-heading" class="has-about" title="([^"]+)">', page))
    assert list(headings) == ["start", "blank", "connect"]
    assert headings["start"].startswith("The first pass runs in the background on this machine")
    assert headings["blank"].startswith("Claude Code starts in a terminal here with nothing asked of it")
    assert headings["connect"].startswith("Your Claude Code sessions on this machine: the 20 most recently worked in")
    main = page.split('<main class="page claude-start"')[1].split("</main>")[0]
    assert '<p class="fine">' not in main.replace('<p id="local-empty" class="fine" hidden>', "")
    for about in headings.values():
        assert main.count(about[:40]) == 1 and '<svg class="icon icon-about"' in main
    # A masked pull request's panel names nothing of it, and its blank session goes by no name until given one.
    masked = client.get("/pr/PR4/claude").text
    assert "Secret fix" not in masked and "ghsa" not in masked.lower() and "openedx-core-" not in masked
    assert 'placeholder="Optional"' in masked.split('<dialog id="blank-dialog"')[1]
    assert client.get("/pr/NOPE/claude").status_code == 404

    # With nowhere for notes, nothing can be started here: it says how to change that, and offers only to connect.
    unset = TestClient(create_app(parse_config({}, base_dir=tmp_path), background_sync=False, watch_sessions=False,
                                  allowed_hosts=("testserver",)))
    page = unset.get("/pr/PR2/claude").text
    assert "set <code>notes_dir</code> under <code>[sessions]</code>" in page and "action=\"/pr/PR2/session\"" not in page
    assert "blank-dialog" not in page and "blank-heading" not in page and 'id="local-sessions"' in page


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


def test_a_rows_cost_is_all_its_sessions_together(site):
    client, world = site
    two_reviews(client, world)                            # each first pass cost $1.50, as Claude Code reported it
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert '<span class="cost" title="In all, across 2 sessions: $3.00, as Claude Code reported it.">$3.00</span>' in row
    # Turns taken since are estimated, and the sum says so, in little room.
    newest = world.manager.store.all()[0]
    world.manager.store.update(newest.id, later_cost_usd=0.25)
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert '<span class="cost" title="In all, across 2 sessions: about $3.25. Some of it is estimated from token counts.">~$3.25</span>' in row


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
    # Each says what it does before anything is chosen, and ends with why it could not, if it could not, and Cancel
    # beside the button that starts one, which comes last, the one Enter in a field sends the form with.
    for dialog, start in ((review, "Start review"), (blank, "Start session")):
        assert dialog.index('<p class="fine dialog-lead">') < dialog.index('<form method="post"')
        form = dialog.split('<form method="post"')[1].split("</form>")[0]
        foot = form.split('<p class="dialog-error" role="alert" hidden></p>')[1]
        assert '<button type="button" class="quiet" data-close-dialog>Cancel</button>' in foot
        assert foot.index("data-close-dialog") < foot.index(f'<button type="submit" class="primary">{start}</button>')
        assert form.count('type="submit"') == 1 and 'method="dialog"' not in dialog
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


def test_a_blank_session_is_given_the_environments_ticked_in_its_dialog(site_with_environments):
    client, world = site_with_environments
    page = client.get("/pr/PR2/claude").text
    dialog = page.split('<dialog id="blank-dialog"')[1].split("</dialog>")[0]
    using = dialog.split('<fieldset class="start-using">')[1].split("</fieldset>")[0]
    assert '<input type="checkbox" name="environment" value="box"> Dev box' in using and "checked" not in using
    assert dialog.index('class="start-using"') < dialog.index("data-close-dialog")     # above what to do
    asked = {**FETCH, "Accept": "application/json"}
    answer = client.post("/pr/PR2/blank", content="name=&environment=box&environment=clones", headers={
        **asked, "Content-Type": "application/x-www-form-urlencoded"})
    session = only_session(world)
    assert answer.json() == {"session": session.id} and session.environments == (("box", "Dev box"), ("clones", "My clones"))
    refused = client.post("/pr/PR2/blank", content="environment=nope", headers={
        **FETCH, "Content-Type": "application/x-www-form-urlencoded"})
    assert refused.status_code == 409 and "no environment called" in refused.text


def test_a_blank_session_is_work_and_leaves_the_pull_request_in_its_lane(site):
    client, world = site
    assert "/pr/PR2" in lane(client.get("/").text, "not_started", "stalled")
    client.post("/pr/PR2/blank", headers=FETCH)
    html = client.get("/").text
    assert "/pr/PR2" in lane(html, "not_started", "stalled")           # no review in hand: Not started, as before
    row = html.split('data-id="PR2"')[1].split("</article>")[0]
    assert ">Idle<" in row and "as work on the pull request, not a review of it" in row
    # A review started beside it is a review in hand, and moves the pull request to Your turn.
    client.post("/pr/PR2/session", headers=FETCH)
    assert "/pr/PR2" in lane(client.get("/").text, "your_turn", "ready")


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
    menu = session_menu(bar(client, "PR2", MINE))
    assert f'data-remove="{MINE}"' in menu and ">Remove from this PR's list<" in menu
    assert client.post(f"/session/{MINE}/remove", data={"pr": "PR2"}, headers=FETCH).status_code == 204
    assert world.manager.store.for_pr("PR2") == [] and [s.id for s in world.manager.store.for_pr("PR4")] == [MINE]
    # PR2 has none left: what its Claude tab shows now, which its page asks for, is the offer to start or connect one.
    assert client.get("/pr/PR2/status").json()["review"] == "" and client.get("/pr/PR4/status").json()["review"] == MINE
    assert "No Claude session for this pull request yet." in client.get("/pr/PR2/claude").text
    assert 'data-session=""' in bar(client, "PR2", MINE) and "data-pick=" not in bar(client, "PR2", MINE)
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

    assert found("") == [MINE, THEIRS, *(session.id for session in old[:18])]     # the latest 20, without a search
    assert found("cache") == [MINE]                              # in any case; the masked one keeps its words to itself
    assert found("CACHE feature-2") == [MINE] and found("cache main") == []     # every word, anywhere in it
    assert found("core") == [MINE]                               # its folder
    assert found("session 39") == [old[39].id]                   # older than the 20 listed without a search
    assert found("old session") == [session.id for session in old[:20]]         # and no more than 20 at once, the latest
    assert found(THEIRS[:8]) == [THEIRS]                         # a masked one is found by its ID alone
    client.cookies.set("show_sensitive", "1")
    assert found("injection") == [THEIRS]
