"""History: what it writes down as pull requests move, and how the dialog shows it."""

import threading
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from review_docket import db, history
from review_docket.config import parse_config
from review_docket.history import Recorder, build_history, listed_ids
from review_docket.state import StateStore
from review_docket.status import compute_all
from review_docket.sync import Syncer, SyncStats
from review_docket.web import SyncManager, create_app

from .fakes import FakeGitHub, pr_node

CORE = "openedx/openedx-core"
ADVISORY = "openedx/openedx-core-ghsa-1234-abcd"
UTC = timezone.utc


def at(when: str) -> datetime:
    """A time in January 2030, written "01-04 09:00"."""
    return datetime.fromisoformat(f"2030-{when[:5]}T{when[6:]}:00+00:00")


def stamp(when: str) -> str:
    return at(when).strftime(db.TIME_FORMAT)


def user(login: str) -> dict:
    return {"__typename": "User", "login": login}


def requested(event_id, actor, when, reviewer="me"):
    return {"__typename": "ReviewRequestedEvent", "id": event_id, "actor": user(actor), "createdAt": stamp(when),
            "requestedReviewer": user(reviewer)}


def comment(event_id, actor, when, body="Done, please take another look"):
    return {"__typename": "IssueComment", "id": event_id, "author": user(actor), "createdAt": stamp(when),
            "url": f"https://github.com/{CORE}/pull/1#c-{event_id}", "body": body}


def review(event_id, actor, when, state):
    return {"__typename": "PullRequestReview", "id": event_id, "author": user(actor), "reviewState": state,
            "submittedAt": stamp(when), "createdAt": stamp(when), "url": f"https://github.com/{CORE}/pull/1#r-{event_id}",
            "body": "Some things to change", "reviewCommit": {"oid": "sha-1"}, "comments": {"totalCount": 0}}


def labeled(event_id, actor, when, label):
    return {"__typename": "LabeledEvent", "id": event_id, "actor": user(actor), "createdAt": stamp(when), "label": {"name": label}}


def merged(event_id, actor, when):
    return {"__typename": "MergedEvent", "id": event_id, "actor": user(actor), "createdAt": stamp(when)}


class World:
    """A cache synced from a stand-in for GitHub, at times the test chooses, and History over it."""

    def __init__(self, tmp_path, **settings):
        self.config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, **settings}, base_dir=tmp_path)
        self.github = FakeGitHub()
        self.store = StateStore(self.config.state_dir, self.config.local_state_dir)
        self.now = at("01-01 10:00")
        self.recorder = Recorder(self.config, self.store, clock=lambda: self.now)

    def add(self, pr: dict, *found_by: str) -> dict:
        return self.github.add_pr(pr, *found_by)

    def change(self, pr_id: str, when: str, *events: dict, **fields) -> None:
        """Something happens on GitHub: events added to a pull request's timeline, and fields changed."""
        pr = self.github.prs[pr_id]
        nodes = [*pr["timelineItems"]["nodes"], *events]
        pr["timelineItems"] = {"totalCount": len(nodes), "nodes": nodes}
        pr.update(fields, updatedAt=stamp(when))

    def sync(self, when: str) -> int:
        """Sync at `when`, then have History look, as the app does after every sync."""
        self.now = at(when)
        conn = db.connect(self.config.cache_db_path)
        try:
            syncer = Syncer(self.config, conn, self.github, store=self.store)
            syncer.now = stamp(when)
            syncer.run()
        finally:
            conn.close()
        return self.recorder.record()

    def look(self, when: str) -> int:
        self.now = at(when)
        return self.recorder.record()

    def moves(self) -> list[dict]:
        conn = history.connect(self.config.history_db_path)
        try:
            return [dict(row) for row in conn.execute("SELECT * FROM moves ORDER BY at, id")]
        finally:
            conn.close()

    def page(self, *, show_sensitive=False, days=30):
        conn = db.connect(self.config.cache_db_path)
        try:
            listed = listed_ids(conn)
        finally:
            conn.close()
        return build_history(self.config, listed, show_sensitive=show_sensitive, now=self.now, days=days, zone=UTC)


