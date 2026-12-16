"""History: where each pull request on your list moved, day by day.

The list works out every row's lane afresh each time it is drawn, and keeps none of them. History keeps the
last lane it saw for each pull request. It looks again after each sync, each reading by Claude, and each change
you make in the app, and writes down a move wherever a lane differs: from where, to where, who did what to
cause it, and when. It also writes down a pull request joining your list, leaving it, being merged or closed,
and being reopened. And it writes down each time Claude is asked to read a pull request, with what Claude Code said
that cost, so that the dialog can say what a day's readings came to.

It records what someone did, and one thing time does: a row going stalled, when nobody has done anything on it
for long enough. That move is dated when the time ran out. Otherwise it looks past what time alone does: a Claude
review in hand never goes stale, and a snooze is looked past, since snoozing is mostly tidying. See views.place.

What it records is only as fine as how often it looks. While the app is closed it looks at nothing, so a pull
request that moved twice in that time shows one move, from where it was to where it is. Each move is dated by
what caused it, as near as GitHub's record can say, and not by when it was noticed.

Everything here stays in data_dir, apart from the cache, which can be thrown away and rebuilt from GitHub
where History cannot. Nothing of it is synced: each machine keeps a history of its own. Sensitive pull requests
are kept like the rest, and masked when shown.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from urllib.parse import urlencode

from . import ai, db
from .config import Config
from .sessions import Session, SessionView, describe
from .state import PrState, StateStore
from .status import LANE_TITLES, LANES, Event, Status, load_facts
from .views import HIDDEN_REF, HIDDEN_TITLE, place, reviewing_session, safe_url

SCHEMA_VERSION = 2       # 2 adds readings
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Every pull request History has seen, as it stood when it last looked.
CREATE TABLE IF NOT EXISTS seen (
    pr_id        TEXT PRIMARY KEY,
    repo         TEXT NOT NULL,
    number       INTEGER NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL DEFAULT '',
    is_sensitive INTEGER NOT NULL DEFAULT 0,
    state        TEXT NOT NULL,              -- listed (on your list), merged, closed, or left (open, off your list)
    lane         TEXT,                       -- for one on your list: its lane, as History counts lanes
    reasons      TEXT NOT NULL DEFAULT '[]', -- why it was on your list
    known_at     TEXT NOT NULL               -- the sync whose data it was last seen in: nothing before it is news
);

-- What happened: one row for each move, and for each pull request joining or leaving your list.
CREATE TABLE IF NOT EXISTS moves (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pr_id        TEXT NOT NULL REFERENCES seen (pr_id),
    at           TEXT NOT NULL,              -- when it happened, as near as can be told
    noticed_at   TEXT NOT NULL,              -- when this machine noticed
    kind         TEXT NOT NULL,              -- moved, joined, left, merged, closed, or reopened
    from_lane    TEXT,
    to_lane      TEXT,
    by           TEXT,                       -- what moved it: github, claude, session, or you; NULL if not known
    words        TEXT NOT NULL DEFAULT '',   -- who did what: "@alice pushed 3 commits and commented"
    masked_words TEXT NOT NULL DEFAULT '',   -- the same, with nothing a masked row may show: label names
    reading      TEXT                        -- Claude's reading, when that is what moved it: hidden while masked
);
CREATE INDEX IF NOT EXISTS moves_by_time ON moves (at);
CREATE INDEX IF NOT EXISTS moves_by_pr ON moves (pr_id, at);

-- Each time Claude was asked to read a pull request, and what Claude Code said it cost, for the day's total. Kept
-- here and not with the readings in the cache, which keeps only the latest for each pull request.
CREATE TABLE IF NOT EXISTS readings (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,              -- when the answer came
    ok       INTEGER NOT NULL,           -- 1 if the answer could be used
    cost_usd REAL                        -- as Claude Code reported it; NULL if it reported nothing
);
CREATE INDEX IF NOT EXISTS readings_by_time ON readings (at);
"""
TIME_FORMAT = db.TIME_FORMAT
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
# What someone does on GitHub that can move a pull request, and so can be named as what moved it. Being
# mentioned in another issue cannot.
ACTS = (
    "comment", "review", "commit", "force_pushed", "review_requested", "review_request_removed", "review_dismissed",
    "ready_for_review", "converted_to_draft", "labeled", "unlabeled", "merged", "closed", "reopened",
)
REVIEW_ACTS = {"APPROVED": "approved", "CHANGES_REQUESTED": "requested changes", "COMMENTED": "commented in a review"}
PLAIN_ACTS = {
    "force_pushed": "force-pushed",
    "comment": "commented",
    "review_dismissed": "dismissed a review",
    "ready_for_review": "marked it ready for review",
    "converted_to_draft": "moved it back to draft",
    "merged": "merged it",
    "closed": "closed it",
    "reopened": "reopened it",
}
ENDED = {"MERGED": "merged", "CLOSED": "closed"}
# Which rules History's lanes go by. When they change, a row can stand somewhere else though nobody did anything, and
# History's first look under the new rules catches up with that instead of writing it all down as news.
#   1  rows go stalled, which they did not before
#   2  every lane stalls, Not started too, after stalled_after_days (4 weeks by default); Snoozed is not a lane
LANE_RULES = "2"
RULES_WORDS = "the rules for lanes changed"


