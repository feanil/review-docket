"""Work out where each pull request stands in the review cycle, from rules alone.

Every tracked pull request lands in one lane:

    your_turn    someone is waiting on you
    ready        approved and passing; it only needs merging
    their_turn   you are waiting on the author or on reviewers
    blocked      waiting on someone outside the author-reviewer exchange
    not_started  review has not begun
    stalled      nobody has touched it in a while, whatever it was waiting on

A pull request you snoozed stays in its lane, set aside until someone next acts on it or the snooze runs out.

The rules read GitHub's record of who did what, and when. They cannot read
meaning: a comment that says "still working on this" looks the same as one that
says "ready for another look". Each status carries a confidence, and the cases
marked low are the ones worth a closer reading.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from .config import StatusConfig

LANES = ("your_turn", "ready", "their_turn", "blocked", "not_started", "stalled")
LANE_TITLES = {
    "your_turn": "Your turn",
    "ready": "Ready to merge",
    "their_turn": "Their turn",
    "blocked": "Blocked",
    "not_started": "Not started",
    "stalled": "Stalled",
}
LANE_HINTS = {
    "your_turn": "Someone is waiting on you.",
    "ready": "Approved and passing. It only needs merging.",
    "their_turn": "You are waiting on the author or on reviewers.",
    "blocked": "Waiting on someone outside the review exchange.",
    "not_started": "Review has not begun.",
    "stalled": "Nothing has happened on it in a while.",
}
BEFORE_THAT = " Before that: "     # joins "Quiet for 3 weeks." to what a stalled pull request was waiting on
FAILING = {"FAILURE", "ERROR"}
TALK = ("comment", "review")


@dataclass(frozen=True)
class Event:
    kind: str
    actor: str | None
    is_bot: bool
    at: str
    state: str | None = None
    body: str | None = None
    url: str | None = None
    extra: Mapping = field(default_factory=dict)

    @property
    def who(self) -> str:
        return (self.actor or "").lower()


@dataclass(frozen=True)
class Thread:
    is_resolved: bool
    started_by: str | None
    started_by_bot: bool
    last_author: str | None
    last_comment_at: str | None


@dataclass(frozen=True)
class Review:
    state: str
    submitted_at: str | None
    is_bot: bool = False


@dataclass(frozen=True)
class PrFacts:
    """Everything the rules look at for one pull request."""

    row: Mapping
    events: tuple[Event, ...] = ()
    threads: tuple[Thread, ...] = ()
    reviews: Mapping[str, Review] = field(default_factory=dict)   # by lowercased login
    requests: tuple[tuple[str, str], ...] = ()                    # (reviewer, 'user' or 'team')
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class Evidence:
    text: str
    url: str | None = None


@dataclass(frozen=True)
class Status:
    lane: str
    role: str                         # 'reviewer', 'author', or 'watching'
    reason: str
    confidence: str = "high"          # 'high', 'medium', or 'low'
    waiting_on: tuple[str, ...] = ()  # 'you', or the logins and teams being waited on
    since: str | None = None          # when this state began
    last_activity_at: str | None = None
    evidence: tuple[Evidence, ...] = ()
    notes: tuple[str, ...] = ()
    was: str | None = None            # for a stalled or overridden status, the lane the rules chose
    overridden: bool = False
    # For an overridden status: the lane it goes back to without your choice, which may be the one you chose.
    # Unlike `was`, it is set when the two are the same.
    rules_lane: str | None = None
    stalled_at: str | None = None     # for one stalled by time: when it had been quiet long enough
    snoozed: bool = False             # you set it aside: it stays in its lane, at the foot of it
    firm: bool = False                # rests on a plain fact, which no reading of the conversation can change
    read: str | None = None           # how Claude's reading changed it: 'moved', 'settled' or 'noted'
    rules_reason: str | None = None   # what the rules alone said, when Claude's reading replaced it
    # For a status that rests on a guess about meaning (someone mentioned you, so perhaps they
    # want something): where the pull request would stand if that guess turned out wrong.
    otherwise: Status | None = None
    # For a blocked pull request: who or what it is blocked on, as short names to scan for.
    blockers: tuple[str, ...] = ()


def role_of(row: Mapping) -> str:
    if row["viewer_is_author"]:
        return "author"
    reasons = set(json.loads(row["tracked_because"] or "[]"))
    if row["viewer_request"] or row["viewer_review_state"] or reasons & {"review_requested", "engaged"}:
        return "reviewer"
    return "watching"


def stepped_back(facts: PrFacts, viewer: str, at: str | None) -> bool:
    """Whether you still watch, and do not review, a pull request you took yourself off the reviewers of at `at`,
    with Watch instead of reviewing. That holds until someone asks for your review again, or you review it after
    all."""
    if not at:
        return False
    row = facts.row
    if (row["viewer_review_at"] or "") > at:
        return False
    return not any(
        e.kind == "review_requested" and e.at > at
        and _is_request_for(e, viewer.lower(), via_team=row["viewer_request"] == "team")
        for e in facts.events
    )


# ---------------------------------------------------------------- loading


def load_facts(conn: sqlite3.Connection) -> dict[str, PrFacts]:
    """Load the facts for every tracked, open pull request."""
    rows = conn.execute("SELECT * FROM pull_requests WHERE tracked = 1 AND state = 'OPEN'").fetchall()
    wanted = {row["id"] for row in rows}

    events: dict[str, list[Event]] = {}
    for row in conn.execute("SELECT * FROM pr_events ORDER BY created_at, id"):
        if row["pr_id"] in wanted:
            events.setdefault(row["pr_id"], []).append(
                Event(
                    kind=row["kind"],
                    actor=row["actor"],
                    is_bot=bool(row["actor_is_bot"]),
                    at=row["created_at"],
                    state=row["state"],
                    body=row["body"],
                    url=row["url"],
                    extra=json.loads(row["extra"]) if row["extra"] else {},
                )
            )
    threads: dict[str, list[Thread]] = {}
    for row in conn.execute("SELECT * FROM pr_threads"):
        if row["pr_id"] in wanted:
            threads.setdefault(row["pr_id"], []).append(
                Thread(
                    is_resolved=bool(row["is_resolved"]),
                    started_by=row["started_by"],
                    started_by_bot=bool(row["started_by_bot"]),
                    last_author=row["last_author"],
                    last_comment_at=row["last_comment_at"],
                )
            )
    reviews: dict[str, dict[str, Review]] = {}
    for row in conn.execute("SELECT * FROM pr_reviews"):
        reviews.setdefault(row["pr_id"], {})[row["author"].lower()] = Review(
            state=row["state"], submitted_at=row["submitted_at"], is_bot=bool(row["is_bot"])
        )
    requests: dict[str, list[tuple[str, str]]] = {}
    for row in conn.execute("SELECT pr_id, reviewer, kind FROM pr_review_requests ORDER BY reviewer"):
        requests.setdefault(row["pr_id"], []).append((row["reviewer"], row["kind"]))
    labels: dict[str, list[str]] = {}
    for row in conn.execute("SELECT pr_id, name FROM pr_labels ORDER BY name"):
        labels.setdefault(row["pr_id"], []).append(row["name"])

    return {
        row["id"]: PrFacts(
            row=row,
            events=tuple(events.get(row["id"], ())),
            threads=tuple(threads.get(row["id"], ())),
            reviews=reviews.get(row["id"], {}),
            requests=tuple(requests.get(row["id"], ())),
            labels=tuple(labels.get(row["id"], ())),
        )
        for row in rows
    }


def compute_all(
    conn: sqlite3.Connection, viewer: str, settings: StatusConfig, now: datetime | None = None
) -> dict[str, Status]:
    now = now or datetime.now(timezone.utc)
    return {
        pr_id: compute_status(facts, viewer, settings, now)
        for pr_id, facts in load_facts(conn).items()
    }


# ------------------------------------------------------------------ rules


def compute_status(
    facts: PrFacts, viewer: str, settings: StatusConfig, now: datetime, *, stall: bool = True,
    stepped_back_at: str | None = None,
) -> Status:
    """Where the rules put a pull request. `stall=False` keeps it out of Stalled however quiet it is, as a pin does.
    `stepped_back_at` is when you took yourself off its reviewers here, to watch it instead (see stepped_back)."""
    context = _Context(facts, viewer, settings, now, stepped_back_at=stepped_back_at)
    status = _author_status(context) if context.role == "author" else _reviewer_status(context)
    status = replace(status, role=context.role, last_activity_at=context.last_activity)
    if status.otherwise is not None:
        status = replace(
            status, otherwise=replace(status.otherwise, role=context.role, last_activity_at=context.last_activity)
        )

    label = next(
        (
            name
            for name in facts.labels
            if any(fnmatch.fnmatchcase(name.lower(), pattern.lower()) for pattern in settings.blocked_labels)
        ),
        None,
    )
    if label and status.lane != "blocked":
        status = replace(
            status,
            lane="blocked",
            was=status.lane,
            confidence="medium",
            reason=f"Labeled “{label}”. Otherwise: {_lower_first(status.reason)}",
            blockers=(f"the “{label}” label",),
        )

    return went_quiet(status, context.last_activity, now, settings) if stall else status


def went_quiet(status: Status, quiet_since: str | None, now: datetime, settings: StatusConfig) -> Status:
    """`status`, moved to Stalled if nothing has happened since `quiet_since` for `stalled_after_days`. Any lane
    stalls, Not started too: whatever a pull request was waiting on, nobody has done anything about it."""
    if status.lane == "stalled" or not quiet_since:
        return status
    stalled_at = _parse(quiet_since) + timedelta(days=settings.stalled_after_days)
    if stalled_at >= now:
        return status
    return replace(
        status,
        lane="stalled",
        was=status.was or status.lane,
        overridden=False,
        reason=f"Quiet for {_span(quiet_since, now)}.{BEFORE_THAT}{_lower_first(status.reason)}",
        stalled_at=stalled_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def apply_override(status: Status, lane: str | None, set_at: str | None, now: datetime) -> Status:
    """Apply a lane the user chose by hand. It holds until the pull request sees new activity. Its words name the
    lane the rules would put it in, where that is another."""
    if not lane or lane not in LANES or not set_at:
        return status
    if status.last_activity_at and status.last_activity_at > set_at:
        return status
    elsewhere = f" from {LANE_TITLES[status.lane]}" if status.lane != lane else ""
    words = (
        f"You moved this here{elsewhere} {_span(set_at, now)} ago. "
        f"{'Claude reads it as' if status.read else 'The rules say'}: {_lower_first(status.reason)}"
    )
    return replace(
        status,
        lane=lane,
        was=status.lane if status.lane != lane else status.was,
        overridden=True,
        rules_lane=status.lane,
        reason=words,
    )


def apply_snooze(status: Status, snoozed_at: str | None, now: datetime, snooze_days: int = 7) -> Status:
    """Mark a pull request you snoozed. It stays in its lane, set aside at the foot of it, until someone next acts on
    it, or until `snooze_days` have passed (0 for no limit). What you snooze is often something only you can move, so
    nobody else acting on it cannot be the only way back."""
    if not snoozed_at:
        return status
    if status.last_activity_at and status.last_activity_at > snoozed_at:
        return status
    if snooze_days:
        left = (_parse(snoozed_at) + timedelta(days=snooze_days) - now).total_seconds()
        if left <= 0:
            # It ran its course with nobody acting. Back it comes, and the row says why.
            return replace(status, notes=(*status.notes, "snooze ended"))
        words = f"Snoozed {_span(snoozed_at, now)} ago. It wakes in {_time_left(left)}, or sooner if someone acts on it."
    else:
        words = f"Snoozed {_span(snoozed_at, now)} ago, until someone next acts on it."
    return replace(status, snoozed=True, reason=f"{words}{BEFORE_THAT}{_lower_first(status.reason)}")


HANDLE = re.compile(r"(?<![\w/@])@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9._-]+)?")


def blockers_in(waiting_on: str, *, names_only: bool = False) -> tuple[str, ...]:
    """Pick out who Claude says a pull request is waiting on, as names to scan for.

    Claude answers in a phrase ("@alice and @bob, then the author"). The people in it
    are what the eye looks for; when it names nobody ("the 4.2 release"), the phrase
    itself is the blocker. `names_only` drops such a phrase, for a masked pull request.
    """
    handles = tuple(dict.fromkeys(HANDLE.findall(waiting_on or "")))
    if handles:
        return handles
    phrase = " ".join((waiting_on or "").split())
    return (phrase,) if phrase and not names_only else ()


def lane_for_move(next_move: str, role: str) -> str | None:
    """The lane that matches who Claude says has the next move, seen from the viewer's side."""
    if next_move == "you":
        return "your_turn"
    if next_move == "author":
        return "your_turn" if role == "author" else "their_turn"
    if next_move == "reviewers":
        # Waiting on other reviewers holds up yours; for an author, or someone who only watches, it is their turn.
        return "blocked" if role == "reviewer" else "their_turn"
    if next_move == "outside":
        return "blocked"
    return None


CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def apply_verdict(status: Status, verdict, *, hide_words: bool = False) -> Status:
    """Correct a status with Claude's reading of the conversation, where that is safe.

    The rules know who did what and when. The reading knows what was meant. A
    confident reading wins, within these limits:

    - Taking something out of Your turn, or out of Ready to merge, hides it from you.
      That costs more than showing you something that turns out not to need you, so
      the reading must be at least as sure as the rules were, and fully sure to
      disturb an approval (see out_of_ready).
    - It cannot undo what the rules know as fact: a review you started and never
      submitted, failing checks on your own pull request, a label that says blocked.
    - It never starts a review for you. A pull request you have not begun stays in
      Not started unless it is blocked on something outside the review.
    - A stalled pull request comes back only if it is blocked, or if it is waiting on
      you and the reading is at least as sure of that as the rules were of where it
      stood. Quiet but waiting on you is the one kind of stalled that should not stay
      out of sight. Otherwise the reading only explains what it has been waiting on.
    - A reading that puts it where the rules did changes nothing, unless it waits on
      other people entirely. Then the row names them, in the reading's words, and keeps
      the rules' lane.

    `verdict` is an ai.Verdict. `hide_words` keeps Claude's own sentence off the page,
    for a sensitive pull request whose names are masked.
    """
    if verdict is None or status.firm or verdict.confidence == "low":
        return status
    target = lane_for_move(verdict.next_move, status.role)
    if target is None:
        return status
    words = (
        "Claude read the conversation and placed this here. Its reasons are hidden while masked."
        if hide_words
        else verdict.reason
    )
    sure = CONFIDENCE_RANK[verdict.confidence]

    def moved(to: str = target, base: Status = status) -> Status:
        """`base` moved to the lane `to` on the reading's word. The rules' own lane and words are `status`'s."""
        waiting_on = ("you",) if to == "your_turn" else ((verdict.waiting_on,) if verdict.waiting_on else base.waiting_on)
        return replace(
            base, lane=to, was=status.was or status.lane, reason=words, waiting_on=waiting_on,
            confidence=verdict.confidence, read="moved", rules_reason=status.reason,
            blockers=blockers_in(verdict.waiting_on, names_only=hide_words) if to == "blocked" else (),
        )

    def noted(**changes) -> Status:
        return replace(status, reason=words, read="noted", rules_reason=status.reason, **changes)

    lane = status.lane
    if status.otherwise is not None and target != lane and sure >= CONFIDENCE_RANK[status.confidence]:
        # The rules guessed from a mention, and Claude read the mention as asking nothing of you.
        # Fall back on what the rules know for certain, not on Claude's own choice of lane, unless the reading
        # is one that would move the pull request out of where the rules fall back to.
        fallback = status.otherwise
        out = out_of_ready(verdict) if fallback.lane == "ready" else None
        if out:
            return replace(moved(out, base=fallback), otherwise=None)
        return replace(fallback, read="moved", rules_reason=status.reason, was=status.lane, otherwise=None)
    if lane == "not_started":
        if verdict.next_move == "outside":
            return moved()
        if verdict.next_move == "author" and status.role != "author":
            # The author says it is not ready. It stays unstarted, but the row says so.
            return noted(notes=(*status.notes, "not ready yet"))
        return status
    if lane == "stalled":
        if verdict.next_move == "outside":
            return moved()
        quiet = status.reason.split(BEFORE_THAT)[0]      # "Quiet for 5 weeks."
        if target == "your_turn" and sure >= CONFIDENCE_RANK[status.confidence]:
            # Waiting on a review you never began, it goes back to Not started: Claude never starts one for you.
            return replace(
                status, lane="not_started" if status.was == "not_started" else "your_turn", was="stalled",
                reason=f"{quiet} {words}", waiting_on=("you",), confidence=verdict.confidence, read="moved",
                rules_reason=status.reason, stalled_at=None,
            )
        # Still quiet, so still stalled. But Claude can say what it has been waiting on all this time.
        return replace(status, reason=f"{quiet} {words}", was=target, read="noted", rules_reason=status.reason)
    if lane == "blocked":
        return status
    if target == lane:
        if status.confidence == "low":
            return replace(status, reason=words, confidence=verdict.confidence, read="settled", rules_reason=status.reason)
        named = _people(HANDLE.findall(verdict.waiting_on or ""))
        if named and "you" not in status.waiting_on and not named & _people(status.waiting_on):
            # The same lane, but waiting on someone else: the author's turn and the reviewers' share Their turn
            # when you only watch. Naming who is up hides nothing from you, so the reading needs no more surety.
            if hide_words:
                names = _names([name.lstrip("@") for name in blockers_in(verdict.waiting_on, names_only=True)])
                words = f"Claude reads it as waiting on {names}. Its reasons are hidden while masked."
            return replace(
                status, reason=words, waiting_on=(verdict.waiting_on,), read="noted", rules_reason=status.reason,
            )
        return status
    if lane == "ready":
        out = out_of_ready(verdict)
        return moved(out) if out else status
    if lane == "your_turn" and sure < CONFIDENCE_RANK[status.confidence]:
        return status
    return moved()


