"""Mentions of you: finding them in what people wrote, syncing them, and the list the @ on the top bar opens."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from review_docket import db
from review_docket.config import ConfigError, parse_config
from review_docket.mentions import excerpt, find_mention, mentions_in, plain_text
from review_docket.state import PrState, StateStore
from review_docket.sync import Syncer, SyncStats
from review_docket.web import SyncManager, create_app

from .fakes import FakeGitHub, comment_node, pr_node, thread_node

CORE = "openedx/openedx-core"
ADVISORY = "openedx/openedx-core-ghsa-1234-abcd"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
FETCH = {"X-Requested-With": "fetch"}


# ----------------------------------------------------------- finding them


def test_plain_text_leaves_out_quoted_replies_code_and_hidden_comments():
    body = (
        "> @me said this before\n"
        "Thanks, [this link](https://example.com) helps.\n"
        "<!-- @me template comment -->\n"
        "```python\n@me in a fence\n```\n"
        "Use `@me` in code, or ![a picture](https://x/y.png).\n"
        "**Bold** <b>tag</b> @me"
    )
    assert plain_text(body) == "Thanks, this link helps. Use @\u2060me in code, or . Bold tag @me"
    assert find_mention(plain_text("Use `@me` in code"), "me") is None
    assert plain_text(None) == ""


def test_a_mention_stands_alone_and_you_come_before_your_teams():
    assert find_mention("cc @Me please", "me") == (3, 6, "you")
    for not_you in ("mail me@me.com", "@meadow", "@me-too", "@me/team", "x@me"):
        assert find_mention(not_you, "me") is None, not_you
    assert find_mention("ask @openedx/core.", "me", ["openedx/core"]) == (4, 17, "openedx/core")
    assert find_mention("@openedx/core and @me", "me", ["openedx/core"])[2] == "you"
    assert find_mention("@openedx/core-team", "me", ["openedx/core"]) is None


def test_an_excerpt_is_cut_at_word_breaks_around_the_mention():
    text = " ".join(f"w{index}" for index in range(200)) + " @me " + " ".join(f"v{index}" for index in range(200))
    start = text.index("@me")
    cut = excerpt(text, start, start + 3)
    assert cut.startswith("…w") and cut.endswith("…") and "@me" in cut
    assert len(cut) < 400 and not cut[1:].startswith(" ")
    assert excerpt("hi @me", 3, 6) == "hi @me"


def test_mentions_in_a_thread_leave_out_your_own_bots_and_the_old():
    thread = thread_node(
        "T1", CORE, 1, body="Opening this for @me", comments=[
            comment_node("C1", "bob", "@me what do you think?", "2026-12-10T10:00:00Z"),
            comment_node("C2", "me", "I think @me is right", "2026-12-10T11:00:00Z"),
            comment_node("C3", "github-actions[bot]", "@me checks failed", "2026-12-10T11:00:00Z"),
            comment_node("C4", "helper", "@me robots", "2026-12-10T11:00:00Z", bot=True),
            comment_node("C5", "webhooks", "@me thanks for the pull request", "2026-12-10T11:00:00Z"),
            comment_node("C6", "carol", "@me long ago", "2026-10-01T11:00:00Z"),
            comment_node("C7", "dave", "> @me quoted\nnothing new", "2026-12-10T11:00:00Z"),
        ],
        reviews=[{
            "id": "R1", "author": {"__typename": "User", "login": "erin"}, "createdAt": "2026-12-10T12:00:00Z",
            "submittedAt": "2026-12-10T12:00:00Z", "url": "https://github.com/openedx/openedx-core/pull/1#pullrequestreview-1",
            "body": "", "comments": {"nodes": [comment_node("L1", "erin", "Is this safe, @me?", "2026-12-10T12:00:00Z", path="src/app.py")]},
        }],
    )
    found = mentions_in(thread, "me", [], ["webhooks"], "2026-11-11T12:00:00Z")
    assert [(mention.id, mention.place, mention.actor) for mention in found] == [
        ("T1:body", "description", "alice"), ("C1", "comment", "bob"), ("L1", "line", "erin"),
    ]
    assert found[2].path == "src/app.py" and found[1].excerpt == "@me what do you think?"


# ------------------------------------------------------------------ the sync


def make_config(tmp_path, **sections):
    return parse_config(sections, base_dir=tmp_path)


@pytest.fixture
def conn():
    connection = db.connect_memory()
    yield connection
    connection.close()


def sync(conn, github, config, store=None):
    return Syncer(config, conn, github, store=store or StateStore(config.state_dir, config.local_state_dir)).run()


def rows(conn, sql, *args):
    return [tuple(row) for row in conn.execute(sql, args)]


def test_a_sync_keeps_what_mentions_you_and_reads_a_thread_again_only_when_it_changes(conn, tmp_path):
    config = make_config(tmp_path)
    github = FakeGitHub()
    thread = github.add_mention_thread(thread_node("T1", CORE, 7, comments=[comment_node("C1", "bob", "@me look?")]))
    github.add_mention_thread(thread_node("I1", CORE, 9, kind="Issue", state="CLOSED", body="cc @me"))

    stats = sync(conn, github, config)

    assert stats.mentions_read == 2 and stats.changed
    assert rows(conn, "SELECT id, kind, state, can_request FROM mention_threads ORDER BY id") == [
        ("I1", "issue", "CLOSED", 0), ("T1", "pr", "OPEN", 1),
    ]
    first_found = dict(rows(conn, "SELECT id, found_at FROM mentions"))
    assert set(first_found) == {"C1", "I1:body"}

    stats = sync(conn, github, config)
    assert github.count("MentionThreads") == 1 and stats.mentions_read == 0 and not stats.changed

    thread["updatedAt"] = "2026-12-11T09:00:00Z"
    thread["comments"]["nodes"].append(comment_node("C2", "carol", "and @me again", "2026-12-11T09:00:00Z"))
    stats = sync(conn, github, config)
    assert github.count("MentionThreads") == 2 and stats.mentions_read == 1
    found = dict(rows(conn, "SELECT id, found_at FROM mentions"))
    assert found["C1"] == first_found["C1"]          # first found then: what makes it new stays as it was
    assert "C2" in found


def test_one_search_covers_you_and_your_teams(conn, tmp_path):
    config = make_config(tmp_path)
    github = FakeGitHub()
    github.teams = [f"openedx/team-{index}" for index in range(12)]
    github.add_mention_thread(thread_node("T1", CORE, 1, comments=[comment_node("C1", "bob", "@openedx/team-3 thoughts?")]))

    sync(conn, github, config)

    assert len(github.searched) == 2                  # ten teams to a search
    assert github.searched[0].startswith("(mentions:@me OR team:openedx/team-0 OR ")
    assert github.searched[1].startswith("(team:openedx/team-8 OR team:openedx/team-9) updated:>=")
    assert rows(conn, "SELECT whom FROM mentions") == [("openedx/team-3",)]

    github.searched.clear()
    sync(conn, github, make_config(tmp_path, mentions={"teams": False}))
    assert github.count("ViewerTeams") == 1 and github.searched[0].startswith("mentions:@me updated:>=")


def test_sensitive_and_excluded_repositories_follow_the_same_rules_as_pull_requests(conn, tmp_path):
    github = FakeGitHub()
    github.add_mention_thread(thread_node("T1", ADVISORY, 1, private=True, body="@me the fix"))
    github.add_mention_thread(thread_node("T2", "openedx/skipped", 2, body="@me hi"))

    sync(conn, github, make_config(tmp_path, track={"exclude_repos": ["openedx/skipped"]}))
    assert rows(conn, "SELECT id, is_sensitive FROM mention_threads") == [("T1", 1)]

    sync(conn, github, make_config(tmp_path, sensitive={"track": False}))
    assert rows(conn, "SELECT id FROM mention_threads") == [("T2",)]


def test_what_falls_out_of_the_window_is_forgotten_and_turning_it_off_forgets_everything(conn, tmp_path):
    config = make_config(tmp_path)
    github = FakeGitHub()
    github.add_mention_thread(thread_node("T1", CORE, 1, body="@me", updated="2026-12-10T09:00:00Z"))
    github.add_mention_thread(thread_node("T2", CORE, 2, comments=[comment_node("C2", "bob", "@me")]))
    sync(conn, github, config)
    assert len(rows(conn, "SELECT id FROM mention_threads")) == 2

    del github.mention_threads["T1"]                  # nothing happened on it in the window: the search drops it
    stats = sync(conn, github, config)
    assert rows(conn, "SELECT id FROM mention_threads") == [("T2",)] and stats.mentions_dropped == 1

    stats = sync(conn, github, make_config(tmp_path, mentions={"enabled": False}))
    assert rows(conn, "SELECT id FROM mention_threads") == [] and stats.mentions_dropped == 1


def test_a_failed_search_for_mentions_is_a_warning_and_the_pull_requests_still_sync(conn, tmp_path):
    from review_docket.github import GitHubError

    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1), "author:@me")

    def broken(document, variables):
        raise GitHubError("search is down")

    github._SearchMentions = broken
    stats = sync(conn, github, make_config(tmp_path))
    assert stats.tracked == 1 and any("mentions of you" in warning for warning in stats.warnings)


def test_a_pull_request_tracked_by_hand_is_tracked_while_it_is_open(conn, tmp_path):
    config = make_config(tmp_path)
    store = StateStore(config.state_dir, config.local_state_dir)
    github = FakeGitHub()
    pull = github.add_pr(pr_node("PR4", CORE, 4, title="Someone else's"))
    store.set_followed(CORE, 4, sensitive=False, followed=True)

    sync(conn, github, config, store)
    row = conn.execute("SELECT tracked, tracked_because FROM pull_requests WHERE id = 'PR4'").fetchone()
    assert row["tracked"] == 1 and json.loads(row["tracked_because"]) == ["followed"]

    pull["prState"] = "MERGED"
    pull["updatedAt"] = "2026-12-03T00:00:00Z"
    sync(conn, github, config, store)
    assert conn.execute("SELECT tracked FROM pull_requests WHERE id = 'PR4'").fetchone()[0] == 0

    files = [path.name for path in config.state_dir.rglob("*.json")]
    assert files == ["4.json"] and json.loads(next(config.state_dir.rglob("4.json")).read_text())["followed"] is True


def test_the_days_the_list_covers_are_checked():
    with pytest.raises(ConfigError):
        parse_config({"mentions": {"days": 0}}, base_dir=Path("/unused"))
    assert parse_config({"mentions": {"days": 14}}, base_dir=Path("/unused")).mentions.days == 14


# ------------------------------------------------------------------- the list


def an_app(tmp_path, github=None, followed=(), **settings):
    """The app over a cache holding one tracked pull request and mentions of you in it and three other places.

    `followed` holds pull requests you track by hand, each (number, the searches that find it as well).
    """
    config = parse_config({"sensitive": {"repos": ["*-ghsa-*"]}, **settings}, base_dir=tmp_path)
    github = github or FakeGitHub()
    store = StateStore(config.state_dir, config.local_state_dir)
    for number, found_by in followed:
        github.add_pr(pr_node(f"PR{number}", CORE, number, title=f"Followed {number}"), *found_by)
        store.set_followed(CORE, number, sensitive=False, followed=True)
    github.add_pr(pr_node("PR1", CORE, 1, title="Tracked one"), "review-requested:@me")
    github.add_mention_thread(thread_node("PR1", CORE, 1, comments=[comment_node("C1", "bob", "@me in the tracked one", "2026-12-10T08:00:00Z")]))
    github.add_mention_thread(thread_node(
        "PR2", CORE, 2, updated="2026-12-10T10:00:00Z",
        comments=[comment_node("C2", "carol", "Could @me check if a < b & <script>alert(1)</script> holds?", "2026-12-10T10:00:00Z")],
    ))
    github.add_mention_thread(thread_node("PR3", CORE, 3, state="MERGED", updated="2026-12-10T09:00:00Z",
                                          comments=[comment_node("C3", "dave", "thanks @me", "2026-12-10T09:00:00Z")]))
    github.add_mention_thread(thread_node("PR4", CORE, 4, permission="READ", updated="2026-12-10T07:00:00Z",
                                          comments=[comment_node("C4", "erin", "fyi @me", "2026-12-10T07:00:00Z")]))
    github.add_mention_thread(thread_node("PR5", ADVISORY, 5, updated="2026-12-10T06:00:00Z",
                                          comments=[comment_node("C5", "fay", "the flaw @me", "2026-12-10T06:00:00Z")]))
    conn = db.connect(config.cache_db_path)
    syncer = Syncer(config, conn, github)
    syncer.now = "2026-12-11T11:00:00Z"             # an hour before the app's clock: what it found is not from the future
    syncer.run()
    conn.close()
    started = []
    manager = SyncManager(config, run=lambda full: SyncStats(), read=lambda only, force, progress: None)
    manager.start = lambda full=False, again=False: started.append(again) or True
    app = create_app(config, sync_manager=manager, background_sync=False, watch_sessions=False,
                     allowed_hosts=("testserver",), clock=lambda: NOW, github=lambda: github)
    return TestClient(app), config, github, started


def mention_rows(html):
    return [part.split('"', 1)[0] for part in html.split('<li class="mention')[1:]]


def row_of(html, thread_id):
    return html.split(f'data-id="{thread_id}"', 1)[1].split("</li>", 1)[0]


def test_the_bar_counts_what_is_new_until_you_open_the_list(tmp_path):
    client, *_ = an_app(tmp_path)
    page = client.get("/").text
    assert 'class="mentions-open" href="/mentions"' in page and 'aria-label="Mentions, 5 new"' in page
    assert '<dialog id="mentions"' in page and "<kbd>@</kbd>" in page

    listed = client.get("/mentions?partial=1").text
    latest = listed.split('data-latest="', 1)[1].split('"', 1)[0]
    assert latest and listed.count("is-new") == 5
    assert client.post("/mentions/seen", data={"at": latest}, headers=FETCH).status_code == 204
    assert 'aria-label="Mentions"' in client.get("/").text
    assert "is-new" not in client.get("/mentions?partial=1").text
    # Nothing from the future, and nothing that is not a time.
    assert client.post("/mentions/seen", data={"at": "9999-01-01T00:00:00Z"}, headers=FETCH).status_code == 204
    assert client.post("/mentions/seen", data={"at": "<nonsense>"}, headers=FETCH).status_code == 204


def test_a_mention_found_after_you_looked_is_new(tmp_path):
    client, config, github, _ = an_app(tmp_path)
    StateStore(config.state_dir, config.local_state_dir).set_mentions_seen("2030-01-01T00:00:00Z")
    assert 'aria-label="Mentions"' in client.get("/").text
    conn = db.connect(config.cache_db_path)
    conn.execute("UPDATE mentions SET found_at = '2030-01-02T00:00:00Z' WHERE id = 'C3'")
    conn.commit()
    conn.close()
    assert 'aria-label="Mentions, 1 new"' in client.get("/").text
    assert 'title="Mentions of you: 1 new since you last looked (@)"' in client.get("/?partial=1").text


def test_the_list_says_what_each_one_is_and_offers_what_fits(tmp_path):
    client, *_ = an_app(tmp_path)
    html = client.get("/mentions?partial=1").text
    assert mention_rows(html) == [" is-new", " is-new", " is-new is-listed", " is-new", " is-new"]
    order = [html.index(f'data-id="{thread}"') for thread in ("PR2", "PR3", "PR1", "PR4", "PR5")]
    assert order == sorted(order)                      # the newest mention first

    tracked = row_of(html, "PR1")
    assert 'href="/pr/PR1" data-show-in-list' in tracked and "data-comment" in tracked and ">Watch</button>" not in tracked
    assert "icon-in-list" in tracked

    open_one = row_of(html, "PR2")
    assert 'data-out title="Open it on GitHub">Pull request 2</a>' in open_one
    assert "/mentions/PR2/track" in open_one and "/mentions/PR2/request-review" in open_one
    assert ">Watch</button>" in open_one and ">I'll review</button>" in open_one
    # Each button leads with its picture. The one for GitHub stands for the arrow that followed the word.
    assert "icon-external" in open_one and "icon-binoculars" in open_one and "icon-hand" in open_one and "↗" not in open_one
    assert "if a &lt; b &amp; alert(1) holds?" in open_one and "<script>" not in open_one
    assert "<strong>@me</strong>" in open_one and "@carol in a comment" in open_one

    merged = row_of(html, "PR3")
    assert "state-pr-merged" in merged and "/track" not in merged and "request-review" not in merged

    may_not_request = row_of(html, "PR4")
    assert "/mentions/PR4/track" in may_not_request and "request-review" not in may_not_request


def test_a_sensitive_one_is_masked_and_its_link_goes_by_way_of_the_app(tmp_path):
    client, *_ = an_app(tmp_path)
    masked = row_of(client.get("/mentions?partial=1").text, "PR5")
    assert "Sensitive pull request, masked" in masked and "ghsa" not in masked and "the flaw" not in masked
    assert 'href="/mentions/PR5/github"' in masked
    response = client.get("/mentions/PR5/github", follow_redirects=False)
    assert response.status_code == 302 and response.headers["location"].endswith("-ghsa-1234-abcd/pull/5")
    assert client.get("/mentions/nothing/github").status_code == 404

    client.cookies.set("show_sensitive", "1")
    shown = row_of(client.get("/mentions?partial=1").text, "PR5")
    assert "the flaw" in shown and ADVISORY in shown


def test_tracking_one_by_hand_starts_a_sync_and_can_be_taken_back(tmp_path):
    client, config, _, started = an_app(tmp_path)
    assert client.post("/mentions/PR2/track", data={"followed": "1"}, headers=FETCH).status_code == 204
    store = StateStore(config.state_dir, config.local_state_dir)
    assert store.followed() == [(CORE, 2)] and started == [True]      # behind any sync under way
    row = row_of(client.get("/mentions?partial=1").text, "PR2")
    assert "Watching it. It joins your list" in row and ">Stop watching</button>" in row and "request-review" not in row

    client.post("/mentions/PR2/track", data={"followed": "0"}, headers=FETCH)
    assert store.followed() == [] and len(started) == 2
    # Only an open pull request.
    assert client.post("/mentions/PR3/track", data={"followed": "1"}, headers=FETCH).status_code == 404


def test_asking_for_your_review_tells_github_and_can_be_taken_back(tmp_path):
    client, _, github, started = an_app(tmp_path)
    assert client.post("/mentions/PR2/request-review", headers=FETCH).status_code == 204
    assert github.review_requests == [("PR2", "U_me")] and started == [True]
    row = row_of(client.get("/mentions?partial=1").text, "PR2")
    assert "GitHub has you as a reviewer now" in row and "/mentions/PR2/withdraw" in row and ">Won't review</button>" in row
    assert 'id="struck-hand-off-PR2"' in row and 'mask="url(#struck-hand-off-PR2)"' in row

    assert client.post("/mentions/PR2/withdraw", headers=FETCH).status_code == 204
    assert github.rest_calls == [("DELETE", "/repos/openedx/openedx-core/pulls/2/requested_reviewers", {"reviewers": ["me"]})]
    assert "withdraw" not in row_of(client.get("/mentions?partial=1").text, "PR2")
    assert client.post("/mentions/PR2/withdraw", headers=FETCH).status_code == 404


def test_each_struck_picture_has_a_mask_of_its_own(tmp_path):
    client, *_ = an_app(tmp_path)
    for thread in ("PR2", "PR4"):
        client.post(f"/mentions/{thread}/track", data={"followed": "1"}, headers=FETCH)
    html = client.get("/mentions?partial=1").text
    masks = re.findall(r'<mask id="([^"]+)"', html)
    assert sorted(masks) == ["struck-binoculars-off-PR2", "struck-binoculars-off-PR4"]
    assert 'mask="url(#struck-binoculars-off-PR4)"' in row_of(html, "PR4")


def test_a_refused_review_request_says_why(tmp_path):
    github = FakeGitHub()
    github.refuse = "You do not have permission"
    client, *_ = an_app(tmp_path, github=github)
    response = client.post("/mentions/PR2/request-review", headers=FETCH)
    assert response.status_code == 409 and "You do not have permission" in response.text
    assert client.post("/mentions/PR3/request-review", headers=FETCH).status_code == 404


def test_without_the_script_the_list_is_a_page_of_its_own(tmp_path):
    client, *_ = an_app(tmp_path)
    page = client.get("/mentions").text
    assert "<title>Review Docket: mentions</title>" in page and 'href="/">Back to the list' in page
    assert "Mentions of you and your teams in the last 30 days" in page


def test_turned_off_there_is_no_button_and_the_page_says_so(tmp_path):
    client, *_ = an_app(tmp_path, mentions={"enabled": False})
    page = client.get("/").text
    assert "mentions-open" not in page and '<dialog id="mentions"' not in page
    assert "Looking for mentions is turned off" in client.get("/mentions").text


def test_a_sync_can_be_queued_behind_one_that_is_running_but_only_once(tmp_path):
    import threading
    import time

    config = parse_config({}, base_dir=tmp_path)
    release = threading.Event()
    ran = []

    def run(full):
        ran.append(full)
        release.wait(5)
        return SyncStats()

    manager = SyncManager(config, run=run, read=lambda only, force, progress: None)
    assert manager.start()
    while not ran:
        time.sleep(0.01)
    assert not manager.start()                    # one under way is enough for the timer or Sync now
    assert manager.start(again=True)              # but what it began with is out of date
    assert not manager.start(again=True)          # and one waiting behind it is enough
    release.set()
    deadline = time.monotonic() + 5
    while (len(ran) < 2 or manager.snapshot(None)["running"]) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(ran) == 2 and not manager.snapshot(None)["running"]


# ------------------------------------------------- tracking by hand, from the list


def board_row(html, pr_id):
    return html.split(f'data-id="{pr_id}"', 1)[1].split("</article>", 1)[0]


def test_a_row_tracked_by_hand_says_so_and_its_lane_marker_can_take_it_off_at_once(tmp_path):
    client, config, _, started = an_app(tmp_path, followed=[(6, ())])
    page = client.get("/").text
    row = board_row(page, "PR6")
    assert '<p class="reason"><span class="watching" role="img" aria-label="Watching" title="Watching. You chose to watch it' in row
    assert 'action="/pr/PR6/track" data-async data-syncs data-undo="Stopped watching openedx/openedx-core#6."' in row
    assert ">Stop watching</button>" in row and "It stays on your list" not in row
    assert 'class="watching"' not in board_row(page, "PR1") and "/pr/PR1/track" not in board_row(page, "PR1")
    assert "watched by hand" in client.get("/pr/PR6?partial=1").text      # in the details' "Tracked because"

    assert client.post("/pr/PR6/track", data={"followed": "0"}, headers=FETCH).status_code == 204
    assert StateStore(config.state_dir, config.local_state_dir).followed() == [] and started == [True]
    assert 'data-id="PR6"' not in client.get("/").text            # gone now, not at the next sync

    # Undo: the same form, the other way round.
    assert client.post("/pr/PR6/track", data={"followed": "1"}, headers=FETCH).status_code == 204
    assert 'data-id="PR6"' in client.get("/").text and len(started) == 2
    assert client.post("/pr/nothing/track", data={"followed": "1"}, headers=FETCH).status_code == 404


def test_a_row_something_else_keeps_says_so_and_stays(tmp_path):
    client, *_ = an_app(tmp_path, followed=[(7, ("commenter:@me",))])
    row = board_row(client.get("/").text, "PR7")
    assert ">Stop watching</button>" in row and "data-undo" not in row
    assert "It stays on your list: you have reviewed or commented on it." in row
    # It leads with the struck binoculars, as in the list of mentions, whose rows on the same page are named for the
    # same ids: the lane marker's list names its own apart.
    assert 'id="struck-binoculars-off-lane-PR7"' in row and 'mask="url(#struck-binoculars-off-lane-PR7)"' in row

    client.post("/pr/PR7/track", data={"followed": "0"}, headers=FETCH)
    row = board_row(client.get("/").text, "PR7")
    assert 'class="watching"' not in row and "/pr/PR7/track" not in row


def test_the_list_of_mentions_agrees_that_a_row_you_stopped_tracking_has_gone(tmp_path):
    client, *_ = an_app(tmp_path, followed=[(2, ())])
    assert "data-show-in-list" in row_of(client.get("/mentions?partial=1").text, "PR2")
    client.post("/pr/PR2/track", data={"followed": "0"}, headers=FETCH)
    row = row_of(client.get("/mentions?partial=1").text, "PR2")
    assert "data-show-in-list" not in row and "/mentions/PR2/track" in row


def test_a_row_you_only_watch_has_binoculars_before_its_sentence_and_says_why(tmp_path):
    client, *_ = an_app(tmp_path, followed=[(6, ())], track={"watch_repos": ["openedx/watched"]})
    page = client.get("/").text
    assert 'title="Watching. You chose to watch it, from the list of mentions."' in board_row(page, "PR6")
    assert "icon-binoculars" in board_row(page, "PR6") and "icon-binoculars" not in board_row(page, "PR1")
    # The binoculars say you only watch it, so its sentence does not say so again.
    assert "</span>Open, but no reviewer has been asked.</p>" in board_row(page, "PR6") and "follow" not in board_row(page, "PR6").split('class="reason"')[1].split("</p>")[0].split("</span>")[-1]
    # The details say so too, and so does the status the desktop window's strip shows.
    assert 'class="standing-reason"><span class="watching"' in client.get("/pr/PR6?partial=1").text
    assert client.get("/pr/PR6/status").json()["watching"] == "You chose to watch it, from the list of mentions."
    assert client.get("/pr/PR1/status").json()["watching"] == ""


def test_a_row_from_a_watched_repository_says_that_is_why(tmp_path):
    github = FakeGitHub()
    github.add_pr(pr_node("PR8", "openedx/watched", 8, title="In a watched repository"), "repo:openedx/watched")
    client, *_ = an_app(tmp_path, github=github, track={"watch_repos": ["openedx/watched"]})
    row = board_row(client.get("/").text, "PR8")
    assert 'title="Watching. You watch its repository."' in row and "/pr/PR8/track" not in row


# ------------------------------------------------- watching instead of reviewing


def asked_by_name(github=None):
    """A stand-in for GitHub with PR9, whose author asked for your review by name. PR1's came through a team."""
    github = github or FakeGitHub()
    github.add_pr(
        pr_node("PR9", CORE, 9, title="Asked of me by name",
                reviewRequests={"nodes": [{"requestedReviewer": {"__typename": "User", "login": "me"}}]}),
        "review-requested:@me",
    )
    return github