def connect(path: Path) -> sqlite3.Connection:
    """Open History's database, creating it and its tables if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        conn.execute("PRAGMA journal_mode = WAL")       # lets the dialog read while a look is being written down
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    return conn


# ------------------------------------------------------------------ recording


def note_reading(config: Config, at: str, ok: bool, cost_usd: float | None) -> None:
    """Write down one time Claude was asked to read a pull request: when its answer came, whether the answer could be
    used, and what Claude Code said it cost. The reading pass calls this after each answer, for the day's total."""
    history = connect(config.history_db_path)
    try:
        history.execute("INSERT INTO readings (at, ok, cost_usd) VALUES (?, ?, ?)", (at, int(ok), cost_usd))
        history.commit()
    finally:
        history.close()


def spent_today(config: Config, now: datetime | None = None, zone: tzinfo | None = None) -> float:
    """What Claude's readings have cost so far on the day `now` falls in, where you are, as Claude Code reported it.

    The same day, and the same sum, as History's line beside the date. The reading pass holds it to
    [ai] daily_budget_usd.
    """
    if not config.history_db_path.exists():
        return 0.0
    day = _local(now or datetime.now(timezone.utc), zone).date()
    start, end = _utc_text(_midnight(day, zone)), _utc_text(_midnight(day + timedelta(days=1), zone))
    history = connect(config.history_db_path)
    try:
        (cost,) = history.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM readings WHERE at >= ? AND at < ?", (start, end)
        ).fetchone()
    finally:
        history.close()
    return float(cost)


@dataclass(frozen=True)
class Listed:
    """A pull request on your list, and where History counts it as standing."""

    row: Mapping
    lane: str
    by: str                          # what put it in that lane last: rules, claude, session or you
    status: Status
    choice: PrState
    verdict: ai.Verdict | None
    reviewing: SessionView | None
    events: tuple[Event, ...]        # what people did on it, bots left out, oldest first
    reasons: frozenset[str]


@dataclass(frozen=True)
class Move:
    kind: str
    at: str
    from_lane: str | None = None
    to_lane: str | None = None
    by: str | None = None
    words: str = ""
    masked_words: str = ""
    reading: str | None = None