def out_of_ready(verdict) -> str | None:
    """Where a reading moves an approved, passing pull request out of Ready to merge, if anywhere.

    One approval is enough, so the reading has to be fully sure of a reason not to merge:
    that someone said to wait for another reviewer or for something outside the review
    (Blocked, whoever you are on it), or that someone asked you something (Your turn).
    Claude's "author" answer stays in Ready, since merging is the author's move, and
    what else keeps the author busy, failing checks or a request for changes, the
    rules see for themselves.
    """
    if verdict.confidence != "high":
        return None
    if verdict.next_move in ("reviewers", "outside"):
        return "blocked"
    if verdict.next_move == "you":
        return "your_turn"
    return None


def apply_session(
    status: Status,
    kind: str | None,
    sentence: str | None,
    touched_at: str | None,
    settings: StatusConfig,
    now: datetime,
    began_at: str | None = None,
) -> Status:
    """Count a Claude review in hand as a review begun, whatever GitHub has seen so far.

    `kind` and `sentence` describe the pull request's Claude session, `touched_at` is
    when anything last happened in it, and `began_at` when you asked for it. A session
    nobody has touched for as long as it takes a pull request to stall no longer counts.
    Like a review begun on GitHub, it does not restart the wait. With no `sentence`,
    the row keeps the rules' own words for where it stands.
    """
    if kind is None or kind in ("failed", "stopped") or status.lane not in ("not_started", "stalled"):
        return status
    if not touched_at or now - _parse(touched_at) > timedelta(days=settings.stalled_after_days):
        return status
    return replace(
        status,
        lane="your_turn",
        was=status.was or status.lane,
        reason=sentence or status.reason,
        since=wait_despite_review(status, began_at or touched_at),
        waiting_on=("you",),
        confidence="high",
        stalled_at=None,
    )


