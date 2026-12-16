import json
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from review_docket import db, web
from review_docket.ai import PassStats
from review_docket.config import parse_config
from review_docket.github import GitHubError
from review_docket.sync import Syncer, SyncStats
from review_docket.web import SyncManager, create_app

from .fakes import FakeGitHub, issue_node, pr_node

CORE = "openedx/openedx-core"
ADVISORY = "openedx/openedx-core-ghsa-1234-abcd"
TITLE = "Fix <script>alert(1)</script> in the parser"


def comment(event_id, actor, at, body):
    return {"__typename": "IssueComment", "id": event_id, "author": {"__typename": "User", "login": actor},
            "createdAt": at, "url": f"https://github.com/{CORE}/pull/1#c-{event_id}", "body": body}


def review(event_id, actor, at, state):
    return {"__typename": "PullRequestReview", "id": event_id, "author": {"__typename": "User", "login": actor},
            "reviewState": state, "submittedAt": at, "createdAt": at, "url": f"https://github.com/{CORE}/pull/1#r-{event_id}",
            "body": "Please look at these", "reviewCommit": {"oid": "old"}, "comments": {"totalCount": 1}}


@pytest.fixture
def site(tmp_path):
    """A web app over a cache holding four pull requests in different states."""
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}}, base_dir=tmp_path)
    github = FakeGitHub()
    github.add_issue(issue_node("EPIC", CORE, 100, title="Faster imports", total=3, completed=1))
    story = issue_node("STORY", CORE, 101, parent="EPIC")
    # 1: I requested changes, and the author replied without re-requesting. My turn.
    github.add_pr(
        pr_node(
            "PR1", CORE, 1, title=TITLE, updatedAt="2030-01-03T00:00:00Z",
            closingIssuesReferences={"nodes": [story]},
            labels={"nodes": [{"name": "bug", "color": "ff0000"}]},
            viewerLatestReview={"reviewState": "CHANGES_REQUESTED", "submittedAt": "2030-01-01T00:00:00Z", "reviewCommit": {"oid": "sha-1"}},
            latestOpinionatedReviews={"nodes": [{"author": {"__typename": "User", "login": "me"}, "reviewState": "CHANGES_REQUESTED", "submittedAt": "2030-01-01T00:00:00Z"}]},
            timelineItems={"totalCount": 2, "nodes": [
                review("E1", "me", "2030-01-01T00:00:00Z", "CHANGES_REQUESTED"),
                comment("E2", "alice", "2030-01-02T00:00:00Z", "Addressed <b>everything</b>, PTAL"),
            ]},
        ),
        "reviewed-by:@me",
    )
    # 2: review requested, not started.
    github.add_pr(
        pr_node("PR2", CORE, 2, title="feat(cache): Add a cache", author={"__typename": "User", "login": "bob"},
                reviewRequests={"nodes": [{"requestedReviewer": {"__typename": "User", "login": "me"}}]}),
        "review-requested:@me",
    )
    # 3: my own draft.
    github.add_pr(pr_node("PR3", CORE, 3, title="Feat!: My draft", isDraft=True, viewerDidAuthor=True, author={"__typename": "User", "login": "me"}), "author:@me")
    # 4: a security fix in a private fork.
    github.add_pr(
        pr_node("PR4", ADVISORY, 1, title="fix: Secret fix for the parser", private=True,
                reviewRequests={"nodes": [{"requestedReviewer": {"__typename": "User", "login": "me"}}]}),
        "review-requested:@me",
    )
    conn = db.connect(config.cache_db_path)
    Syncer(config, conn, github).run()
    conn.close()

    manager = SyncManager(config, run=lambda full: SyncStats(tracked=4))
    app = create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",))
    return TestClient(app), config, manager