class Recorder:
    """Looks at where every pull request on your list stands, and writes down what moved. One look at a time.

    `sessions` gives the Claude sessions by pull request, as the list has them, since a review in hand moves a
    row as the list shows it. `clock`, for tests, gives the time.
    """

    def __init__(
        self,
        config: Config,
        store: StateStore,
        sessions: Callable[[], dict[str, list[Session]]] = dict,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.sessions = sessions
        self.clock = clock
        self.error: str | None = None      # why the last look failed, to say in the dialog
        self._lock = threading.Lock()

    def record(self) -> int:
        """Look, and write down what moved since the last look. Returns how many things it wrote down.

        Before the first sync there is nothing to look at. The first look of all writes nothing down: it only
        notes where everything stands, for the next to compare with. Otherwise every pull request on the list
        would be written down as joining it the day History began.
        """
        with self._lock:
            now = (self.clock() if self.clock else datetime.now(timezone.utc)).astimezone(timezone.utc)
            cache = db.connect(self.config.cache_db_path)
            try:
                known_at = db.get_meta(cache, "last_sync")
                if not known_at:
                    return 0
                viewer = db.get_meta(cache, "viewer") or ""
                listed = list_standing(cache, self.config, self.store, self.sessions(), viewer, now)
                history = connect(self.config.history_db_path)
                try:
                    written = _compare(history, cache, self.config, self.store, viewer, listed, known_at, now)
                    history.commit()
                finally:
                    history.close()
            finally:
                cache.close()
            return written

    def record_quietly(self) -> None:
        """Look, as `record` does, keeping what went wrong to say in the dialog instead of raising it. A look that
        fails must not get in the way of what asked for it, such as a sync."""
        try:
            self.record()
        except Exception as error:  # noqa: BLE001 - said in the dialog
            self.error = str(error) or error.__class__.__name__
        else:
            self.error = None


def list_standing(
    cache: sqlite3.Connection,
    config: Config,
    store: StateStore,
    sessions: dict[str, list[Session]],
    viewer: str,
    now: datetime,
) -> dict[str, Listed]:
    """Every pull request on your list, by ID, with its lane as History counts lanes."""
    facts = load_facts(cache)
    choices = store.all()
    verdicts = ai.load_verdicts(cache) if config.ai.enabled else {}
    bots = {name.lower() for name in config.status.bots}
    found: dict[str, Listed] = {}
    for pr_id, pr_facts in facts.items():
        row = pr_facts.row
        choice = choices.get(f"{row['repo']}#{row['number']}".lower(), PrState())
        reasons = frozenset(json.loads(row["tracked_because"] or "[]"))
        if reasons == {"followed"} and not choice.followed:
            continue          # you have just stopped tracking it by hand: the list leaves it out already
        reviewing = reviewing_session([describe(session, now) for session in sessions.get(pr_id, ())])
        verdict = verdicts.get(pr_id)
        status, by = place(
            pr_facts, viewer, config, now, verdict=verdict, reviewing=reviewing, choice=choice, for_history=True
        )
        found[pr_id] = Listed(
            row=row, lane=status.lane, by=by, status=status, choice=choice, verdict=verdict, reviewing=reviewing,
            events=tuple(event for event in pr_facts.events if not (event.is_bot or event.who in bots)),
            reasons=reasons,
        )
    return found


def _compare(
    history: sqlite3.Connection,
    cache: sqlite3.Connection,
    config: Config,
    store: StateStore,
    viewer: str,
    listed: dict[str, Listed],
    known_at: str,
    now: datetime,
) -> int:
    now_text = now.strftime(TIME_FORMAT)
    seen = {row["pr_id"]: row for row in history.execute("SELECT * FROM seen")}
    latest = dict(history.execute("SELECT pr_id, MAX(at) FROM moves GROUP BY pr_id").fetchall())
    last_by = {pr_id: by for pr_id, by in history.execute("SELECT pr_id, by FROM moves ORDER BY at, id")}
    began = _get_meta(history, "began_at")
    first = began is None
    rules = _get_meta(history, "lane_rules") or ("1" if _get_meta(history, "stalls_counted_at") else "0")
    catching_up = not first and rules != LANE_RULES
    stall_days = config.status.stalled_after_days
    written = 0

    def floor(pr_id: str) -> str | None:
        """What happened to a pull request before this is old news: it had been seen, or written down, by then."""
        before = seen.get(pr_id)
        return max(filter(None, (before["known_at"] if before else None, latest.get(pr_id))), default=None)

    def write(pr_id: str, move: Move) -> None:
        nonlocal written
        history.execute(
            "INSERT INTO moves (pr_id, at, noticed_at, kind, from_lane, to_lane, by, words, masked_words, reading) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pr_id, move.at, now_text, move.kind, move.from_lane, move.to_lane, move.by, move.words,
             move.masked_words, move.reading),
        )
        written += 1

    for pr_id, item in listed.items():
        before = seen.get(pr_id)
        _see(history, item.row, "listed", item.lane, item.reasons, known_at)
        if first:
            continue
        if before is None or before["state"] == "left":
            write(pr_id, _joined(item, viewer, floor(pr_id), now_text))
        elif before["state"] in ENDED.values():
            write(pr_id, _reopened(item, viewer, floor(pr_id), now_text))
        elif before["lane"] != item.lane and catching_up:
            caught_up = _caught_up(item, before["lane"], began, latest.get(pr_id), now_text, stall_days)
            if caught_up:
                write(pr_id, caught_up)
        elif before["lane"] != item.lane:
            write(pr_id, _moved(
                item, before["lane"], viewer, floor(pr_id), now_text, last_by.get(pr_id), latest.get(pr_id), stall_days,
            ))

    followed = {key for key, choice in store.all().items() if choice.followed}
    for pr_id, before in seen.items():
        if before["state"] != "listed" or pr_id in listed:
            continue
        row = cache.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
        if row is None:
            # Gone from the cache altogether, as when this machine is set to stop holding sensitive pull requests.
            # Nobody did anything, so there is nothing to write down.
            history.execute("UPDATE seen SET state = 'left', lane = NULL WHERE pr_id = ?", (pr_id,))
            continue
        state = ENDED.get(row["state"], "left")
        still_followed = f"{row['repo']}#{row['number']}".lower() in followed
        move = _ended(row, _events(cache, config, pr_id), before, state, viewer, floor(pr_id), now_text, still_followed)
        _see(history, row, state, None, json.loads(before["reasons"] or "[]"), known_at)
        write(pr_id, move)

    if first:
        _set_meta(history, "began_at", now_text)
    if first or catching_up:
        _set_meta(history, "lane_rules", LANE_RULES)
    return written


def _caught_up(item: Listed, from_lane: str, began: str, last_at: str | None, now: str, stall_days: int) -> Move | None:
    """A pull request that stands somewhere else under new rules for lanes, though nobody did anything.

    One that has gone stalled is written down when it did, if History had begun by then and has written nothing down
    about it since. Otherwise, one History has written nothing down about at all stood there all along, as far as it
    knows, and nothing is written. One it has is written down now, as the rules' doing, so that the days it was
    somewhere else still count it there.
    """
    if item.lane == "stalled":
        went = _stalled_at(item)
        if went and went >= max(began, last_at or "") and went <= now:
            words = _quiet_words(stall_days)
            return Move("moved", went, from_lane, "stalled", None, words, words)
    if last_at is None:
        return None
    return Move("moved", now, from_lane, item.lane, None, RULES_WORDS, RULES_WORDS)


def _see(history: sqlite3.Connection, row: Mapping, state: str, lane: str | None, reasons: Iterable[str], known_at: str) -> None:
    history.execute(
        "INSERT INTO seen (pr_id, repo, number, title, url, is_sensitive, state, lane, reasons, known_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (pr_id) DO UPDATE SET repo = excluded.repo, number = excluded.number, title = excluded.title, "
        "url = excluded.url, is_sensitive = excluded.is_sensitive, state = excluded.state, lane = excluded.lane, "
        "reasons = excluded.reasons, known_at = excluded.known_at",
        (row["id"], row["repo"], row["number"], row["title"] or "", row["url"] or "", int(bool(row["is_sensitive"])),
         state, lane, json.dumps(sorted(reasons)), known_at),
    )


def _events(cache: sqlite3.Connection, config: Config, pr_id: str) -> tuple[Event, ...]:
    """What people did on one pull request, oldest first: for one no longer on your list, which load_facts leaves out."""
    bots = {name.lower() for name in config.status.bots}
    events = (
        Event(
            kind=row["kind"], actor=row["actor"], is_bot=bool(row["actor_is_bot"]), at=row["created_at"],
            state=row["state"], extra=json.loads(row["extra"]) if row["extra"] else {},
        )
        for row in cache.execute("SELECT * FROM pr_events WHERE pr_id = ? ORDER BY created_at, id", (pr_id,))
    )
    return tuple(event for event in events if not (event.is_bot or event.who in bots))