def test_a_review_asked_of_you_by_name_can_be_watched_instead_and_taken_back(tmp_path):
    client, config, github, started = an_app(tmp_path, github=asked_by_name())
    page = client.get("/").text
    row = board_row(page, "PR9")
    assert (
        'action="/pr/PR9/watch-instead" data-async data-syncs '
        'data-undo="Took you off the reviewers of openedx/openedx-core#9. You watch it now."'
    ) in row
    assert '<input type="hidden" name="followed" value="1">' in row and "Watch instead of reviewing</button>" in row
    assert "Takes you off its reviewers on GitHub" not in row        # its title says so; no note under it
    # A review asked of a team you are in has none: GitHub cannot take one person off a team's request.
    assert "watch-instead" not in board_row(page, "PR1")

    assert client.post("/pr/PR9/watch-instead", data={"watching": "1", "followed": "1"}, headers=FETCH).status_code == 204
    assert github.rest_calls == [("DELETE", "/repos/openedx/openedx-core/pulls/9/requested_reviewers", {"reviewers": ["me"]})]
    store = StateStore(config.state_dir, config.local_state_dir)
    assert store.get(CORE, 9, sensitive=False) == PrState(followed=True, stepped_back_at="2026-12-11T12:00:00Z")
    assert started == [True]
    # One you watch at once, before the sync brings word from GitHub, and nothing else keeps it on your list.
    row = board_row(client.get("/").text, "PR9")
    assert 'title="Watching. You stepped back from reviewing it."' in row and "Open, but no reviewer has been asked." in row
    assert "watch-instead" not in row and ">Stop watching</button>" in row
    assert client.get("/pr/PR9/status").json()["watching"] == "You stepped back from reviewing it."

    # Undo: the same form, the other way round. GitHub asks for your review again, and tracking by hand stops.
    assert client.post("/pr/PR9/watch-instead", data={"watching": "0", "followed": "0"}, headers=FETCH).status_code == 204
    assert github.review_requests == [("PR9", "U_me")] and len(started) == 2
    assert store.get(CORE, 9, sensitive=False) == PrState()
    row = board_row(client.get("/").text, "PR9")
    assert "watch-instead" in row and 'class="watching"' not in row
    assert client.post("/pr/PR9/watch-instead", data={"watching": "0"}, headers=FETCH).status_code == 404