def test_board_sorts_pull_requests_into_lanes(site):
    client, _, _ = site
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    your_turn = html.split('id="lane-your_turn"')[1].split('id="lane-ready"')[0]
    not_started = html.split('id="lane-not_started"')[1]
    assert "/pr/PR1" in your_turn and "without re-requesting" not in your_turn  # replied, did not push
    assert "@alice replied once since you requested changes" in your_turn
    assert "/pr/PR2" in not_started and "/pr/PR3" in not_started
    assert "4 pull requests" in html


def test_titles_from_github_are_escaped(site):
    client, _, _ = site
    for path in ("/", "/pr/PR1"):
        html = client.get(path).text
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<b>everything</b>" not in client.get("/pr/PR1").text


def test_sensitive_pull_requests_are_masked_until_asked_for(site):
    client, _, _ = site
    for path in ("/", "/pr/PR4", "/?group=repo", "/?group=stack", "/?group=advisory"):
        html = client.get(path).text
        assert "ghsa" not in html and "Secret fix" not in html, path
    assert 'title="Show names: 1 sensitive pull request is masked"' in client.get("/").text    # said by the switch on the bar

    client.post("/sensitive", content="show=1", headers={"X-Requested-With": "fetch"})
    assert "Secret fix for the parser" in client.get("/").text
    assert ADVISORY in client.get("/pr/PR4").text

    client.post("/sensitive", content="show=0", headers={"X-Requested-With": "fetch"})
    assert "Secret fix" not in client.get("/").text


def test_filters_and_grouping(site):
    client, _, _ = site
    assert "1 of 4 pull requests" in client.get("/?author=bob").text
    assert "1 of 4 pull requests" in client.get("/?label=bug").text
    assert "1 of 4 pull requests" in client.get("/?q=cache").text
    assert "1 of 4 pull requests" in client.get("/?role=author").text
    assert "No pull requests match" in client.get("/?q=nothing-like-this").text

    by_epic = client.get("/?group=epic").text
    assert "Faster imports" in by_epic and "No epic" in by_epic
    assert client.get("/?group=bogus&role=bogus").status_code == 200  # unknown values fall back to defaults

    partial = client.get("/?partial=1").text
    assert "<html" not in partial and 'class="shell"' in partial


def test_the_type_of_change_a_title_starts_with_is_a_filter(site):
    client, _, _ = site
    rail = client.get("/").text.split("<h2>Types</h2>")[1].split("</ul>")[0]
    # Two say they are features, one of them a breaking change. The fix is a sensitive pull request's, and says
    # nothing of it while it is masked. The first pull request's "Fix <script>…" has no colon: it is no type.
    assert '<a href="/?type=feat" title="Titles that start with feat">' in rail
    assert '<span class="facet-name">feat</span> <span class="count">2</span>' in rail
    assert "type=fix" not in rail
    page = client.get("/?type=feat").text
    assert "2 of 4 pull requests" in page and "/pr/PR2" in page and "/pr/PR3" in page and "/pr/PR1" not in page
    # Chosen, it is marked, and is the way to clear it.
    assert '<a href="/" aria-current="true" title="Titles that start with feat">' in page
    assert '<a href="/">Clear filters</a>' in page
    assert "2 of 4 pull requests" in client.get("/?type=FEAT").text
    assert "4 pull requests" in client.get("/?type=wip").text and "of 4" not in client.get("/?type=wip").text

    client.post("/sensitive", content="show=1", headers={"X-Requested-With": "fetch"})
    assert "type=fix" in client.get("/").text.split("<h2>Types</h2>")[1].split("</ul>")[0]
    assert "1 of 4 pull requests" in client.get("/?type=fix").text


def test_detail_shows_standing_evidence_and_activity(site):
    client, _, _ = site
    html = client.get("/pr/PR1").text
    assert "Your turn" in html
    assert "@alice: Addressed" in html
    assert f"https://github.com/{CORE}/pull/1#c-E2" in html
    assert "requested changes, with 1 inline comment" in html
    assert "Faster imports" in html
    assert client.get("/pr/NOPE").status_code == 404