# ------------------------------------------------------------- what moved it


def _moved(
    item: Listed,
    from_lane: str,
    viewer: str,
    floor: str | None,
    now: str,
    last_by: str | None = None,
    last_at: str | None = None,
    stall_days: int = 14,
) -> Move:
    """A pull request that moved from one lane to another, and what moved it. `last_by` and `last_at` say what moved
    it the time before, and when, if it has moved before. `stall_days` is how long it takes a quiet one to stall."""
    def move(by: str | None, at: str | None, words: str = "", masked: str | None = None, reading: str | None = None) -> Move:
        return Move(
            "moved", _when(at, floor, now), from_lane, item.lane, by, words,
            words if masked is None else masked, reading,
        )

    if item.by == "you":
        return move("you", item.choice.lane_set_at, "you moved it")
    if item.by == "session" and item.reviewing:
        return move("session", item.reviewing.began_at, "you began a review with Claude")
    if item.by == "claude" and item.verdict:
        # Claude read the conversation and moved it. What it read was brought by the sync before it, which History
        # has looked at already, so what counts is all that anyone did since the pull request last moved: the
        # latest of them, up to when Claude read it.
        read_at = _plain(item.verdict.read_at) or now
        reading = item.verdict.reason or None
        acts = [event for event in item.events if event.kind in ACTS and _is_news(event.at, last_at) and event.at <= read_at]
        if not acts:
            return Move("moved", _when(read_at, last_at, now), from_lane, item.lane, "claude",
                        "Claude read the conversation", "Claude read the conversation", reading)
        words, masked, _ = _who_did(acts[-1].actor, acts, viewer)
        return Move("moved", _when(acts[-1].at, last_at, now), from_lane, item.lane, "claude", words, masked, reading)
    if item.lane == "stalled":
        # Nobody did anything on it for long enough. That is nobody's act, and it happened when the time ran out.
        return move(None, _stalled_at(item), _quiet_words(stall_days))

    status = item.status
    # You took yourself off its reviewers, with Watch instead of reviewing, and the rules see one you watch now.
    stepped_back = _plain(item.choice.stepped_back_at)
    if stepped_back and status.role == "watching" and _is_news(stepped_back, floor):
        return move("you", stepped_back, "you stepped back from reviewing it")
    pending = _plain(item.row["viewer_pending_at"])
    if status.firm and pending and _is_news(pending, floor):
        return move("github", pending, "you started a review on GitHub")
    # The rules say when the pull request came to stand as it does: the author's first reply since your review,
    # your own review, a request for it. Whoever did that moved it, and so did whatever they went on to do.
    since = _plain(status.since)
    if since and _is_news(since, floor):
        acts = [event for event in item.events if event.kind in ACTS and event.at >= since]
        if not acts:
            return move(None, since)
        words, masked, _ = _who_did(acts[0].actor, acts, viewer)
        return move("github", since, words, masked)
    acts = [event for event in item.events if event.kind in ACTS and _is_news(event.at, floor)]
    if not acts:
        # Nobody did anything. If you had put it where it was, you have let it go back where the rules put it.
        return move("you", None, "you put it back where the rules put it") if last_by == "you" else move(None, None)
    words, masked, at = _who_did(acts[-1].actor, acts, viewer)
    return move("github", at, words, masked)


def _stalled_at(item: Listed) -> str | None:
    """When a stalled pull request went stalled: once it had been quiet for long enough, as the rules say."""
    return _plain(item.status.stalled_at)


def _quiet_words(stall_days: int) -> str:
    return f"quiet for {stall_days} day{'' if stall_days == 1 else 's'}"


def _joined(item: Listed, viewer: str, floor: str | None, now: str) -> Move:
    """A pull request that came onto your list, and why."""
    row, reasons = item.row, item.reasons

    def move(by: str | None, at: str | None, words: str, masked: str | None = None) -> Move:
        return Move("joined", _when(at, floor, now), None, item.lane, by, words, words if masked is None else masked)

    if "review_requested" in reasons:
        asks = [
            event for event in item.events
            if event.kind == "review_requested" and _asks_for(event, viewer, via_team=row["viewer_request"] == "team")
        ]
        if not asks:
            return move("github", None, "your review was requested")
        ask = asks[-1]
        team = ask.extra.get("reviewer") if ask.extra.get("reviewer_kind") == "team" else None
        return move("github", ask.at, f"{_who(ask.actor, viewer)} asked for {f'a review from {team}' if team else 'your review'}")
    if "authored" in reasons:
        return move("you", row["created_at"], "you opened it")
    if "followed" in reasons:
        return move("you", None, "you chose to watch it")
    if "engaged" in reasons:
        mine = [event for event in item.events if event.kind in ACTS and event.who == viewer.lower()]
        if mine:
            words, masked, at = _who_did(mine[-1].actor, [e for e in mine if _is_news(e.at, floor)] or mine[-1:], viewer)
            return move("you", at, words, masked)
        return move("you", None, "you took part in it")
    if "watched_repo" in reasons:
        return move("github", row["created_at"], f"{_who(row['author'], viewer)} opened it in a repository you watch")
    if "watched_epic" in reasons:
        return move("github", None, "it is under an epic you watch")
    return move(None, None, "")