class _Context:
    """The facts, pre-sorted into the shapes the rules ask about."""

    def __init__(
        self, facts: PrFacts, viewer: str, settings: StatusConfig, now: datetime, *, stepped_back_at: str | None = None
    ) -> None:
        self.facts = facts
        self.row = facts.row
        self.now = now
        self.settings = settings
        self.viewer = viewer
        self.me = viewer.lower()
        self.author = (facts.row["author"] or "").lower()
        self.role = role_of(facts.row)
        extra_bots = {name.lower() for name in settings.bots}
        self.events = tuple(
            event for event in facts.events if not (event.is_bot or event.who in extra_bots)
        )
        if self.role == "reviewer" and stepped_back(facts, viewer, stepped_back_at):
            # You watch it instead. Until a sync brings word from GitHub, the cache still has your review asked of
            # you, so the rules look past that request, and past any made of you before you stepped back.
            self.role = "watching"
            self.row = {**dict(facts.row), "viewer_request": None}
            self.events = tuple(
                event for event in self.events
                if not (
                    event.kind == "review_requested" and event.at <= stepped_back_at
                    and _is_request_for(event, self.me, via_team=False)
                )
            )
        self.talk = tuple(e for e in self.events if e.kind in TALK and e.state != "PENDING")
        self.url = facts.row["url"]
        self.ci_failing = facts.row["ci_state"] in FAILING
        self.conflicts = facts.row["mergeable"] == "CONFLICTING"
        self.reviews = {
            login: review
            for login, review in facts.reviews.items()
            if not review.is_bot and login not in extra_bots
        }
        moves = [
            e.at
            for e in self.events
            if e.kind in (*TALK, "commit", "force_pushed", "review_requested", "ready_for_review")
            and e.state != "PENDING"
        ]
        self.last_activity = max(moves) if moves else facts.row["updated_at"]

    def ago(self, timestamp: str | None) -> str:
        return f"{_span(timestamp, self.now)} ago" if timestamp else "earlier"

    def after(self, timestamp: str | None) -> tuple[Event, ...]:
        if timestamp is None:
            return self.events
        return tuple(e for e in self.events if e.at > timestamp)

    def blemishes(self) -> tuple[str, ...]:
        notes = []
        if self.row["is_draft"]:
            notes.append("draft")
        if self.ci_failing:
            notes.append("checks failing")
        elif self.row["ci_state"] in ("PENDING", "EXPECTED"):
            notes.append("checks running")
        if self.conflicts:
            notes.append("merge conflicts")
        return tuple(notes)