def test_one_you_tracked_by_hand_already_stays_tracked_after_the_undo(tmp_path):
    client, config, *_ = an_app(tmp_path, github=asked_by_name())
    store = StateStore(config.state_dir, config.local_state_dir)
    store.set_followed(CORE, 9, sensitive=False, followed=True)
    row = board_row(client.get("/").text, "PR9")
    assert 'name="followed" value="1"' not in row.split("/watch-instead")[1].split("</form>")[0]

    client.post("/pr/PR9/watch-instead", data={"watching": "1"}, headers=FETCH)
    client.post("/pr/PR9/watch-instead", data={"watching": "0"}, headers=FETCH)
    assert store.get(CORE, 9, sensitive=False) == PrState(followed=True)


def test_a_refused_step_back_says_why_and_changes_nothing(tmp_path):
    github = asked_by_name()
    github.refuse = "Must have push access to remove reviewers"
    client, config, *_ = an_app(tmp_path, github=github)
    response = client.post("/pr/PR9/watch-instead", data={"watching": "1", "followed": "1"}, headers=FETCH)
    assert response.status_code == 409
    assert response.text == "GitHub would not take you off its reviewers: Must have push access to remove reviewers"
    assert StateStore(config.state_dir, config.local_state_dir).get(CORE, 9, sensitive=False) == PrState()
    # Asked of a team you are in, there is no request of yours to take back; and only a tracked pull request.
    assert client.post("/pr/PR1/watch-instead", data={"watching": "1"}, headers=FETCH).status_code == 409
    assert client.post("/pr/nothing/watch-instead", data={"watching": "1"}, headers=FETCH).status_code == 404