def _reopened(item: Listed, viewer: str, floor: str | None, now: str) -> Move:
    reopened = [event for event in item.events if event.kind == "reopened"]
    if not reopened:
        return Move("reopened", now, None, item.lane)
    last = reopened[-1]
    return Move("reopened", _when(last.at, floor, now), None, item.lane, "github", f"by {_who(last.actor, viewer)}",
                f"by {_who(last.actor, viewer)}")


def _ended(
    row: Mapping,
    events: tuple[Event, ...],
    before: Mapping,
    state: str,
    viewer: str,
    floor: str | None,
    now: str,
    still_followed: bool,
) -> Move:
    """A pull request that left your list: merged, closed, or still open but no longer one you track."""
    from_lane = before["lane"]
    if state in ("merged", "closed"):
        ending = [event for event in events if event.kind == state]
        at = _plain(row["merged_at"] if state == "merged" else row["closed_at"]) or (ending[-1].at if ending else None)
        words = f"by {_who(ending[-1].actor, viewer)}" if ending and ending[-1].actor else ""
        # It is a fact on GitHub when it was merged or closed, so that is its time, whenever it was noticed.
        return Move(state, min(at, now) if at else now, from_lane, None, "github" if words else None, words, words)
    withdrawn = [
        event for event in events
        if event.kind == "review_request_removed" and _asks_for(event, viewer, via_team=False) and _is_news(event.at, floor)
    ]
    if withdrawn:
        words = f"{_who(withdrawn[-1].actor, viewer)} withdrew the request for your review"
        return Move("left", _when(withdrawn[-1].at, floor, now), from_lane, None, "github", words, words)
    if "followed" in json.loads(before["reasons"] or "[]") and not still_followed:
        return Move("left", now, from_lane, None, "you", "you stopped watching it", "you stopped watching it")
    return Move("left", now, from_lane, None)


def _asks_for(event: Event, viewer: str, *, via_team: bool) -> bool:
    """Whether a review request, or its withdrawal, is for you: by name, or through a team you are on."""
    kind = event.extra.get("reviewer_kind")
    if kind == "user":
        return (event.extra.get("reviewer") or "").lower() == viewer.lower()
    return kind == "team" and via_team


def _who_did(actor: str | None, events: list[Event], viewer: str) -> tuple[str, str, str]:
    """What one person did among `events`, in words, and in words a masked row may show; and when they began."""
    theirs = [event for event in events if (event.actor or "").lower() == (actor or "").lower()]
    if not theirs:
        return "", "", ""
    who = _who(actor, viewer)
    return f"{who} {_acts(theirs, viewer, masked=False)}", f"{who} {_acts(theirs, viewer, masked=True)}", theirs[0].at


def _acts(events: list[Event], viewer: str, *, masked: bool) -> str:
    """What someone did, in a few words: "pushed 3 commits and commented". The first three things they did."""
    commits = sum(1 for event in events if event.kind == "commit")
    phrases: list[str] = []
    for event in events:
        phrase = _act(event, viewer, commits, masked)
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return _and(phrases[:3]) or "acted on it"


def _act(event: Event, viewer: str, commits: int, masked: bool) -> str | None:
    if event.kind == "commit":
        return "pushed a commit" if commits == 1 else f"pushed {commits} commits"
    if event.kind == "review":
        return REVIEW_ACTS.get(event.state or "")
    if event.kind in ("review_requested", "review_request_removed"):
        reviewer = event.extra.get("reviewer") or ""
        team = event.extra.get("reviewer_kind") == "team"
        mine = not team and reviewer.lower() == viewer.lower()
        if not reviewer:
            return "asked for a review" if event.kind == "review_requested" else "withdrew a review request"
        if event.kind == "review_requested":
            return "asked for your review" if mine else f"asked {reviewer if team else '@' + reviewer} for a review"
        return "withdrew the request for your review" if mine else f"withdrew the review request for {reviewer if team else '@' + reviewer}"
    if event.kind in ("labeled", "unlabeled"):
        verb = "added" if event.kind == "labeled" else "removed"
        label = event.extra.get("label")
        return f"{verb} a label" if masked or not label else f"{verb} the label “{label}”"
    return PLAIN_ACTS.get(event.kind)


def _who(actor: str | None, viewer: str) -> str:
    """A person as the dialog names them: "you", "@alice", or a commit's author by name where GitHub has no login."""
    if not actor:
        return "someone"
    if actor.lower() == viewer.lower():
        return "you"
    return f"@{actor}" if LOGIN.fullmatch(actor) else actor


def _and(phrases: list[str]) -> str:
    if len(phrases) <= 1:
        return "".join(phrases)
    return f"{', '.join(phrases[:-1])} and {phrases[-1]}"


def _plain(timestamp: str | None) -> str | None:
    """A time as History writes them, in UTC to the second, from any ISO 8601 form."""
    if not timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _is_news(at: str | None, floor: str | None) -> bool:
    return bool(at) and (floor is None or at > floor)


def _when(candidate: str | None, floor: str | None, now: str) -> str:
    """When something happened: `candidate`, if that is news since `floor` and not in the future, else now. A cause
    older than what was seen already cannot be what moved it, so the move is dated when it was noticed instead."""
    at = _plain(candidate)
    return at if at and _is_news(at, floor) and at <= now else now