def _reviewer_status(c: _Context) -> Status:
    """Where a pull request you review, or only watch, stands for you."""
    status = _watched_status(c) if c.role == "watching" else _reviewer_status_as_seen(c)
    pending_at = c.row["viewer_pending_at"]
    if not pending_at:
        return status
    return Status(
        "your_turn", "", f"You started a review {c.ago(pending_at)} and have not submitted it.",
        waiting_on=("you",), since=wait_despite_review(status, pending_at), notes=c.blemishes(), firm=True,
    )


def wait_despite_review(status: Status, began_at: str | None) -> str | None:
    """When the wait began for a pull request you have begun to review.

    Nobody else can see a review you have started and not submitted. Whoever was waiting
    on you is waiting still, as they have been since before you began, so the wait runs
    from then. Where nobody was waiting on you, it runs from when you began.
    """
    return status.since if "you" in status.waiting_on else began_at


def _watched_status(c: _Context) -> Status:
    """Where a pull request you only watch stands. Nothing in it waits on you, so it is their turn whenever the author
    or a reviewer has the next move: it stands as it would for its author, with the author's turn one of theirs."""
    # A request of yours that GitHub still lists is one you stepped back from, which the cache has yet to hear of.
    facts = replace(c.facts, requests=tuple(request for request in c.facts.requests if request[0].lower() != c.me))
    return _author_status(_Context(facts, c.row["author"] or "", c.settings, c.now), watched=True)