def asked_of_me(pr_id: str, number: int, *, author: str, asker: str, when: str, repo: str = CORE, **fields) -> dict:
    """A pull request whose author, or someone, asked for my review at `when`."""
    return pr_node(
        pr_id, repo, number, author=user(author), createdAt=stamp(when), updatedAt=stamp(when),
        reviewRequests={"nodes": [{"requestedReviewer": user("me")}]},
        timelineItems={"totalCount": 1, "nodes": [requested(f"{pr_id}-asked", asker, when)]},
        **fields,
    )


def i_reviewed(world: World, pr_id: str, when: str, state: str = "CHANGES_REQUESTED") -> None:
    world.change(
        pr_id, when, review(f"{pr_id}-mine", "me", when, state),
        viewerLatestReview={"reviewState": state, "submittedAt": stamp(when), "reviewCommit": {"oid": "sha-1"}},
        latestOpinionatedReviews={"nodes": [{"author": user("me"), "reviewState": state, "submittedAt": stamp(when)}]},
        reviewRequests={"nodes": []},
    )
    world.github.searches.setdefault("reviewed-by:@me", []).append(pr_id)


def test_the_first_look_writes_nothing_down(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    # Before any sync there is nothing to look at, and nothing is begun.
    assert world.recorder.record() == 0
    assert not world.config.history_db_path.exists()
    # The first look only notes where everything stands: otherwise it all joins your list the day History begins.
    assert world.sync("01-01 10:00") == 0
    assert world.moves() == []
    page = world.page()
    assert page.days == () and page.began == "Tuesday, January 1"


def test_moves_are_written_down_with_who_did_what_and_when(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    world.sync("01-01 10:00")

    # A new request for my review: it joins my list, at the time it was asked for.
    world.add(asked_of_me("PR2", 2, author="dave", asker="carol", when="01-02 08:00"), "review-requested:@me")
    assert world.sync("01-02 09:00") == 1
    # I review the first: it is their turn, from when I did.
    i_reviewed(world, "PR1", "01-03 10:00")
    assert world.sync("01-03 11:00") == 1
    # The author answers: my turn again.
    world.change("PR1", "01-04 09:00", comment("C1", "alice", "01-04 09:00"))
    assert world.sync("01-04 10:00") == 1
    # The second is merged by someone else, and leaves my list.
    world.change("PR2", "01-05 12:00", merged("M2", "bob", "01-05 12:00"), prState="MERGED",
                 mergedAt=stamp("01-05 12:00"), closedAt=stamp("01-05 12:00"))
    assert world.sync("01-05 13:00") == 1
    # Nothing new: nothing written.
    assert world.sync("01-05 14:00") == 0

    moves = [(m["pr_id"], m["kind"], m["from_lane"], m["to_lane"], m["by"], m["words"], m["at"]) for m in world.moves()]
    assert moves == [
        ("PR2", "joined", None, "not_started", "github", "@carol asked for your review", stamp("01-02 08:00")),
        ("PR1", "moved", "not_started", "their_turn", "github", "you requested changes", stamp("01-03 10:00")),
        ("PR1", "moved", "their_turn", "your_turn", "github", "@alice commented", stamp("01-04 09:00")),
        ("PR2", "merged", "not_started", None, "github", "by @bob", stamp("01-05 12:00")),
    ]

    page = world.page()
    assert [day.title for day in page.days] == [
        "Today, Saturday, January 5", "Yesterday, Friday, January 4", "Thursday, January 3", "Wednesday, January 2",
    ]
    gone = page.days[0].prs[0]
    assert (gone.ref, gone.marker, gone.in_list, gone.href) == (f"{CORE}#2", "merged", False, f"https://github.com/{CORE}/pull/2")
    assert gone.moves[0].what == (("Merged", True), (" by @bob", False)) and gone.moves[0].then == "left your list"
    back = page.days[1].prs[0]
    assert (back.ref, back.marker, back.in_list, back.href) == (f"{CORE}#1", "your_turn", True, "/pr/PR1")
    assert back.moves[0].what == (("Their turn → ", False), ("Your turn", True))
    assert (back.moves[0].time, back.moves[0].then) == ("9:00 AM", "@alice commented")
    joined = page.days[3].prs[0].moves[0]
    assert joined.what == (("Joined your list in ", False), ("Not started", True)) and joined.time == "8:00 AM"


def test_snoozing_is_left_out_and_a_lane_you_choose_is_yours(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    i_reviewed(world, "PR1", "01-01 10:00")
    world.sync("01-01 11:00")

    world.store.set_lane(CORE, 1, sensitive=False, lane="snoozed", at=stamp("01-02 09:00"))
    assert world.look("01-02 09:00") == 0
    # Waking it is nothing either.
    world.store.set_lane(CORE, 1, sensitive=False, lane=None, at=stamp("01-02 09:30"))
    assert world.look("01-02 09:30") == 0

    world.store.set_lane(CORE, 1, sensitive=False, lane="blocked", at=stamp("01-02 10:00"))
    assert world.look("01-02 10:05") == 1
    world.store.set_lane(CORE, 1, sensitive=False, lane=None, at=stamp("01-02 11:00"))
    assert world.look("01-02 11:05") == 1
    moves = [(m["from_lane"], m["to_lane"], m["by"], m["words"], m["at"]) for m in world.moves()]
    assert moves == [
        ("their_turn", "blocked", "you", "you moved it", stamp("01-02 10:00")),
        # Nobody else did anything, so it was you who let it go back.
        ("blocked", "their_turn", "you", "you put it back where the rules put it", stamp("01-02 11:05")),
    ]


def test_going_quiet_is_left_out(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    i_reviewed(world, "PR1", "01-01 10:00")
    world.sync("01-01 11:00")
    # Weeks on, with nobody acting, the list shows it stalled. Time passing is nobody's act.
    later = at("03-01 09:00")
    conn = db.connect(world.config.cache_db_path)
    try:
        assert compute_all(conn, "me", world.config.status, later)["PR1"].lane == "stalled"
    finally:
        conn.close()
    assert world.look("03-01 09:00") == 0


def test_a_move_claude_made_keeps_its_reading_and_a_masked_row_shows_neither_names_nor_reading(tmp_path):
    world = World(tmp_path, ai={"enabled": True})
    world.add(asked_of_me("PR4", 1, author="alice", asker="alice", when="01-01 09:00", repo=ADVISORY, private=True),
              "review-requested:@me")
    i_reviewed(world, "PR4", "01-01 10:00")
    world.sync("01-01 11:00")
    world.change("PR4", "01-02 09:00", comment("C4", "alice", "01-02 09:00"), labeled("L4", "alice", "01-02 09:01", "embargo"))
    world.sync("01-02 09:30")
    assert [m["to_lane"] for m in world.moves()] == ["your_turn"]
    # Claude reads the conversation: it waits on the release, not on me.
    conn = db.connect(world.config.cache_db_path)
    try:
        updated = conn.execute("SELECT updated_at FROM pull_requests WHERE id = 'PR4'").fetchone()[0]
        db.upsert(conn, "pr_verdicts", "pr_id", {
            "pr_id": "PR4", "case_key": "k", "pr_updated_at": updated, "read_at": stamp("01-02 10:00"),
            "next_move": "outside", "waiting_on": "the 4.2 release", "confidence": "high",
            "reason": "Alice is waiting for the 4.2 release before going on.",
        })
        conn.commit()
    finally:
        conn.close()
    assert world.look("01-02 10:00") == 1
    move = world.moves()[-1]
    # Her comment moved it to my turn already. What Claude read since is her label, and the move goes by that.
    assert (move["from_lane"], move["to_lane"], move["by"], move["at"]) == ("your_turn", "blocked", "claude", stamp("01-02 09:01"))
    assert move["reading"] == "Alice is waiting for the 4.2 release before going on."

    shown = world.page(show_sensitive=True).days[0].prs[0]
    assert shown.ref == f"{ADVISORY}#1"
    assert [m.then for m in shown.moves] == [
        "@alice commented and added the label “embargo”", "@alice added the label “embargo”",
    ]
    assert shown.moves[-1].reading == "Alice is waiting for the 4.2 release before going on."

    masked = world.page().days[0].prs[0]
    assert (masked.ref, masked.title, masked.hidden) == ("(sensitive)", "Sensitive pull request, masked", True)
    assert masked.moves[-1].then == "@alice added a label"
    assert masked.moves[-1].reading is None and masked.moves[-1].reading_masked


def test_each_day_lists_the_latest_pull_request_to_move_first_with_its_moves_in_order(tmp_path):
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}}, base_dir=tmp_path)
    conn = history.connect(config.history_db_path)
    for pr_id, number in (("A", 1), ("B", 2)):
        conn.execute(
            "INSERT INTO seen (pr_id, repo, number, title, url, state, lane, known_at) VALUES (?, ?, ?, ?, ?, 'listed', 'your_turn', ?)",
            (pr_id, CORE, number, f"Pull request {number}", f"https://github.com/{CORE}/pull/{number}", stamp("01-01 00:00")),
        )
    for pr_id, when, kind, before, after in (
        ("A", "01-10 09:00", "moved", "not_started", "their_turn"),
        ("B", "01-10 10:00", "joined", None, "not_started"),
        ("A", "01-10 11:00", "moved", "their_turn", "your_turn"),
        ("B", "11-25 10:00", "joined", None, "not_started"),        # from the year before: 46 days back
    ):
        stamped = stamp(when).replace("2030-11", "2029-11")
        conn.execute(
            "INSERT INTO moves (pr_id, at, noticed_at, kind, from_lane, to_lane) VALUES (?, ?, ?, ?, ?, ?)",
            (pr_id, stamped, stamped, kind, before, after),
        )
    conn.commit()
    conn.close()

    now = at("01-10 12:00")
    page = build_history(config, {"A", "B"}, now=now, zone=UTC)
    assert [day.title for day in page.days] == ["Today, Thursday, January 10"]
    day = page.days[0]
    assert [pr.id for pr in day.prs] == ["A", "B"]
    assert [move.time for move in day.prs[0].moves] == ["9:00 AM", "11:00 AM"]
    assert day.prs[0].marker == "your_turn" and day.prs[1].marker == "not_started"
    assert page.older and page.span == 30
    # Asking for more reaches back to it, with the year, since it is not this one.
    further = build_history(config, {"A", "B"}, now=now, zone=UTC, days=60)
    assert [day.title for day in further.days][-1] == "Sunday, November 25, 2029" and not further.older
    # Days are counted where you are. Ten hours behind UTC, 9 AM there on the 10th was 11 PM on the 9th.
    behind = build_history(config, {"A", "B"}, now=now, zone=timezone(timedelta(hours=-10)))
    assert [day.title for day in behind.days] == ["Today, Thursday, January 10", "Yesterday, Wednesday, January 9"]
    assert [pr.id for pr in behind.days[0].prs] == ["A", "B"] and [pr.id for pr in behind.days[1].prs] == ["A"]
    assert behind.days[1].prs[0].moves[0].time == "11:00 PM"


def test_history_looks_after_every_job_and_is_shown_in_a_dialog_off_the_top_bar(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    world.add(asked_of_me("PR2", 2, author="dave", asker="dave", when="01-01 09:00"), "review-requested:@me")
    world.sync("01-01 10:00")
    world.change("PR2", "01-02 12:00", merged("M2", "bob", "01-02 12:00"), prState="MERGED",
                 mergedAt=stamp("01-02 12:00"), closedAt=stamp("01-02 12:00"))

    def run(full):
        conn = db.connect(world.config.cache_db_path)
        try:
            syncer = Syncer(world.config, conn, world.github, store=world.store)
            syncer.now = stamp("01-02 13:00")
            return syncer.run()
        finally:
            conn.close()

    manager = SyncManager(world.config, run=run)
    app = create_app(world.config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",),
                     clock=lambda: at("01-02 13:00"))
    client = TestClient(app)
    manager.start()
    for _ in range(500):
        if not manager.snapshot(None)["running"]:
            break
        threading.Event().wait(0.01)
    assert [m["kind"] for m in world.moves()] == ["merged"]

    html = client.get("/").text
    bar = html.split('<header class="bar">')[1].split("</header>")[0]
    # Between the @ and the switch that masks names, a picture with its name kept for those who cannot see it.
    assert bar.index('id="mentions-place"') < bar.index("data-history") < bar.index('id="mask"')
    opener = bar.split("data-history")[1].split("</a>")[0]
    assert 'aria-label="History"' in opener and 'aria-keyshortcuts="h"' in opener and "<svg" in opener
    dialog = html.split('<dialog id="history"')[1].split("</dialog>")[0]
    # Its close button is a cross, named for those who cannot see it.
    assert 'class="dialog-close" aria-label="Close"' in dialog and ">Close<" not in dialog
    # And the list of mentions has the same.
    mentions = html.split('<dialog id="mentions"')[1].split("</dialog>")[0]
    assert 'class="dialog-close" aria-label="Close"' in mentions and ">Close<" not in mentions
    assert "<kbd>h</kbd>" in html.split('<dialog id="keys"')[1]

    part = client.get("/history?partial=1").text
    assert "Today, Wednesday, January 2" in part and "<strong>Merged</strong> by @bob" in part
    assert f'href="https://github.com/{CORE}/pull/2"' in part and "data-out" in part
    # Without the page's script it is a page of its own.
    assert "<h1 class=\"page-title\">History</h1>" in client.get("/history").text
    assert client.get("/history?partial=1&days=nonsense").status_code == 200
    # A masked row's link goes by way of the app, which sends the browser on.
    hop = client.get("/history/PR2/github", follow_redirects=False)
    assert hop.status_code == 302 and hop.headers["location"] == f"https://github.com/{CORE}/pull/2"
    assert client.get("/history/NOPE/github").status_code == 404


def test_each_pull_request_shows_its_title_and_its_first_and_last_move_with_two_or_more_between_folded(tmp_path):
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}}, base_dir=tmp_path)
    conn = history.connect(config.history_db_path)
    for pr_id, number in (("A", 1), ("B", 2), ("C", 3), ("D", 4)):
        conn.execute(
            "INSERT INTO seen (pr_id, repo, number, title, url, state, lane, known_at) VALUES (?, ?, ?, ?, ?, 'listed', 'your_turn', ?)",
            (pr_id, CORE, number, f"Pull request {number}", f"https://github.com/{CORE}/pull/{number}", stamp("01-01 00:00")),
        )
    # Close to noon UTC, so that every one falls on the same day wherever the machine running this is.
    for pr_id, when, before, after, words in (
        ("A", "01-02 12:00", "not_started", "their_turn", "first of A"),
        ("C", "01-02 12:01", "not_started", "your_turn", "only one of C"),
        ("B", "01-02 12:05", "not_started", "their_turn", "first of B"),
        ("D", "01-02 12:06", "not_started", "their_turn", "first of D"),
        ("D", "01-02 12:07", "their_turn", "your_turn", "second of D"),
        ("D", "01-02 12:08", "your_turn", "their_turn", "last of D"),
        ("A", "01-02 12:10", "their_turn", "your_turn", "second of A"),
        ("B", "01-02 12:15", "their_turn", "your_turn", "last of B"),
        ("A", "01-02 12:20", "your_turn", "their_turn", "third of A"),
        ("A", "01-02 12:30", "their_turn", "blocked", "last of A"),
    ):
        conn.execute(
            "INSERT INTO moves (pr_id, at, noticed_at, kind, from_lane, to_lane, words) VALUES (?, ?, ?, 'moved', ?, ?, ?)",
            (pr_id, stamp(when), stamp(when), before, after, words),
        )
    conn.commit()
    conn.close()
    manager = SyncManager(config, run=lambda full: SyncStats())
    app = create_app(config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",),
                     clock=lambda: at("01-02 12:45"))
    part = TestClient(app).get("/history?partial=1").text

    def item(pr_id):
        return part.split(f'data-id="{pr_id}"')[1].split('<li class="history-pr"')[0]

    a, b, c, d = item("A"), item("B"), item("C"), item("D")
    # The title comes first, on a line of its own, and the repository and number under it.
    assert a.index(">Pull request 1</a>") < a.index(f'<span class="ref">{CORE}#1</span>')
    # The first move and the last are out, and the two between are folded away under one line.
    folded = a.split("<details")[1].split("</details>")[0]
    assert 'data-moves="' in folded and '/A"' in folded and "<summary>2 more</summary>" in folded
    assert "second of A" in folded and "third of A" in folded
    assert "first of A" not in folded and "last of A" not in folded
    assert a.index("first of A") < a.index("<details") < a.index("second of A") < a.index("third of A") < a.index("last of A")
    # With only one between, it is shown as it is: a line to open it would save no room.
    assert "<details" not in d and d.index("first of D") < d.index("second of D") < d.index("last of D")
    # With two moves, or one, there is nothing between to fold.
    assert "<details" not in b and b.index("first of B") < b.index("last of B")
    assert "<details" not in c and c.count("only one of C") == 1