def _get_meta(history: sqlite3.Connection, key: str) -> str | None:
    row = history.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _set_meta(history: sqlite3.Connection, key: str, value: str) -> None:
    history.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# ------------------------------------------------------------------- showing

# The lanes History counts: all of them. A snooze is looked past, and leaves a row in its lane anyway.
COUNTED_LANES = LANES
# The ways a pull request can end a day off your list, as History shows them, and the moves that take it there.
ENDINGS = {"merged": "merged", "closed": "closed", "dropped": "left"}
ENDING_TITLES = {"merged": "Merged", "closed": "Closed", "dropped": "Dropped"}
ENDING_WORDS = {"merged": "merged", "closed": "closed", "dropped": "dropped from your list"}


@dataclass(frozen=True)
class MoveView:
    at: str                                  # in UTC, for the page's <time>
    time: str                                # local time of day: "2:12 PM"
    what: tuple[tuple[str, bool], ...]       # what happened, in pieces, each in bold or not
    then: str                                # who did what, or where that left it
    reading: str | None                      # Claude's reading, when that moved it
    reading_masked: bool = False             # there is a reading, but the row is masked


@dataclass(frozen=True)
class PrDay:
    """One pull request on one day, with what happened to it that day."""

    id: str
    ref: str
    title: str
    hidden: bool
    href: str | None
    in_list: bool                            # on your list now: its link shows it there
    marker: str                              # where the day left it: a lane, or merged, closed or left
    marker_title: str
    moves: tuple[MoveView, ...]


@dataclass(frozen=True)
class Chip:
    """One count at the head of a day. Its link shows only the pull requests it counts, or, when those are what is
    shown, everything again."""

    key: str                                 # a lane, or merged, closed or dropped; "" for everything
    title: str                               # "Your turn"
    end: int                                 # for a lane, how many stood in it as the day ended, or stand there now;
                                             # otherwise, how many pull requests the day ended that way
    href: str
    on: bool                                 # what is shown is only these
    words: str                               # the count in words, for the pointer
    start: int | None = None                 # for a lane, how many stood in it as the day began, if History knows

    @property
    def changed(self) -> bool:
        return self.start is not None and self.start != self.end


@dataclass(frozen=True)
class Group:
    title: str | None                        # what the pull requests under it have in common, if it needs saying
    prs: tuple[PrDay, ...]


@dataclass(frozen=True)
class DayLink:
    href: str
    title: str                               # "Yesterday, Monday, December 14"


@dataclass(frozen=True)
class HistoryView:
    began: str | None                        # the day History first looked, in words; None before it has
    key: str = ""                            # the day shown, YYYY-MM-DD
    title: str = ""                          # "Today, Monday, December 14"
    today: bool = False                      # the day is not over, so its counts are as things stand now
    everything: Chip | None = None           # every pull request that moved that day
    lanes: tuple[Chip, ...] = ()
    endings: tuple[Chip, ...] = ()
    groups: tuple[Group, ...] = ()
    empty: str | None = None                 # what to say when nothing is shown
    earlier: DayLink | None = None           # the last day before it that anything moved
    later: DayLink | None = None             # the next day after it that anything moved, or today
    error: str | None = None                 # why the last look failed
    ended: str | None = None                 # the count chosen, whose pull requests alone are shown
    q: str = ""                              # what is searched for: only the pull requests that match are shown
    spent: str | None = None                 # Claude's readings that day and what they cost, in words; None if none