def test_pinning_writes_to_the_right_store(site):
    client, config, _ = site
    assert client.post("/pr/PR2/pin", content="pinned=1", headers={"X-Requested-With": "fetch"}).status_code == 204
    assert client.post("/pr/PR4/pin", content="pinned=1", headers={"X-Requested-With": "fetch"}).status_code == 204

    shared = sorted(str(p.relative_to(config.state_dir)) for p in config.state_dir.rglob("*.json"))
    local = sorted(str(p.relative_to(config.local_state_dir)) for p in config.local_state_dir.rglob("*.json"))
    assert shared == ["prs/openedx/openedx-core/2.json"]
    assert local == ["prs/openedx/openedx-core-ghsa-1234-abcd/1.json"]
    assert json.loads((config.state_dir / shared[0]).read_text()) == {"lane": None, "lane_set_at": None, "pinned": True}

    assert 'aria-pressed="true"' in client.get("/?author=bob").text
    assert "2 of 4 pull requests" in client.get("/?pinned=1").text  # the masked one is pinned as well
    client.post("/pr/PR2/pin", content="pinned=0", headers={"X-Requested-With": "fetch"})
    assert not list(config.state_dir.rglob("*.json"))


def test_moving_a_pull_request_to_another_lane_and_back(site):
    client, _, _ = site
    assert client.post("/pr/PR2/lane", content="lane=blocked", headers={"X-Requested-With": "fetch"}).status_code == 204
    html = client.get("/").text
    blocked = html.split('id="lane-blocked"')[1].split('id="lane-stalled"')[0]
    assert "/pr/PR2" in blocked and "You moved this here" in blocked
    assert '<span class="tag">moved by you</span>' in client.get("/pr/PR2").text

    client.post("/pr/PR2/lane", content="lane=", headers={"X-Requested-With": "fetch"})
    assert "/pr/PR2" in client.get("/").text.split('id="lane-not_started"')[1]

    assert client.post("/pr/PR2/lane", content="lane=nonsense").status_code == 400
    assert client.post("/pr/NOPE/lane", content="lane=blocked").status_code == 404


