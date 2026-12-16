"""History: what it writes down as pull requests move, and how the dialog shows it."""

import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from review_docket import cli, db, history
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

    def page(self, *, show_sensitive=False, day=None, ended=None):
        conn = db.connect(self.config.cache_db_path)
        try:
            listed = listed_ids(conn)
        finally:
            conn.close()
        return build_history(self.config, listed, show_sensitive=show_sensitive, now=self.now, day=day, ended=ended, zone=UTC)


def prs(page) -> list:
    """Every pull request a History page shows, group after group."""
    return [pr for group in page.groups for pr in group.prs]


def counts(page) -> dict:
    """Each lane's count on a History page, as it began the day and as it ended it."""
    return {chip.key: (chip.start, chip.end) for chip in page.lanes}


def day_of(when: str) -> date:
    return at(when).date()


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
    assert page.groups == () and page.empty == "Nothing has moved today." and page.began == "Tuesday, January 1"
    # It counts what it saw. Where things stood as the day began, before it looked, it cannot say.
    assert counts(page)["not_started"] == (None, 1) and page.earlier is None and page.later is None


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

    # It opens on today, and steps back through the days that anything moved.
    page = world.page()
    assert page.title == "Today, Saturday, January 5" and page.today
    assert (page.earlier.title, page.earlier.href) == ("Yesterday, Friday, January 4", "/history?day=2030-01-04")
    assert page.later is None
    [gone] = prs(page)
    assert (gone.ref, gone.marker, gone.in_list, gone.href) == (f"{CORE}#2", "merged", False, f"https://github.com/{CORE}/pull/2")
    assert gone.moves[0].what == (("Merged", True), (" by @bob", False)) and gone.moves[0].then == "left your list"
    assert counts(page)["not_started"] == (1, 0) and {chip.key: chip.end for chip in page.endings}["merged"] == 1
    assert world.page(ended="merged").groups[0].title == "Merged today"

    page = world.page(day=day_of("01-04 00:00"))
    assert page.title == "Yesterday, Friday, January 4" and not page.today
    assert (page.later.title, page.later.href) == ("Today, Saturday, January 5", "/history")
    [back] = prs(page)
    assert (back.ref, back.marker, back.in_list, back.href) == (f"{CORE}#1", "your_turn", True, "/pr/PR1")
    assert back.moves[0].what == (("Their turn → ", False), ("Your turn", True))
    assert (back.moves[0].time, back.moves[0].then) == ("9:00 AM", "@alice commented")
    assert counts(page)["their_turn"] == (1, 0) and counts(page)["your_turn"] == (0, 1)

    page = world.page(day=day_of("01-02 00:00"))
    assert page.earlier is None and page.later.title == "Thursday, January 3"
    joined = prs(page)[0].moves[0]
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


def test_going_quiet_is_written_down_when_the_time_ran_out(tmp_path):
    world = World(tmp_path)
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    i_reviewed(world, "PR1", "01-01 10:00")
    world.sync("01-01 11:00")
    # Weeks on, with nobody acting, the list shows it stalled.
    later = at("03-01 09:00")
    conn = db.connect(world.config.cache_db_path)
    try:
        assert compute_all(conn, "me", world.config.status, later)["PR1"].lane == "stalled"
    finally:
        conn.close()
    # History writes that down too: nobody's act, dated when it had been quiet for long enough.
    assert world.look("03-01 09:00") == 1
    assert [(m["from_lane"], m["to_lane"], m["by"], m["words"], m["at"]) for m in world.moves()] == [
        ("their_turn", "stalled", None, "quiet for 28 days", stamp("01-29 10:00")),
    ]
    page = world.page(day=day_of("01-29 00:00"))
    assert counts(page)["their_turn"] == (1, 0) and counts(page)["stalled"] == (0, 1)
    assert prs(page)[0].marker == "stalled"
    # When someone acts on it again, it comes back, by what they did.
    world.change("PR1", "03-02 09:00", comment("C1", "alice", "03-02 09:00"))
    assert world.sync("03-02 10:00") == 1
    assert [(m["from_lane"], m["to_lane"], m["words"]) for m in world.moves()][-1] == ("stalled", "your_turn", "@alice commented")