def build_history(
    config: Config,
    listed: set[str],
    *,
    show_sensitive: bool = False,
    now: datetime | None = None,
    day: date | None = None,
    ended: str | None = None,
    q: str = "",
    zone: tzinfo | None = None,
    error: str | None = None,
) -> HistoryView:
    """What the History dialog shows: one day, today unless `day` says otherwise. At its head, how many pull requests
    stood in each lane as the day began and as it ended, and how many the day ended merged, closed, or dropped from
    your list. Under that, each pull request that moved that day, the latest to move first, with what happened to it
    in order.

    `ended` shows only the pull requests that ended the day one way: in a lane, with those that left that lane
    during the day under them; or merged, closed or dropped. `q` shows only those whose entry has every word of it,
    as the list's search does, and stays as you go from day to day. Neither changes the counts, which are the day's.
    `listed` holds the IDs of the pull requests on your list now. `zone` is the time zone days are counted in: this
    machine's own, unless a test says otherwise.
    """
    now = now or datetime.now(timezone.utc)
    today = _local(now, zone).date()
    path = config.history_db_path
    if not path.exists():
        return HistoryView(None, error=error)
    history = connect(path)
    try:
        began_at = _get_meta(history, "began_at")
        rows = history.execute(
            "SELECT m.*, s.repo, s.number, s.title, s.url, s.is_sensitive FROM moves m JOIN seen s USING (pr_id) "
            "ORDER BY m.at, m.id"
        ).fetchall()
        seen = {row["pr_id"]: row for row in history.execute("SELECT pr_id, state, lane FROM seen")}
    finally:
        history.close()
    if not began_at:
        return HistoryView(None, error=error)

    began = _local(_parse(began_at), zone).date()
    days = sorted({_local(_parse(row["at"]), zone).date() for row in rows})
    # A move can be dated before History began, by what caused it: the request for a review that brought a pull
    # request onto your list, say. Its day can be shown, though History knows nothing else about it.
    day = min(max(day or today, min(days[0], began) if days else began), today)
    if ended not in (*COUNTED_LANES, *ENDINGS):
        ended = None
    start = _utc_text(_midnight(day, zone))
    end = _utc_text(_midnight(day + timedelta(days=1), zone))     # for today, after every move there is

    by_pr: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        by_pr.setdefault(row["pr_id"], []).append(row)

    def standing(pr_id: str, moment: str) -> str | None:
        """Where a pull request stood at `moment`: a lane, how it left your list, or None if it was not on it."""
        moves = by_pr.get(pr_id, ())
        before = [move for move in moves if move["at"] < moment]
        if before:
            return _after(before[-1])
        if moves:
            return _before(moves[0])
        row = seen[pr_id]
        return row["lane"] if row["state"] == "listed" else None

    def tally(moment: str) -> dict[str, int]:
        counts = dict.fromkeys(COUNTED_LANES, 0)
        for pr_id in seen:
            place = standing(pr_id, moment)
            if place in counts:
                counts[place] += 1
        return counts

    moved: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        if start <= row["at"] < end:
            moved.setdefault(row["pr_id"], []).append(row)
    order = sorted(moved, key=lambda pr_id: moved[pr_id][-1]["at"], reverse=True)
    began_with = {pr_id: standing(pr_id, start) for pr_id in order}
    ended_with = {pr_id: standing(pr_id, end) for pr_id in order}
    shown = {pr_id: _pr_day(moved[pr_id], listed, show_sensitive, zone) for pr_id in order}
    q = " ".join(q.split())
    found = [pr_id for pr_id in order if _matches(shown[pr_id], q)]

    is_today = day == today
    when = "today" if is_today else "that day"
    spent = _spent(path, start, end)

    def href(on_day: date, only: str | None) -> str:
        pairs = (("day", "" if on_day == today else on_day.isoformat()), ("ended", only), ("q", q))
        query = {key: value for key, value in pairs if value}
        return f"/history?{urlencode(query)}" if query else "/history"

    def chip(key: str, title: str, count: int, words: str, start_count: int | None = None) -> Chip:
        on = (ended or "") == key
        return Chip(key, title, count, href(day, None if on or not key else key), on, words, start_count)

    # Where things stood as the day began is unknown for the day History began, and any before it.
    at_start = tally(start) if day > began else None
    at_end = tally(end)
    lanes = []
    for lane in COUNTED_LANES:
        title = LANE_TITLES[lane]
        then = f"{at_start[lane]} as the day began, " if at_start else ""
        words = f"{title}: {then}{at_end[lane]} {'now' if is_today else 'as it ended'}"
        lanes.append(chip(lane, title, at_end[lane], words, at_start[lane] if at_start else None))
    endings = []
    for key, title in ENDING_TITLES.items():
        count = sum(1 for pr_id in order if ended_with[pr_id] == key)
        endings.append(chip(key, title, count, f"{count} {ENDING_WORDS[key]} {when}"))
    everything = chip("", "Everything", len(order), f"{len(order)} moved {when}")

    if ended is None:
        groups = [Group(None, tuple(shown[pr_id] for pr_id in found))]
        empty = f"Nothing has moved {when}." if is_today else f"Nothing moved {when}."
    elif ended in ENDINGS:
        # Headed with what it shows, as a lane's are: "Merged today".
        words = ENDING_WORDS[ended]
        groups = [Group(f"{words[0].upper()}{words[1:]} {when}", tuple(shown[pr_id] for pr_id in found if ended_with[pr_id] == ended))]
        empty = f"Nothing was {words} {when}."
    else:
        title = LANE_TITLES[ended]
        groups = [
            Group(f"In {title} now" if is_today else f"Ended the day in {title}",
                  tuple(shown[pr_id] for pr_id in found if ended_with[pr_id] == ended)),
            Group(f"Left {title} {when}",
                  tuple(shown[pr_id] for pr_id in found if began_with[pr_id] == ended and ended_with[pr_id] != ended)),
        ]
        empty = f"Nothing moved into or out of {title} {when}."
    groups = [group for group in groups if group.prs]
    if q and order:
        empty = f"Nothing {'here ' if ended else ''}{'today' if is_today else 'that day'} matches “{q}”."

    earlier = [other for other in days if other < day]
    later = [other for other in days if day < other <= today] or ([today] if day < today else [])
    return HistoryView(
        began=_day_title(began, today, plain=True),
        key=day.isoformat(),
        title=_day_title(day, today),
        today=is_today,
        everything=everything,
        lanes=tuple(lanes),
        endings=tuple(endings),
        groups=tuple(groups),
        empty=None if groups else empty,
        earlier=DayLink(href(earlier[-1], ended), _day_title(earlier[-1], today)) if earlier else None,
        later=DayLink(href(later[0], ended), _day_title(later[0], today)) if later else None,
        error=error,
        ended=ended,
        q=q,
        spent=spent,
    )