def _reviewer_status_as_seen(c: _Context) -> Status:
    """Where a pull request stands as GitHub shows it to everyone, leaving out a review you have not submitted."""
    row, facts = c.row, c.facts
    author = f"@{row['author']}" if row["author"] else "the author"
    notes = c.blemishes()

    mine = [e for e in c.talk if e.who == c.me]
    review_at = row["viewer_review_at"]
    my_last = max(filter(None, [mine[-1].at if mine else None, review_at]), default=None)

    if my_last is None:
        return _not_started_as_reviewer(c, notes)

    after = c.after(my_last)
    commits = [e for e in after if e.kind == "commit"]
    forced = [e for e in after if e.kind == "force_pushed"]
    head_moved = bool(
        my_last == review_at
        and row["viewer_review_sha"]
        and row["head_sha"]
        and row["viewer_review_sha"] != row["head_sha"]
    )
    pushed = bool(commits or forced or head_moved)
    author_talk = [e for e in after if e.kind in TALK and e.state != "PENDING" and e.who == c.author]
    other_talk = [e for e in after if e.kind in TALK and e.state != "PENDING" and e.who not in (c.me, c.author)]
    asked_again = [
        e for e in after
        if e.kind == "review_requested" and _is_request_for(e, c.me, via_team=row["viewer_request"] == "team")
    ]
    mentions = [e for e in (*author_talk, *other_talk) if _mentions(e.body, c.viewer)]
    my_open = [t for t in facts.threads if not t.is_resolved and (t.started_by or "").lower() == c.me]
    unanswered = [t for t in my_open if (t.last_author or "").lower() == c.me]
    opinion = c.reviews.get(c.me)
    what = _describe_push(commits, forced)
    if opinion and opinion.state == "CHANGES_REQUESTED" and (opinion.submitted_at or "") >= my_last:
        last_was = "you requested changes"
    elif not mine or mine[-1].kind == "review":
        last_was = "your last review"
    else:
        last_was = "your last comment"

    if row["is_draft"]:
        return Status(
            "their_turn", "", f"{author} has it in draft. You last weighed in {c.ago(my_last)}.",
            waiting_on=(row["author"] or "author",), since=my_last, notes=notes,
        )

    if opinion and opinion.state == "APPROVED" and not asked_again:
        approved = _after_my_approval(c, pushed, what, notes)
        if mentions:
            # A mention may be a question or may be a thank-you. The rules cannot tell which.
            return Status(
                "your_turn", "", f"@{mentions[-1].actor} mentioned you {c.ago(mentions[-1].at)}, after your approval.",
                confidence="medium", waiting_on=("you",), since=mentions[0].at,
                evidence=_quotes(mentions[-1:]), notes=notes, otherwise=approved,
            )
        return approved

    if asked_again:
        latest = asked_again[-1]
        detail = []
        if pushed:
            detail.append(f"pushed {what}")
        if author_talk:
            detail.append(f"replied {_times(len(author_talk))}")
        because = f", having {' and '.join(detail)}" if detail else ""
        return Status(
            "your_turn", "", f"@{latest.actor} re-requested your review {c.ago(latest.at)}{because}.",
            waiting_on=("you",), since=latest.at,
            evidence=(*_quotes(author_talk[-2:]), *_push_evidence(c, pushed, what)), notes=notes,
        )

    if author_talk:
        first = min(e.at for e in (*author_talk, *commits, *forced))
        if pushed:
            reason = (
                f"{author} pushed {what} and replied {_times(len(author_talk))} since {last_was}, "
                "without re-requesting review."
            )
        else:
            reason = f"{author} replied {_times(len(author_talk))} since {last_was}; latest {c.ago(author_talk[-1].at)}."
        return Status(
            "your_turn", "", reason, waiting_on=("you",), since=first,
            evidence=(*_quotes(author_talk[-2:]), *_push_evidence(c, pushed, what)), notes=notes,
        )

    if pushed:
        first = min((e.at for e in (*commits, *forced)), default=my_last)
        if unanswered:
            verb = "has" if len(unanswered) == 1 else "have"
            reason = (
                f"{author} pushed {what} since {last_was}, but {_threads(len(unanswered))} of yours "
                f"still {verb} no reply. They may still be working."
            )
            confidence = "low"
        else:
            reason = f"{author} pushed {what} since {last_was}, and none of your threads is waiting on a reply."
            confidence = "medium"
        return Status(
            "your_turn", "", reason, confidence=confidence, waiting_on=("you",), since=first,
            evidence=_push_evidence(c, pushed, what), notes=notes,
        )

    waiting = f"since {last_was} {c.ago(my_last)}" if my_last else "on your earlier feedback"
    theirs = Status(
        "their_turn", "", f"Waiting on {author} {waiting}.",
        waiting_on=(row["author"] or "author",), since=my_last, notes=notes,
    )
    if mentions:
        return Status(
            "your_turn", "", f"@{mentions[-1].actor} mentioned you {c.ago(mentions[-1].at)}.",
            confidence="medium", waiting_on=("you",), since=mentions[0].at,
            evidence=_quotes(mentions[-1:]), notes=notes, otherwise=theirs,
        )
    return theirs


def _not_started_as_reviewer(c: _Context, notes: tuple[str, ...]) -> Status:
    row = c.row
    engaged_earlier = "engaged" in json.loads(row["tracked_because"] or "[]")
    if engaged_earlier:
        # You took part, but so long ago that it has scrolled out of the stored history.
        return Status(
            "their_turn", "", "You commented on this earlier; nothing recent involves you.",
            confidence="low", waiting_on=(row["author"] or "author",), notes=notes,
        )
    requests = [
        e for e in c.events
        if e.kind == "review_requested" and _is_request_for(e, c.me, via_team=row["viewer_request"] == "team")
    ]
    latest = requests[-1] if requests else None
    if row["viewer_request"]:
        through = " through a team" if row["viewer_request"] == "team" else ""
        asked = f"@{latest.actor} asked for your review{through} {c.ago(latest.at)}" if latest and latest.actor else (
            f"Your review was requested{through}"
        )
        draft = " It is still a draft." if row["is_draft"] else ""
        return Status(
            "not_started", "", f"{asked}; you have not started.{draft}",
            waiting_on=("you",), since=latest.at if latest else None, notes=notes,
        )
    # Nothing of yours in it, and no request of you standing: nothing waits on you.
    return Status("not_started", "", "Nobody has asked for your review.", notes=notes)