def test_when_the_rules_for_lanes_change_history_catches_up_without_making_news_of_it(tmp_path):
    world = World(tmp_path)
    for pr_id, number, asked, reviewed in (("PR1", 1, "01-01 09:00", "01-01 10:00"), ("PR2", 2, "01-05 09:00", "01-05 10:00"),
                                           ("PR3", 3, "01-06 09:00", "01-06 10:00")):
        world.add(asked_of_me(pr_id, number, author="dave", asker="dave", when=asked), "review-requested:@me")
        i_reviewed(world, pr_id, reviewed)
    world.sync("01-20 11:00")
    # History began on the 20th, under older rules, by which the second and third had gone stalled after two weeks.
    # It wrote that down for the second.
    conn = history.connect(world.config.history_db_path)
    conn.execute("DELETE FROM meta WHERE key = 'lane_rules'")
    conn.execute("INSERT INTO meta (key, value) VALUES ('stalls_counted_at', ?)", (stamp("01-20 11:00"),))
    conn.execute("UPDATE seen SET lane = 'stalled' WHERE pr_id IN ('PR2', 'PR3')")
    conn.execute(
        "INSERT INTO moves (pr_id, at, noticed_at, kind, from_lane, to_lane, words) VALUES ('PR2', ?, ?, 'moved', ?, 'stalled', '')",
        (stamp("01-20 12:00"), stamp("01-20 12:00"), "your_turn"),
    )
    conn.commit()
    conn.close()

    # Under the new rules it takes four weeks. The first went stalled on the 29th, after History began, and that is
    # written down when it happened. The second is not stalled yet, and History has written down that it was, so that
    # is put right now, as the rules' doing. The third History has written nothing down about: as far as it knows, it
    # stood where it stands all along.
    assert world.look("01-30 09:00") == 2
    assert [(m["pr_id"], m["from_lane"], m["to_lane"], m["words"], m["at"]) for m in world.moves()][1:] == [
        ("PR1", "their_turn", "stalled", "quiet for 28 days", stamp("01-29 10:00")),
        ("PR2", "stalled", "your_turn", "the rules for lanes changed", stamp("01-30 09:00")),
    ]
    assert world.look("01-30 10:00") == 0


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

    shown = prs(world.page(show_sensitive=True))[0]
    assert shown.ref == f"{ADVISORY}#1"
    assert [m.then for m in shown.moves] == [
        "@alice commented and added the label “embargo”", "@alice added the label “embargo”",
    ]
    assert shown.moves[-1].reading == "Alice is waiting for the 4.2 release before going on."

    masked = prs(world.page())[0]
    assert (masked.ref, masked.title, masked.hidden) == ("(sensitive)", "Sensitive pull request, masked", True)
    assert masked.moves[-1].then == "@alice added a label"
    assert masked.moves[-1].reading is None and masked.moves[-1].reading_masked


def seed(tmp_path, prs, moves, began=None):
    """A History store written straight: `prs` as (ID, number, state, lane), as it saw them last, and `moves` as (ID,
    time, kind, from, to, words). It began at `began`, by default the first of January."""
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}}, base_dir=tmp_path)
    conn = history.connect(config.history_db_path)
    for pr_id, number, state, lane in prs:
        conn.execute(
            "INSERT INTO seen (pr_id, repo, number, title, url, state, lane, known_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (pr_id, CORE, number, f"Pull request {number}", f"https://github.com/{CORE}/pull/{number}", state, lane,
             stamp("01-01 00:00")),
        )
    for pr_id, when, kind, before, after, words in moves:
        conn.execute(
            "INSERT INTO moves (pr_id, at, noticed_at, kind, from_lane, to_lane, words) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pr_id, when, when, kind, before, after, words),
        )
    conn.execute("INSERT INTO meta (key, value) VALUES ('began_at', ?)", (began or stamp("01-01 00:00"),))
    conn.commit()
    conn.close()
    return config