def _spent(path: Path, start: str, end: str) -> str | None:
    """How many times Claude was asked to read a pull request between `start` and `end`, and what Claude Code said
    that cost, in words: "23 readings by Claude, for $0.14. 2 failed." None if there were none."""
    history = connect(path)
    try:
        count, failed, cost = history.execute(
            "SELECT COUNT(*), COALESCE(SUM(1 - ok), 0), SUM(cost_usd) FROM readings WHERE at >= ? AND at < ?",
            (start, end),
        ).fetchone()
    finally:
        history.close()
    if not count:
        return None
    words = f"{count} reading{'' if count == 1 else 's'} by Claude"
    if cost is not None:
        words += f", for {'under $0.01' if 0 < cost < 0.01 else f'${cost:.2f}'}"
    return f"{words}. {failed} failed." if failed else f"{words}."


def _matches(pr: PrDay, q: str) -> bool:
    """Whether a pull request's entry has every word of `q`, in what it shows: its title, repository and number, and
    what happened to it, who did it included. A masked one is searched as it is shown, so a search gives nothing away."""
    if not q:
        return True
    words = [pr.title, pr.ref, *("".join(text for text, _ in move.what) + " " + move.then for move in pr.moves)]
    haystack = " ".join(words).lower()
    return all(word in haystack for word in q.lower().split())


def _after(move: sqlite3.Row) -> str | None:
    """Where a move left a pull request: a lane, or how it left your list."""
    if move["kind"] in ("moved", "joined", "reopened"):
        return move["to_lane"]
    return "dropped" if move["kind"] == "left" else move["kind"]


def _before(move: sqlite3.Row) -> str | None:
    """Where a pull request stood before a move: a lane, or None if it was not on your list."""
    return None if move["kind"] in ("joined", "reopened") else move["from_lane"]


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _pr_day(moves: list[sqlite3.Row], listed: set[str], show_sensitive: bool, zone: tzinfo | None) -> PrDay:
    first = moves[0]
    pr_id = first["pr_id"]
    hidden = bool(first["is_sensitive"]) and not show_sensitive
    in_list = pr_id in listed
    if in_list:
        href = f"/pr/{pr_id}"
    elif hidden:
        href = f"/history/{pr_id}/github"       # so that the address shown for the link does not name the repository
    else:
        href = safe_url(first["url"])
    last = moves[-1]
    if last["kind"] in ("merged", "closed", "left"):
        marker = last["kind"]
        marker_title = {"merged": "Merged", "closed": "Closed", "left": "Dropped from your list"}[marker]
    else:
        marker = last["to_lane"]
        marker_title = LANE_TITLES.get(marker, marker)
    return PrDay(
        id=pr_id,
        ref=HIDDEN_REF if hidden else f"{first['repo']}#{first['number']}",
        title=HIDDEN_TITLE if hidden else first["title"],
        hidden=hidden,
        href=href,
        in_list=in_list,
        marker=marker,
        marker_title=marker_title,
        moves=tuple(_move_view(move, hidden, zone) for move in moves),
    )


def _move_view(row: sqlite3.Row, hidden: bool, zone: tzinfo | None) -> MoveView:
    words = row["masked_words"] if hidden else row["words"]
    before = LANE_TITLES.get(row["from_lane"] or "", "")
    after = LANE_TITLES.get(row["to_lane"] or "", "")
    kind = row["kind"]
    if kind == "moved":
        what, then = ((f"{before} → ", False), (after, True)), words
    elif kind == "joined":
        what, then = (("Joined your list in ", False), (after, True)), words
    elif kind == "reopened":
        what, then = (("Reopened", True), (f" {words}" if words else "", False)), f"back on your list in {after}"
    elif kind in ("merged", "closed"):
        what, then = ((kind.capitalize(), True), (f" {words}" if words else "", False)), "left your list"
    else:
        what, then = (("Left your list", True), (f" from {before}" if before else "", False)), words
    reading = row["reading"]
    at = _local(_parse(row["at"]), zone)
    return MoveView(
        at=row["at"],
        time=f"{at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}",
        what=tuple(piece for piece in what if piece[0]),
        then=then,
        reading=None if hidden else reading,
        reading_masked=bool(reading) and hidden,
    )


def _day_title(day: date, today: date, *, plain: bool = False) -> str:
    """A day as the dialog heads it: "Today, Monday, December 14", "Friday, December 11", with the year if it is
    not this one. `plain` leaves out today and yesterday."""
    words = f"{day:%A}, {day:%B} {day.day}" + (f", {day.year}" if day.year != today.year else "")
    if plain:
        return words
    if day == today:
        return f"Today, {words}"
    if day == today - timedelta(days=1):
        return f"Yesterday, {words}"
    return words


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def _local(moment: datetime, zone: tzinfo | None) -> datetime:
    return moment.astimezone(zone) if zone else moment.astimezone()


def _midnight(day: date, zone: tzinfo | None) -> datetime:
    """The start of a day where you are. Without a zone, this machine's own, with its daylight saving time that day."""
    return datetime.combine(day, time(), tzinfo=zone) if zone else datetime.combine(day, time()).astimezone()


def seen_url(config: Config, pr_id: str) -> str | None:
    """A pull request's address on GitHub, as History last saw it, or None for one it has not seen."""
    if not config.history_db_path.exists():
        return None
    history = connect(config.history_db_path)
    try:
        row = history.execute("SELECT url FROM seen WHERE pr_id = ?", (pr_id,)).fetchone()
    finally:
        history.close()
    return row["url"] if row else None


def listed_ids(cache: sqlite3.Connection) -> set[str]:
    """The pull requests on your list now, as far as the cache says."""
    return {row[0] for row in cache.execute("SELECT id FROM pull_requests WHERE tracked = 1 AND state = 'OPEN'")}