def _after_my_approval(c: _Context, pushed: bool, what: str, notes: tuple[str, ...]) -> Status:
    row = c.row
    author = row["author"] or "author"
    approved_at = c.reviews[c.me].submitted_at
    if pushed:
        notes = (*notes, f"{what} pushed since your approval")
    objectors = sorted(login for login, review in c.reviews.items() if review.state == "CHANGES_REQUESTED" and login != c.me)
    others = tuple(name for name, _ in c.facts.requests if name.lower() != c.me)

    if objectors:
        names = _names(objectors)
        return Status(
            "their_turn", "", f"You approved, but {names} requested changes.",
            waiting_on=(author,), since=approved_at, notes=notes,
        )
    if c.ci_failing:
        return Status("their_turn", "", "You approved, but checks are failing.", waiting_on=(author,), since=approved_at, notes=notes)
    if c.conflicts:
        return Status("their_turn", "", "You approved, but it has merge conflicts.", waiting_on=(author,), since=approved_at, notes=notes)
    # One approval is enough. Review still asked of others holds it up only where GitHub needs another approval
    # before it will merge; anywhere else, only a reading of the conversation can say it waits on them.
    if row["review_decision"] == "REVIEW_REQUIRED":
        if others:
            asked = tuple(f"@{name}" if kind == "user" else name for name, kind in c.facts.requests if name.lower() != c.me)
            return Status(
                "blocked", "",
                f"You approved, but GitHub needs another approval. It is waiting on review from {_names(others, at=False)}.",
                waiting_on=others, since=approved_at, notes=notes, blockers=asked,
            )
        return Status(
            "blocked", "", "You approved, but GitHub needs another approval and no one else is asked.",
            confidence="medium", waiting_on=(author,), since=approved_at, notes=notes, blockers=("another approval",),
        )
    running = " Checks are still running." if row["ci_state"] in ("PENDING", "EXPECTED") else ""
    return Status(
        "ready", "", f"You approved {c.ago(approved_at)} and nothing stands in the way.{running}",
        waiting_on=(author,), since=approved_at, notes=notes,
    )


def _author_status(c: _Context, *, watched: bool = False) -> Status:
    """Where a pull request stands for its author, who is `c.me`: you, or, for a pull request you only watch
    (`watched`), whoever opened it. What waits on the author is your turn when it is yours, and theirs when you only
    watch, as is anything that waits on a reviewer."""
    row, facts = c.row, c.facts
    notes = c.blemishes()
    others_talk = [e for e in c.talk if e.who != c.me]
    reviewers = {login: review for login, review in c.reviews.items() if login != c.me}
    engaged = bool(others_talk or reviewers)
    asked = tuple(name for name, _ in facts.requests)
    # The author in words, and the lane and the wait for what waits on them.
    author = row["author"] or "author"
    them = f"@{row['author']}" if row["author"] else "the author"
    their, Their = (f"{them}'s", f"{them}'s") if watched else ("your", "Your")
    turn, waiter = ("their_turn", (author,)) if watched else ("your_turn", ("you",))

    my_moves = [
        e.at
        for e in c.events
        if e.who == c.me
        and e.kind in (*TALK, "commit", "force_pushed", "ready_for_review", "review_requested")
        and e.state != "PENDING"
    ]
    my_last = max(my_moves) if my_moves else None

    if not engaged:
        if row["is_draft"]:
            return Status("not_started", "", f"{Their} draft. It is not in review yet.", notes=notes)
        if c.ci_failing:
            return Status(
                turn, "", "Checks are failing, and no one has reviewed it yet.",
                confidence="medium", waiting_on=waiter, notes=notes, firm=True,
            )
        if c.conflicts:
            return Status(
                turn, "", "It has merge conflicts, and no one has reviewed it yet.",
                confidence="medium", waiting_on=waiter, notes=notes, firm=True,
            )
        if asked:
            requests = [e for e in c.events if e.kind == "review_requested"]
            since = requests[-1].at if requests else row["created_at"]
            return Status(
                "their_turn", "", f"Waiting for a first review from {_names(asked, at=False)}, asked {c.ago(since)}.",
                waiting_on=asked, since=since, notes=notes,
            )
        return Status("not_started", "", "Open, but no reviewer has been asked.", notes=notes)

    feedback = [
        e for e in others_talk
        if (my_last is None or e.at > my_last) and not (e.kind == "review" and e.state == "APPROVED")
    ]
    objectors = sorted(login for login, review in reviewers.items() if review.state == "CHANGES_REQUESTED")
    approvers = sorted(login for login, review in reviewers.items() if review.state == "APPROVED")
    open_threads = [t for t in facts.threads if not t.is_resolved and not t.started_by_bot]

    if feedback:
        latest = feedback[-1]
        verb = "requested changes" if latest.kind == "review" and latest.state == "CHANGES_REQUESTED" else (
            "reviewed" if latest.kind == "review" else "commented"
        )
        more = len({e.who for e in feedback}) - 1
        also = f", and {more} other{'s' if more != 1 else ''} weighed in" if more else ""
        tail = f" {_threads(len(open_threads)).capitalize()} still open." if open_threads else ""
        said = f"@{latest.actor} {verb} {c.ago(latest.at)}{also}."
        return Status(
            turn, "", f"Waiting on {them} since {_lower_first(said)}{tail}" if watched else f"{said}{tail}",
            waiting_on=waiter, since=feedback[0].at, evidence=_quotes(feedback[-2:]), notes=notes,
        )
    if row["is_draft"]:
        return Status(
            turn, "", f"{Their} draft. Reviewers have looked, and it is waiting on {them if watched else 'you'} to mark it ready.",
            confidence="medium", waiting_on=waiter, since=my_last, notes=notes,
        )
    if c.ci_failing:
        return Status(turn, "", "Checks are failing.", waiting_on=waiter, since=my_last, notes=notes, firm=True)
    if c.conflicts:
        return Status(turn, "", "It has merge conflicts.", waiting_on=waiter, since=my_last, notes=notes, firm=True)
    if objectors:
        return Status(
            "their_turn", "", f"Waiting on {_names(objectors)} to look again since {their} update {c.ago(my_last)}.",
            waiting_on=tuple(objectors), since=my_last, notes=notes,
        )
    if row["review_decision"] == "APPROVED" or (approvers and row["review_decision"] is None):
        who = _names(approvers) if approvers else "reviewers"
        return Status(
            "ready", "", f"Approved by {who} and nothing stands in the way.",
            waiting_on=waiter, since=my_last, notes=notes,
        )
    waiting = asked or tuple(sorted({e.actor for e in others_talk if e.actor}))
    return Status(
        "their_turn", "",
        f"Waiting on {_names(waiting, at=False) if asked else _names(waiting)} since {their} update {c.ago(my_last)}.",
        waiting_on=waiting, since=my_last, notes=notes,
    )