def test_a_day_lists_the_latest_pull_request_to_move_first_with_its_moves_in_order(tmp_path):
    last_year = stamp("11-25 10:00").replace("2030", "2029")
    config = seed(tmp_path, [("A", 1, "listed", "your_turn"), ("B", 2, "listed", "their_turn")], [
        ("B", last_year, "joined", None, "not_started", ""),
        ("A", stamp("01-10 09:00"), "moved", "not_started", "their_turn", ""),
        ("B", stamp("01-10 10:00"), "moved", "not_started", "their_turn", ""),
        ("A", stamp("01-10 11:00"), "moved", "their_turn", "your_turn", ""),
    ], began=last_year)

    now = at("01-10 12:00")
    page = build_history(config, {"A", "B"}, now=now, zone=UTC)
    assert page.title == "Today, Thursday, January 10"
    assert [pr.id for pr in prs(page)] == ["A", "B"]
    assert [move.time for move in prs(page)[0].moves] == ["9:00 AM", "11:00 AM"]
    assert [pr.marker for pr in prs(page)] == ["your_turn", "their_turn"]
    # The day before it that anything moved, with the year, since it is not this one.
    assert (page.earlier.title, page.earlier.href) == ("Sunday, November 25, 2029", "/history?day=2029-11-25")
    # Days are counted where you are. Ten hours behind UTC, 9 AM there on the 10th was 11 PM on the 9th.
    behind = build_history(config, {"A", "B"}, now=now, zone=timezone(timedelta(hours=-10)))
    assert [pr.id for pr in prs(behind)] == ["A", "B"] and behind.earlier.title == "Yesterday, Wednesday, January 9"
    before = build_history(config, {"A", "B"}, now=now, zone=timezone(timedelta(hours=-10)), day=date(2030, 1, 9))
    assert [pr.id for pr in prs(before)] == ["A"] and prs(before)[0].moves[0].time == "11:00 PM"