# ------------------------------------------------- reviewing instead of watching


def test_a_pull_request_you_only_watch_can_be_reviewed_instead_and_taken_back(tmp_path):
    client, config, github, started = an_app(tmp_path, followed=[(6, ())])
    page = client.get("/").text
    row = board_row(page, "PR6")
    assert (
        'action="/pr/PR6/review-instead" data-async data-syncs '
        'data-undo="Added you to the reviewers of openedx/openedx-core#6."'
    ) in row
    assert '<input type="hidden" name="reviewing" value="1">' in row and "Review instead of watching</button>" in row
    assert 'name="was"' not in row
    # A review asked of you, by name or through a team, has none.
    assert "review-instead" not in board_row(page, "PR1")

    assert client.post("/pr/PR6/review-instead", data={"reviewing": "1"}, headers=FETCH).status_code == 204
    assert github.review_requests == [("PR6", "U_me")] and started == [True]
    # You still watch it by hand, until you choose Stop watching.
    store = StateStore(config.state_dir, config.local_state_dir)
    assert store.get(CORE, 6, sensitive=False) == PrState(followed=True)

    # Undo: the same form, the other way round. GitHub takes you off its reviewers again.
    assert client.post("/pr/PR6/review-instead", data={"reviewing": "0"}, headers=FETCH).status_code == 204
    assert github.rest_calls == [("DELETE", "/repos/openedx/openedx-core/pulls/6/requested_reviewers", {"reviewers": ["me"]})]
    assert store.get(CORE, 6, sensitive=False) == PrState(followed=True) and len(started) == 2