# ---------------------------------------------------------------- helpers


def _is_request_for(event: Event, me: str, *, via_team: bool) -> bool:
    kind = event.extra.get("reviewer_kind")
    if kind == "user":
        return (event.extra.get("reviewer") or "").lower() == me
    return kind == "team" and via_team


def _mentions(body: str | None, login: str) -> bool:
    if not body or not login:
        return False
    return re.search(rf"(?<![\w-])@{re.escape(login)}(?![\w-])", body, re.IGNORECASE) is not None


def _describe_push(commits: list[Event], forced: list[Event]) -> str:
    if forced:
        # A rebase re-dates every commit, so a count of new commits would mislead.
        return "a rebased branch"
    if commits:
        return f"{len(commits)} commit{'' if len(commits) == 1 else 's'}"
    return "new commits"


def _push_evidence(c: _Context, pushed: bool, what: str) -> tuple[Evidence, ...]:
    if not pushed or not c.url:
        return ()
    return (Evidence(f"Pushed {what}", f"{c.url}/commits"),)


def _quotes(events: list[Event] | tuple[Event, ...]) -> tuple[Evidence, ...]:
    found = []
    for event in events:
        text = " ".join((event.body or "").split())
        if len(text) > 160:
            text = text[:159] + "…"
        label = f"@{event.actor}: {text}" if text else f"@{event.actor} left a review"
        found.append(Evidence(label, event.url))
    return tuple(found)


def _names(names, *, at: bool = True) -> str:
    """Join names in prose. Logins get an @; team names, which contain a slash, do not."""
    shown = [f"@{name}" if at and "/" not in name else name for name in names]
    if len(shown) <= 2:
        return " and ".join(shown)
    return f"{', '.join(shown[:2])}, and {len(shown) - 2} more"


def _people(names) -> set[str]:
    """Logins and team names as one spelling, with no @ and in lower case, to tell whether two lists share anyone."""
    return {name.lstrip("@").lower() for name in names}


def _times(count: int) -> str:
    return "once" if count == 1 else "twice" if count == 2 else f"{count} times"


def _threads(count: int) -> str:
    return "1 thread" if count == 1 else f"{count} threads"


def _lower_first(text: str) -> str:
    return text if text.startswith("@") else text[:1].lower() + text[1:]


def _parse(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def _time_left(seconds: float) -> str:
    """Render time still to run, rounded up: a snooze just set for a week has "7 days" left, not 6."""
    if seconds > 86400:
        days = -int(-seconds // 86400)
        return f"{days} days"
    if seconds > 3600:
        hours = -int(-seconds // 3600)
        return f"{hours} hours"
    return "under an hour"


def _span(timestamp: str | None, now: datetime) -> str:
    """Render the time between `timestamp` and `now`: 5 minutes, 3 hours, 2 days, 6 weeks."""
    if not timestamp:
        return "some time"
    seconds = max((now - _parse(timestamp)).total_seconds(), 0)
    for size, unit in ((86400 * 7, "week"), (86400, "day"), (3600, "hour"), (60, "minute")):
        threshold = size * 2 if unit == "week" else size
        if seconds >= threshold:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "a moment"