def test_a_day_counts_each_lane_as_it_began_and_ended_and_each_count_shows_what_it_counts(tmp_path):
    config = seed(tmp_path, [
        ("A", 1, "listed", "your_turn"), ("B", 2, "listed", "their_turn"), ("C", 3, "merged", None),
        ("D", 4, "listed", "not_started"), ("E", 5, "listed", "their_turn"), ("F", 6, "closed", None),
        ("G", 7, "listed", "your_turn"), ("H", 8, "listed", "their_turn"),
    ], [
        ("A", stamp("01-10 09:00"), "moved", "their_turn", "your_turn", ""),
        ("B", stamp("01-10 10:00"), "moved", "your_turn", "their_turn", ""),
        ("C", stamp("01-10 11:00"), "merged", "your_turn", None, ""),
        ("D", stamp("01-10 12:00"), "joined", None, "not_started", ""),
        ("F", stamp("01-10 13:00"), "closed", "their_turn", None, ""),
        # Out of its lane and back in the same day.
        ("G", stamp("01-10 14:00"), "moved", "your_turn", "blocked", ""),
        ("G", stamp("01-10 15:00"), "moved", "blocked", "your_turn", ""),
        ("H", stamp("01-11 09:00"), "moved", "your_turn", "their_turn", ""),
    ])

    def page(ended=None):
        return build_history(config, set(), now=at("01-11 12:00"), zone=UTC, day=date(2030, 1, 10), ended=ended)

    everything = page()
    # E, which nothing happened to, counts in its lane all the same, and so does H, which moved the next day.
    assert counts(everything) == {
        "your_turn": (4, 3), "ready": (0, 0), "their_turn": (3, 2), "blocked": (0, 0), "stalled": (0, 0),
        "not_started": (0, 1),
    }
    assert {chip.key: chip.end for chip in everything.endings} == {"merged": 1, "closed": 1, "dropped": 0}
    assert (everything.everything.end, everything.everything.on) == (6, True)
    assert [pr.id for pr in prs(everything)] == ["G", "F", "D", "C", "B", "A"]
    assert everything.later.href == "/history" and everything.earlier is None

    # A lane shows what ended the day in it, then what left it. Its own link shows everything again; the others
    # show only theirs, on the same day, and so do the arrows to other days.
    mine = page("your_turn")
    assert [(group.title, [pr.id for pr in group.prs]) for group in mine.groups] == [
        ("Ended the day in Your turn", ["G", "A"]), ("Left Your turn that day", ["C", "B"]),
    ]
    chips = {chip.key: chip for chip in mine.lanes}
    assert chips["your_turn"].on and chips["your_turn"].href == "/history?day=2030-01-10"
    assert chips["their_turn"].href == "/history?day=2030-01-10&ended=their_turn"
    assert mine.later.href == "/history?ended=your_turn"
    assert chips["your_turn"].words == "Your turn: 4 as the day began, 3 as it ended"

    # How the day took pull requests off your list shows them under a line that says so.
    assert [(group.title, [pr.id for pr in group.prs]) for group in page("merged").groups] == [("Merged that day", ["C"])]
    assert [(group.title, [pr.id for pr in group.prs]) for group in page("closed").groups] == [("Closed that day", ["F"])]
    # G went into Blocked and out again: it ended the day elsewhere.
    blocked = page("blocked")
    assert blocked.groups == () and blocked.empty == "Nothing moved into or out of Blocked that day."
    assert page("dropped").empty == "Nothing was dropped from your list that day."
    # Asking for nonsense shows everything.
    assert page("nonsense").everything.on

    # Drawn, each count is the link that shows what it counts, and says how it changed when it did.
    templates = Environment(loader=FileSystemLoader(Path(history.__file__).parent / "templates"), autoescape=True)
    html = templates.get_template("_history.html").render(history=mine)
    chip = html.split('data-history-go="your_turn"')[1].split("</a>")[0]
    assert 'aria-current="true"' in chip and "<b>4 → 3</b>" in chip and 'href="/history?day=2030-01-10"' in html
    assert "<b>0</b>" in html.split('data-history-go="ready"')[1].split("</a>")[0]
    # Only Everything shows its name. The others, the chosen one too, keep theirs for a screen reader.
    def name(key):
        return html.split(f'data-history-go="{key}"')[1].split('<span class="history-chip-name')[1].split("</span>")[0]
    assert name("everything") == '">Everything' and name("your_turn") == ' visually-hidden">Your turn'
    assert name("ready") == ' visually-hidden">Ready to merge' and name("merged") == ' visually-hidden">Merged'
    assert "Ended the day in Your turn" in html and "so far" not in html
    assert 'data-history-go="later"' in html and 'data-history-go="earlier"' not in html
    # Everything and how the day took pull requests off your list come first; each lane's count on a row of its own,
    # in the list's order. Nothing is said under the day.
    first, lanes = html.split('class="plain history-chips')[1:3]
    keys = [part.split('"')[0] for part in first.split('data-history-go="')[1:]]
    assert keys == ["everything", "merged", "closed", "dropped"]
    keys = [part.split('"')[0] for part in lanes.split("</ul>")[0].split('data-history-go="')[1:]]
    assert keys == ["your_turn", "ready", "their_turn", "blocked", "not_started", "stalled"]
    assert "history-note" not in html