def test_one_you_stepped_back_from_can_be_reviewed_again_and_its_undo_steps_back_again(tmp_path):
    client, config, github, _ = an_app(tmp_path, github=asked_by_name())
    store = StateStore(config.state_dir, config.local_state_dir)
    client.post("/pr/PR9/watch-instead", data={"watching": "1", "followed": "1"}, headers=FETCH)
    row = board_row(client.get("/").text, "PR9")
    assert "/pr/PR9/review-instead" in row and '<input type="hidden" name="was" value="stepped-back">' in row

    data = {"reviewing": "1", "was": "stepped-back"}
    assert client.post("/pr/PR9/review-instead", data=data, headers=FETCH).status_code == 204
    assert github.review_requests == [("PR9", "U_me")]
    assert store.get(CORE, 9, sensitive=False) == PrState(followed=True)
    row = board_row(client.get("/").text, "PR9")
    assert 'class="watching"' not in row and "/pr/PR9/watch-instead" in row and "review-instead" not in row

    # Undo: off its reviewers again, and one you stepped back from at once, before the sync brings word from GitHub.
    assert client.post("/pr/PR9/review-instead", data={**data, "reviewing": "0"}, headers=FETCH).status_code == 204
    assert github.rest_calls[-1] == ("DELETE", "/repos/openedx/openedx-core/pulls/9/requested_reviewers", {"reviewers": ["me"]})
    assert store.get(CORE, 9, sensitive=False) == PrState(followed=True, stepped_back_at="2026-12-11T12:00:00Z")
    assert 'title="Watching. You stepped back from reviewing it."' in board_row(client.get("/").text, "PR9")