def test_moving_a_row_by_hand_is_written_down_at_once(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    world.sync("01-01 10:00")
    manager = SyncManager(world.config, run=lambda full: SyncStats())
    app = create_app(world.config, sync_manager=manager, background_sync=False, allowed_hosts=("testserver",),
                     clock=lambda: at("01-01 12:00"))
    client = TestClient(app)
    assert client.post("/pr/PR1/lane", data={"lane": "blocked"}, headers={"X-Requested-With": "fetch"}).status_code == 204
    assert [(m["to_lane"], m["words"], m["at"]) for m in world.moves()] == [("blocked", "you moved it", stamp("01-01 12:00"))]


def test_stepping_back_from_a_review_is_written_down_as_yours(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    i_reviewed(world, "PR1", "01-01 10:00", state="COMMENTED")
    world.change("PR1", "01-01 11:00", requested("PR1-again", "alice", "01-01 11:00"),
                 reviewRequests={"nodes": [{"requestedReviewer": user("me")}]})
    world.sync("01-01 11:30")

    # Asked again, it is your turn, until you watch it instead.
    world.store.set_stepped_back(CORE, 1, sensitive=False, at=stamp("01-01 12:00"), followed=True)
    assert world.look("01-01 12:05") == 1
    assert [(m["from_lane"], m["to_lane"], m["by"], m["words"], m["at"]) for m in world.moves()] == [
        ("your_turn", "their_turn", "you", "you stepped back from reviewing it", stamp("01-01 12:00")),
    ]

    # GitHub took you off its reviewers, and the sync that brings word of it moves nothing.
    removed = {"__typename": "ReviewRequestRemovedEvent", "id": "PR1-removed", "actor": user("me"),
               "createdAt": stamp("01-01 12:00"), "requestedReviewer": user("me")}
    world.change("PR1", "01-01 12:00", removed, reviewRequests={"nodes": []})
    world.github.searches["review-requested:@me"].remove("PR1")
    assert world.sync("01-01 12:30") == 0