def test_a_search_narrows_the_day_on_show_and_goes_with_you_from_day_to_day(tmp_path):
    config = seed(tmp_path, [
        ("A", 1, "listed", "your_turn"), ("B", 2, "listed", "their_turn"), ("C", 3, "merged", None),
    ], [
        ("A", stamp("01-09 09:00"), "moved", "your_turn", "their_turn", "@alice commented"),
        ("A", stamp("01-10 09:00"), "moved", "their_turn", "your_turn", "@alice pushed commits"),
        ("B", stamp("01-10 10:00"), "moved", "your_turn", "their_turn", "you approved it"),
        ("C", stamp("01-10 11:00"), "merged", "your_turn", None, "by @bob"),
    ])

    def page(q, ended=None, day=date(2030, 1, 10)):
        return build_history(config, set(), now=at("01-11 12:00"), zone=UTC, day=day, ended=ended, q=q)

    # By who did what, by title, and by repository and number: every word must be there, in any case.
    assert [pr.id for pr in prs(page("alice"))] == ["A"]
    assert [pr.id for pr in prs(page("pull REQUEST 2"))] == ["B"]
    assert [pr.id for pr in prs(page(f"{CORE}#3"))] == ["C"]
    assert [pr.id for pr in prs(page("bob merged"))] == ["C"] and prs(page("bob approved")) == []
    # It narrows the count chosen too, and leaves the counts as the day's.
    narrowed = page("alice", ended="your_turn")
    assert [(group.title, [pr.id for pr in group.prs]) for group in narrowed.groups] == [("Ended the day in Your turn", ["A"])]
    assert narrowed.everything.end == 3 and counts(narrowed)["your_turn"] == (2, 1)
    # Nothing found says so, and the links to other days and counts keep the search.
    nothing = page("carol")
    assert nothing.groups == () and nothing.empty == "Nothing that day matches “carol”."
    assert nothing.earlier.href == "/history?day=2030-01-09&q=carol"
    assert {chip.key: chip.href for chip in nothing.endings}["merged"] == "/history?day=2030-01-10&ended=merged&q=carol"
    assert [pr.id for pr in prs(page("carol", day=date(2030, 1, 9)))] == []
    assert [pr.id for pr in prs(page("alice", day=date(2030, 1, 9)))] == ["A"]


def test_a_search_of_a_masked_pull_request_finds_only_what_is_shown(tmp_path):
    config = seed(tmp_path, [("A", 1, "listed", "your_turn")], [
        ("A", stamp("01-10 09:00"), "moved", "their_turn", "your_turn", "@alice added the label “embargo”"),
    ])
    conn = history.connect(config.history_db_path)
    conn.execute("UPDATE seen SET is_sensitive = 1")
    conn.execute("UPDATE moves SET masked_words = '@alice added a label'")
    conn.commit()
    conn.close()

    def found(q, show_sensitive=False):
        return [pr.id for pr in prs(build_history(config, set(), now=at("01-10 12:00"), zone=UTC, q=q, show_sensitive=show_sensitive))]

    assert found("embargo") == [] and found("openedx") == [] and found("request 1") == []
    assert found("alice") == ["A"] and found("sensitive") == ["A"]
    assert found("embargo", show_sensitive=True) == ["A"]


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
    # It has a search box of its own, which "/" goes to.
    assert '<input id="history-q" type="search"' in dialog and 'aria-keyshortcuts="/"' in dialog
    # And the list of mentions has the same.
    mentions = html.split('<dialog id="mentions"')[1].split("</dialog>")[0]
    assert 'class="dialog-close" aria-label="Close"' in mentions and ">Close<" not in mentions
    assert "<kbd>h</kbd>" in html.split('<dialog id="keys"')[1]

    part = client.get("/history?partial=1").text
    assert "Today, Wednesday, January 2" in part and "<strong>Merged</strong> by @bob" in part
    assert f'href="https://github.com/{CORE}/pull/2"' in part and "data-out" in part
    # Without the page's script it is a page of its own.
    assert "<h1 class=\"page-title\">History</h1>" in client.get("/history").text
    assert client.get("/history?partial=1&day=nonsense&ended=nonsense").status_code == 200
    # A masked row's link goes by way of the app, which sends the browser on.
    hop = client.get("/history/PR2/github", follow_redirects=False)
    assert hop.status_code == 302 and hop.headers["location"] == f"https://github.com/{CORE}/pull/2"
    assert client.get("/history/NOPE/github").status_code == 404