def test_plain_form_post_redirects_back(site):
    client, _, _ = site
    response = client.post("/pr/PR2/pin", content="pinned=1", headers={"Referer": "http://testserver/?group=epic"}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/?group=epic")
    elsewhere = client.post("/pr/PR2/pin", content="pinned=1", headers={"Referer": "http://evil.example//evil.example/x"}, follow_redirects=False)
    assert elsewhere.headers["location"] == "/"


def test_requests_from_other_sites_and_other_host_names_are_refused(site):
    client, config, _ = site
    crossed = client.post("/pr/PR2/pin", content="pinned=1", headers={"Origin": "https://evil.example"})
    assert crossed.status_code == 403
    assert client.post("/sync", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert not list(config.state_dir.rglob("*.json"))
    assert client.post("/pr/PR2/pin", content="pinned=1", headers={"Origin": "http://testserver", "X-Requested-With": "fetch"}).status_code == 204
    # A page on another site that resolves its own name to this machine still gets nothing.
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


def test_security_headers_are_set(site):
    client, _, _ = site
    headers = client.get("/").headers
    assert "script-src 'self'" in headers["content-security-policy"]
    assert headers["referrer-policy"] == "same-origin"
    assert headers["cache-control"] == "no-store"


def test_sync_runs_once_at_a_time_and_reports(site):
    client, _, manager = site
    started = client.post("/sync", headers={"X-Requested-With": "fetch"})
    assert started.status_code == 200
    for _ in range(200):
        state = client.get("/sync/status").json()
        if not state["running"]:
            break
    assert state["running"] is False and state["error"] is None
    assert state["summary"] == "4 tracked, 0 refetched."
    assert state["last_sync"]


def test_a_failed_sync_is_reported_not_raised(tmp_path):
    config = parse_config({}, base_dir=tmp_path)

    def fail(full):
        raise RuntimeError("GitHub rejected the token")

    manager = SyncManager(config, run=fail)
    client = TestClient(create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",)))
    client.post("/sync")
    for _ in range(200):
        state = client.get("/sync/status").json()
        if not state["running"]:
            break
    assert state["error"] == "GitHub rejected the token"
    assert "Nothing has been fetched yet" in client.get("/").text


def test_the_app_makes_the_cache_before_anything_can_open_it(tmp_path):
    """Making a new cache fails if another connection has it open. A request and a sync's History look can come
    at once, so the app makes the cache as it is created, even when it does not sync in the background."""
    import sqlite3

    config = parse_config({}, base_dir=tmp_path)
    create_app(config, sync_manager=SyncManager(config), background_sync=False, allowed_hosts=("testserver",))
    conn = sqlite3.connect(config.cache_db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    finally:
        conn.close()


def settle_jobs(manager):
    """The manager's state once its jobs are done."""
    import threading

    for _ in range(500):
        state = manager.snapshot(None)
        if not state["running"]:
            return state
        threading.Event().wait(0.01)
    raise AssertionError("the jobs never finished")


def test_only_a_job_that_changed_something_has_the_pages_redraw(tmp_path):
    """Every job that ends moves one count, for the status line. Only one that changed what the pages show, or failed
    and may have, moves the count that has them redraw: a sync every minute mostly finds nothing new."""
    from review_docket.ai import PassStats

    syncs = iter([SyncStats(tracked=4), SyncStats(tracked=4, fetched=1), SyncStats(tracked=3, no_longer_tracked=1)])
    readings = iter([PassStats(), PassStats(read=1), PassStats(failed=1)])

    def run(full):
        stats = next(syncs, None)
        if stats is None:
            raise RuntimeError("GitHub is down")
        return stats

    def read(only, force, progress):
        stats = next(readings, None)
        if stats is None:
            raise RuntimeError("Claude is not logged in")
        return stats

    config = parse_config({"ai": {"enabled": True, "after_sync": False}}, base_dir=tmp_path)
    manager = SyncManager(config, run=run, read=read)

    def counts_after(start):
        start()
        state = settle_jobs(manager)
        return state["generation"], state["changes"]

    assert counts_after(manager.start) == (1, 0)                # nothing new
    assert counts_after(manager.start) == (2, 1)                # a pull request fetched again
    assert counts_after(manager.start) == (3, 2)                # one no longer tracked
    assert counts_after(manager.start) == (4, 3)                # it may have written some before it failed
    assert manager.error == "GitHub is down"
    assert counts_after(manager.start_read) == (5, 3)           # nothing read
    assert counts_after(manager.start_read) == (6, 4)           # a reading
    assert counts_after(manager.start_read) == (7, 5)           # a failed reading, noted
    assert counts_after(manager.start_read) == (8, 6)           # a pass that went wrong
    assert manager.read_error == "Claude is not logged in"


def test_the_list_carries_both_counts_for_its_script(site):
    client, _, _ = site
    bar = client.get("/").text.split('<div class="sync" id="sync"')[1].split(">")[0]
    assert 'data-generation="0" data-changes="0"' in bar
    assert client.get("/sync/status").json()["changes"] == 0


def test_stopping_with_the_app_ends_a_reading_pass_and_starts_nothing_more(tmp_path, monkeypatch):
    import threading

    from review_docket import web
    from review_docket.ai import PassStats

    began, stopped = threading.Event(), threading.Event()

    class Reading:
        def __init__(self, config, conn, **_):
            pass

        def stop(self):
            stopped.set()

        def run(self, **_):
            began.set()
            stopped.wait(5)
            return PassStats()

    monkeypatch.setattr(web, "ReadingPass", Reading)
    manager = SyncManager(parse_config({"ai": {"enabled": True}}, base_dir=tmp_path), run=lambda full: SyncStats())
    assert manager.start_read() and began.wait(5)
    manager.start()                                   # queued behind the reading
    manager.stop()
    assert stopped.is_set()
    for _ in range(200):
        if not manager.snapshot(None)["running"]:
            break
        threading.Event().wait(0.01)
    assert not manager.snapshot(None)["running"]      # the queued sync never ran
    assert manager.start() is False and manager.start_read() is False


def test_only_a_server_started_on_its_own_can_be_asked_to_stop(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    windows = TestClient(create_app(config, background_sync=False, allowed_hosts=("testserver",)))
    refused = windows.post("/quit")
    assert refused.status_code == 409 and "Close the window" in refused.text

    asked = []
    served = TestClient(create_app(config, background_sync=False, allowed_hosts=("testserver",), on_quit=lambda: asked.append(1)))
    # Not from a page on another site, which a browser would let it try.
    assert served.post("/quit", headers={"Origin": "https://example.com"}).status_code == 403 and asked == []
    assert served.post("/quit").status_code == 202 and asked == [1]


def test_the_top_bar_has_search_at_the_left_and_sync_at_the_right_and_no_name(site):
    client, _, _ = site
    html = client.get("/").text
    bar = html.split('<header class="bar">')[1].split("</header>")[0]
    assert bar.index('class="search"') < bar.index('class="sync"')
    # The app's name is the window's title, and the browser tab's. The page does not say it again.
    assert "Review Docket" not in bar and 'class="brand"' not in html
    assert "<title>Review Docket: " in html
    # The magnifying glass is drawn in the page itself: nothing is fetched for it, and it takes the text's colour.
    search = bar.split('class="search"')[1].split("</form>")[0]
    assert '<svg class="search-icon"' in search and 'aria-hidden="true"' in search and 'stroke="currentColor"' in search
    assert search.index("<svg") < search.index('<input id="q"')


def test_pin_and_snooze_are_pictures_with_their_names_kept_for_those_who_cannot_see_them(site):
    client, _, _ = site
    html = client.get("/").text
    row = html.split('data-id="PR2"')[1].split("</article>")[0]
    pin = row.split('class="pin"')[1].split("</button>")[0]
    # No word on the button: a pushpin, drawn in the page and in the button's own colour.
    assert '<svg class="icon icon-pin"' in pin and 'stroke="currentColor"' in pin and 'aria-hidden="true"' in pin
    assert ">Pin<" not in row and ">Pinned<" not in row
    # What it is and whether it is on are still said, to a screen reader and on hover.
    assert 'aria-label="Pin" aria-pressed="false" title="Pin to the top of its lane"' in pin

    client.post("/pr/PR2/pin", content="pinned=1", headers={"X-Requested-With": "fetch"})
    pinned = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert 'aria-label="Pin" aria-pressed="true" title="Unpin"' in pinned and '<svg class="icon icon-pin"' in pinned


def test_a_pull_requests_details_leave_pinning_snoozing_and_moving_to_its_row(site):
    client, _, _ = site
    detail = client.get("/pr/PR2").text
    for gone in ('action="/pr/PR2/pin"', 'action="/pr/PR2/lane"', 'class="pin"', 'class="snooze"', 'id="move-lane"',
                 "Move to", "Let the rules decide", "standing-acts", "holds until someone next acts"):
        assert gone not in detail, gone
    # The row has all three: its pin, its snooze, and its lane marker's list of lanes.
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert 'action="/pr/PR2/pin"' in row and 'class="snooze"' in row and '<details class="move-menu">' in row
    # A lane you chose is still said beside the lane in the details.
    client.post("/pr/PR2/lane", content="lane=blocked", headers={"X-Requested-With": "fetch"})
    assert '<span class="tag">moved by you</span>' in client.get("/pr/PR2").text
    client.post("/pr/PR2/lane", content="lane=snoozed", headers={"X-Requested-With": "fetch"})
    assert '<span class="tag">snoozed by you</span>' in client.get("/pr/PR2").text


def test_a_pull_requests_details_are_a_page_that_can_stand_as_a_tab(site):
    """The desktop window shows this page as a row's Details tab, so it has to keep itself current."""
    client, _, _ = site
    html = client.get("/pr/PR1").text
    assert '<body class="solo">' in html
    assert '<main class="page" id="detail" data-id="PR1">' in html
    assert '<p id="notice" class="notice" role="alert" hidden></p>' in html       # somewhere to say a button failed
    # The counters the list carries, so that this page notices by itself when a review or a sync moves on.
    article = html.split('<article class="detail"')[1].split(">")[0]
    assert 'data-id="PR1"' in article and 'data-sessions="' in article and 'data-generation="0"' in article
    assert 'data-changes="0"' in article
    assert 'data-sessions="' in client.get("/pr/PR1?partial=1").text            # and each redraw brings them up to date
    # In a browser it is an ordinary page, with a way back to the list. The window puts that bar away.
    bar = html.split('<header class="bar">')[1].split("</header>")[0]
    assert "Back to all pull requests" in bar and "Review Docket" not in bar


def test_the_filters_on_the_left_come_in_their_order(site):
    client, _, _ = site
    rail = client.get("/").text.split('id="filters"')[1].split("</nav>")[0]
    assert re.findall(r"<h2>([^<]+)</h2>", rail) == ["Your part", "Epics", "Repositories", "People", "Labels", "Types"]


def test_the_page_carries_the_list_of_keyboard_shortcuts(site, monkeypatch):
    monkeypatch.setattr(web, "ON_A_MAC", False)          # the desktop window's keys as they are on Linux, wherever this runs
    client, _, _ = site
    html = client.get("/").text
    keys = html.split('<dialog id="keys"')[1].split("</dialog>")[0]
    for key in ("j", "k", "Enter", "o", "g", "c", "d", "p", "s", "/", "Esc", "?"):
        assert f"<kbd>{key}</kbd>" in keys, key
    assert "Keyboard shortcuts" in keys and 'method="dialog"' in keys          # it closes without any script
    assert "<dialog id=\"keys\" class=\"keys\" aria-labelledby=\"keys-title\">" in html
    assert " open" not in html.split('<dialog id="keys"')[1].split(">")[0]      # shut until asked for
    # The desktop window's own keys are listed, but hidden unless the page is in that window.
    assert "<div data-desktop hidden>" in keys and "<kbd>Ctrl</kbd> <kbd>W</kbd>" in keys
    # And there is a way to it for someone who does not know the key.
    assert 'data-keys title="Or press ?">Keyboard shortcuts</button>' in html
    assert '<dialog id="keys"' not in client.get("/?partial=1").text           # once per page, not per redraw


def test_on_a_mac_the_list_of_keys_names_a_macs_keys_for_the_desktop_window(site, monkeypatch):
    """The window runs this server itself, so the computer this runs on is the window's."""
    monkeypatch.setattr(web, "ON_A_MAC", True)
    client, _, _ = site
    keys = client.get("/").text.split('<dialog id="keys"')[1].split("</dialog>")[0]
    desktop = keys.split("<div data-desktop hidden>")[1]
    for key in ("<kbd>⌘</kbd> <kbd>[</kbd>", "<kbd>⌘</kbd> <kbd>R</kbd>", "<kbd>⌘</kbd> <kbd>W</kbd>",
                "<kbd>⇧</kbd> <kbd>⌘</kbd> <kbd>H</kbd>", "<kbd>⌘</kbd> <kbd>C</kbd>", "<kbd>⌘</kbd> <kbd>V</kbd>"):
        assert key in desktop, key
    # None of Linux's: a Mac's Option arrows move by a word, F5 needs fn, and Ctrl+Shift+V does not paste.
    assert "<kbd>Ctrl</kbd>" not in desktop and "<kbd>Alt</kbd>" not in desktop and "<kbd>F5</kbd>" not in desktop
    assert "<kbd>j</kbd>" in keys                                               # the list's own keys are the same


def test_the_app_has_an_icon(site):
    client, _, _ = site
    # A browser shows it at the size of a tab, so the page names the drawing made for small sizes.
    assert '<link rel="icon" type="image/svg+xml" href="/static/icons/review-docket-bold.svg">' in client.get("/").text
    icon = client.get("/static/icons/review-docket-bold.svg")
    assert icon.status_code == 200 and icon.headers["content-type"].startswith("image/svg+xml")
    assert "<script" not in icon.text


# ----------------------------------------------- one pull request fetched again

def refreshing(config, refresh, **options):
    """The web app over `config`'s cache, with `refresh` standing in for fetching one pull request from GitHub."""
    manager = SyncManager(config, run=lambda full: SyncStats(), read=lambda only, force, progress: PassStats(), refresh=refresh,
                          **options)
    app = create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",))
    return TestClient(app), manager


def test_the_window_has_one_pull_request_fetched_again_by_its_repository_and_number(site):
    _, config, _ = site
    asked = []
    client, manager = refreshing(config, lambda pr_id: asked.append(pr_id) or pr_id == "PR2")

    # Named as its page on GitHub names it, in whatever case.
    answer = client.post("/refresh", data={"repo": "OpenEdX/openedx-core", "number": "2"})
    assert answer.status_code == 200 and answer.json() == {"tracked": True, "id": "PR2", "changed": True}
    assert asked == ["PR2"]
    status = client.get("/sync/status").json()
    assert (status["generation"], status["changes"], status["last_job"], status["running"]) == (1, 1, "refresh", False)

    # It ended, but changed nothing the pages show: they need not redraw.
    answer = client.post("/refresh", data={"repo": CORE, "number": "1"})
    assert answer.json() == {"tracked": True, "id": "PR1", "changed": False}
    status = client.get("/sync/status").json()
    assert (status["generation"], status["changes"]) == (2, 1)


def test_only_a_pull_request_on_your_list_named_plainly_is_fetched_again(site):
    _, config, _ = site
    asked = []
    client, _ = refreshing(config, lambda pr_id: asked.append(pr_id) or True)

    answer = client.post("/refresh", data={"repo": CORE, "number": "77"})
    assert answer.status_code == 404 and answer.json() == {"tracked": False}
    for form in ({"repo": CORE}, {"repo": CORE, "number": "two"}, {"repo": CORE, "number": "²"},
                 {"repo": CORE, "number": "1234567890"}, {"repo": "openedx-core", "number": "1"}, {}):
        assert client.post("/refresh", data=form).status_code == 400, form
    # Another site cannot have GitHub asked on your behalf.
    assert client.post("/refresh", data={"repo": CORE, "number": "1"}, headers={"Origin": "https://github.com"}).status_code == 403
    assert asked == []


def test_a_pull_request_that_could_not_be_fetched_again_says_why(site):
    _, config, _ = site

    def refuse(pr_id):
        raise GitHubError("Bad credentials")

    client, manager = refreshing(config, refuse)
    answer = client.post("/refresh", data={"repo": CORE, "number": "1"})
    assert answer.status_code == 502 and "Bad credentials" in answer.text
    assert manager.generation == 0 and manager.error is None            # the sync's own line says nothing of it


def test_fetching_one_pull_request_again_waits_for_a_sync_but_not_for_claude_reading(tmp_path):
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, "ai": {"enabled": True}}, base_dir=tmp_path)
    reading, syncing = threading.Event(), threading.Event()
    read_on, sync_on = threading.Event(), threading.Event()
    read = []

    def read_some(only, force, progress):
        read.append(only)
        reading.set()
        read_on.wait(5)
        return PassStats()

    def sync(full):
        syncing.set()
        sync_on.wait(5)
        return SyncStats()

    manager = SyncManager(config, run=sync, read=read_some, refresh=lambda pr_id: True)
    try:
        manager.start_read()
        assert reading.wait(5)
        assert manager.refresh("PR1") is True              # at once, though Claude has not finished reading
        assert manager.snapshot(None)["phase"] == "read"
        read_on.set()
        assert wait_until(lambda: "PR1" in read)            # and then what it changed is read, as after a sync

        manager.start()
        assert syncing.wait(5)
        done = []
        behind = threading.Thread(target=lambda: done.append(manager.refresh("PR1")))
        behind.start()
        behind.join(0.3)
        assert not done                                     # the sync writes the same rows: it waits for that
        sync_on.set()
        behind.join(5)
        assert done == [True]
    finally:
        read_on.set()
        sync_on.set()
        manager.stop()


def wait_until(condition, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


# ------------------------------------------------------ a pull request's notes

FETCH = {"X-Requested-With": "fetch", "Accept": "application/json"}


def test_a_pull_requests_notes_page_saves_what_you_type_to_a_file(site):
    client, config, _ = site
    page = client.get("/pr/PR1/notes")
    assert page.status_code == 200
    assert "Notes on openedx/openedx-core#1" in page.text and 'id="notes-text"' in page.text
    assert 'data-version=""' in page.text

    saved = client.post("/pr/PR1/notes", data={"text": "Ask about <the parser>\r\nand tests", "base": ""}, headers=FETCH)
    assert saved.status_code == 200
    version = saved.json()["version"]
    path = config.data_dir / "notes" / "openedx-core" / "pr-1-my-notes.md"       # no notes_dir: kept on this machine
    assert path.read_text() == "Ask about <the parser>\nand tests"

    assert client.get("/pr/PR1/notes", headers=FETCH).json() == {"text": "Ask about <the parser>\nand tests", "version": version}
    html = client.get("/pr/PR1/notes").text
    assert "Ask about &lt;the parser&gt;\nand tests</textarea>" in html and f'data-version="{version}"' in html
    assert "<the parser>" not in html


def test_notes_changed_somewhere_else_are_not_written_over(site):
    client, config, _ = site
    first = client.post("/pr/PR2/notes", data={"text": "Mine", "base": ""}, headers=FETCH).json()["version"]
    path = config.data_dir / "notes" / "openedx-core" / "pr-2-my-notes.md"
    path.write_text("Changed in my editor")
    refused = client.post("/pr/PR2/notes", data={"text": "Mine, more", "base": first}, headers=FETCH)
    assert refused.status_code == 409 and refused.json()["changed"] is True
    assert path.read_text() == "Changed in my editor"
    over = client.post("/pr/PR2/notes", data={"text": "Mine, more", "base": refused.json()["version"]}, headers=FETCH)
    assert over.status_code == 200 and path.read_text() == "Mine, more"


def test_long_notes_are_saved_whole(site):
    """Forms are read only so far; notes are not cut short."""
    client, config, _ = site
    text = "A line of notes on the parser.\n" * 2000
    assert client.post("/pr/PR1/notes", data={"text": text, "base": ""}, headers=FETCH).status_code == 200
    assert (config.data_dir / "notes" / "openedx-core" / "pr-1-my-notes.md").read_text() == text


def test_a_sensitive_pull_requests_notes_are_hidden_while_masked(site):
    client, config, _ = site
    client.post("/sensitive", content="show=1", headers={"X-Requested-With": "fetch"})
    assert client.post("/pr/PR4/notes", data={"text": "The flaw is in the tokenizer", "base": ""}, headers=FETCH).status_code == 200
    assert "The flaw is in the tokenizer" in client.get("/pr/PR4/notes").text

    client.post("/sensitive", content="show=0", headers={"X-Requested-With": "fetch"})
    html = client.get("/pr/PR4/notes").text
    assert "tokenizer" not in html and "ghsa" not in html and 'id="notes-text"' not in html
    assert "hidden while sensitive pull requests are masked" in html
    assert client.get("/pr/PR4/notes", headers=FETCH).json() == {"hidden": True}


def test_notes_are_only_for_pull_requests_on_your_list_and_only_from_this_app(site):
    client, _, _ = site
    assert client.get("/pr/NOPE/notes").status_code == 404
    assert client.post("/pr/NOPE/notes", data={"text": "x", "base": ""}, headers=FETCH).status_code == 404
    other = client.post("/pr/PR1/notes", data={"text": "x", "base": ""}, headers={"Origin": "https://example.com"})
    assert other.status_code == 403