def test_a_refused_review_instead_says_why_and_changes_nothing(tmp_path):
    github = asked_by_name()
    github.add_pr(pr_node("PR10", CORE, 10, viewerDidAuthor=True, author={"login": "me"}), "author:@me")
    client, config, *_ = an_app(tmp_path, github=github, followed=[(6, ())])
    github.refuse = "Must have triage access to request reviewers"
    response = client.post("/pr/PR6/review-instead", data={"reviewing": "1"}, headers=FETCH)
    assert response.status_code == 409
    assert response.text == "GitHub would not add you as a reviewer: Must have triage access to request reviewers"
    assert StateStore(config.state_dir, config.local_state_dir).get(CORE, 6, sensitive=False) == PrState(followed=True)
    # Not one asked of you by name already, nor your own, nor one that is not on your list.
    github.refuse = None
    assert client.post("/pr/PR9/review-instead", data={"reviewing": "1"}, headers=FETCH).status_code == 409
    assert client.post("/pr/PR10/review-instead", data={"reviewing": "1"}, headers=FETCH).status_code == 409
    assert "review-instead" not in board_row(client.get("/").text, "PR10")
    assert client.post("/pr/nothing/review-instead", data={"reviewing": "1"}, headers=FETCH).status_code == 404
    assert github.review_requests == []