def test_each_pull_request_shows_its_title_and_its_first_and_last_move_with_two_or_more_between_folded(tmp_path):
    # Close to noon UTC, so that every one falls on the same day wherever the machine running this is.
    config = seed(tmp_path, [(pr_id, number, "listed", "your_turn") for pr_id, number in (("A", 1), ("B", 2), ("C", 3), ("D", 4))], [
        (pr_id, stamp(when), "moved", before, after, words) for pr_id, when, before, after, words in (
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
        )
    ])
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


def test_the_day_says_how_many_times_claude_read_and_what_it_cost(tmp_path):
    config = seed(tmp_path, [("A", 1, "listed", "your_turn")], [
        ("A", stamp("01-05 09:00"), "moved", "their_turn", "your_turn", ""),
        ("A", stamp("01-10 09:00"), "moved", "your_turn", "their_turn", ""),
        ("A", stamp("01-11 09:00"), "moved", "their_turn", "your_turn", ""),
    ])
    for when, ok, cost in (
        ("01-05 09:00", True, 0.004), ("01-05 09:01", False, None),        # under a cent, and a failure that cost nothing
        ("01-06 09:00", False, None),
        ("01-10 09:00", True, 0.05), ("01-10 10:00", True, 0.0812), ("01-10 11:00", False, 0.0035),
        ("01-11 00:30", True, 0.02),
    ):
        history.note_reading(config, stamp(when), ok, cost)

    def spent(day, zone=UTC):
        return build_history(config, set(), now=at("01-11 12:00"), zone=zone, day=date(2030, 1, day)).spent

    # An answer that could not be used cost as much as one that could, and counts.
    assert spent(10) == "3 readings by Claude, for $0.13. 1 failed."
    assert spent(11) == "1 reading by Claude, for $0.02."
    assert spent(5) == "2 readings by Claude, for under $0.01. 1 failed."
    # When Claude Code said nothing of what it cost, nothing is said of it.
    assert spent(6) == "1 reading by Claude. 1 failed."
    assert spent(7) is None
    # Days are counted where you are. Ten hours behind UTC, 9 AM on the 10th was the 9th there, and half past
    # midnight on the 11th was still the 10th.
    assert spent(10, timezone(timedelta(hours=-10))) == "3 readings by Claude, for $0.10. 1 failed."
    # The daily budget is held to the same sum, over the same day.
    assert round(history.spent_today(config, at("01-10 12:00"), UTC), 4) == 0.1347
    assert round(history.spent_today(config, at("01-10 12:00"), timezone(timedelta(hours=-10))), 4) == 0.1047
    assert history.spent_today(config, at("01-07 12:00"), UTC) == 0.0

    # Drawn, it is beside the date, and says what a reading is to the pointer. A day without any says nothing.
    templates = Environment(loader=FileSystemLoader(Path(history.__file__).parent / "templates"), autoescape=True)
    page = build_history(config, set(), now=at("01-11 12:00"), zone=UTC, day=date(2030, 1, 10))
    row = templates.get_template("_history.html").render(history=page).split('<div class="history-day-row">')[1]
    row = row.split('<ul class="plain history-chips"')[0]
    assert row.index("</nav>") < row.index('<p class="history-spent"')
    assert "3 readings by Claude, for $0.13. 1 failed.</p>" in row and "as Claude Code reported it" in row
    quiet = build_history(config, set(), now=at("01-11 12:00"), zone=UTC, day=date(2030, 1, 7))
    assert "history-spent" not in templates.get_template("_history.html").render(history=quiet)


def test_each_reading_by_the_app_or_the_command_is_written_down(tmp_path):
    # A stand-in for Claude Code, which answers every conversation the same way and says what that cost.
    fake = tmp_path / "claude"
    answer = {"is_error": False, "total_cost_usd": 0.0125, "modelUsage": {"claude-test-1": {}}, "structured_output": {
        "next_move": "you", "waiting_on": "", "confidence": "high", "reason": "The author says it is ready.", "evidence": []}}
    fake.write_text(f"#!/bin/sh\ncat > /dev/null\necho '{json.dumps(answer)}'\n")
    fake.chmod(0o755)
    world = World(tmp_path, ai={"enabled": True}, sessions={"claude": str(fake)})
    world.add(asked_of_me("PR1", 1, author="alice", asker="alice", when="01-01 09:00"), "review-requested:@me")
    world.add(asked_of_me("PR2", 2, author="dave", asker="dave", when="01-01 09:00"), "review-requested:@me")
    world.sync("01-01 10:00")

    def readings():
        conn = history.connect(world.config.history_db_path)
        try:
            return [(row["ok"], row["cost_usd"]) for row in conn.execute("SELECT * FROM readings ORDER BY id")]
        finally:
            conn.close()

    manager = SyncManager(world.config, run=lambda full: SyncStats())
    assert manager.start_read()
    for _ in range(500):
        if not manager.snapshot(None)["running"]:
            break
        threading.Event().wait(0.01)
    assert manager.read_error is None
    assert readings() == [(1, 0.0125), (1, 0.0125)]

    conn = db.connect(world.config.cache_db_path)
    try:
        assert cli.run_read(world.config, conn, ref="openedx/openedx-core#1", everything=False, dry_run=False, show_case=False) == 0
    finally:
        conn.close()
    assert readings() == [(1, 0.0125)] * 3


def test_the_app_and_the_command_stop_reading_once_the_day_has_cost_the_budget(tmp_path, capsys):
    """Two copies of the app a prompt version apart once read every pull request on every sync, for $24 in an afternoon."""
    fake = tmp_path / "claude"
    answer = {"is_error": False, "total_cost_usd": 0.0125, "modelUsage": {"claude-test-1": {}}, "structured_output": {
        "next_move": "you", "waiting_on": "", "confidence": "high", "reason": "The author says it is ready.", "evidence": []}}
    fake.write_text(f"#!/bin/sh\ncat > /dev/null\necho '{json.dumps(answer)}'\n")
    fake.chmod(0o755)
    world = World(tmp_path, ai={"enabled": True, "daily_budget_usd": 0.02, "parallel": 1}, sessions={"claude": str(fake)})
    for number, author in ((1, "alice"), (2, "dave"), (3, "erin")):
        world.add(asked_of_me(f"PR{number}", number, author=author, asker=author, when="01-01 09:00"), "review-requested:@me")
    world.sync("01-01 10:00")

    def readings():
        conn = history.connect(world.config.history_db_path)
        try:
            return conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        finally:
            conn.close()

    manager = SyncManager(world.config, run=lambda full: SyncStats())
    assert manager.start_read()
    for _ in range(500):
        if not manager.snapshot(None)["running"]:
            break
        threading.Event().wait(0.01)
    # $0.0125, then $0.025: the second reading reached the budget, and the third is left for tomorrow.
    assert readings() == 2
    assert "and the daily budget is $0.02." in manager.read_error
    assert manager.read_summary.startswith("Claude read 2, then stopped: today's readings have cost $0.0")

    # The command is held to the same day's budget, and asks Claude nothing.
    conn = db.connect(world.config.cache_db_path)
    try:
        assert cli.run_read(world.config, conn, ref="openedx/openedx-core#1", everything=False, dry_run=False, show_case=False) == 1
        assert cli.run_read(world.config, conn, ref=None, everything=False, dry_run=True, show_case=False) == 0
    finally:
        conn.close()
    assert readings() == 2
    said = capsys.readouterr()
    assert "and the daily budget is $0.02." in said.err
    assert "of the daily budget of $0.02." in said.out
