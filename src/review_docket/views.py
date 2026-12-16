"""Shape cached data into what the pages show: lanes of rows, and one pull request in detail."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote

from . import ai, db, grouping
from .config import EFFORTS, Config, Environment, Profile
from .sessions import Session, SessionView, describe, for_tab, foremost, total_cost
from .state import PrState, StateStore
from .status import (
    LANE_HINTS,
    LANE_TITLES,
    LANES,
    PrFacts,
    Status,
    apply_override,
    apply_session,
    apply_snooze,
    apply_verdict,
    compute_status,
    load_facts,
    stepped_back,
    went_quiet,
)

HIDDEN_REF = "(sensitive)"
HIDDEN_TITLE = "Sensitive pull request, masked"
GROUPINGS = ("none", "epic", "stack", "advisory", "label", "repo")
NO_CHOICE = PrState()          # a pull request you have pinned, moved, snoozed and tracked by hand nothing of
ROLES = ("reviewer", "author", "watching")
# The types of change a title can start with, as a conventional commit's does ("feat:", "fix(api):", "feat!:"): the set
# Open edX uses. Any other word before a colon, as in "WIP:" or "Studio:", is no type.
TITLE_TYPES = ("feat", "fix", "perf", "docs", "test", "build", "ci", "refactor", "style", "chore", "revert", "temp")
TITLE_TYPE = re.compile(r'\s*(?:([a-z]+)(?:\([^()]*\))?!?:|(revert)\s+")', re.IGNORECASE)
CI_WORDS = {"SUCCESS": "pass", "FAILURE": "fail", "ERROR": "fail", "PENDING": "running", "EXPECTED": "running"}
EVENT_WORDS = {
    "comment": "commented",
    "review": "reviewed",
    "commit": "pushed a commit",
    "force_pushed": "force-pushed",
    "review_requested": "asked for a review from",
    "review_request_removed": "withdrew the review request for",
    "review_dismissed": "dismissed a review",
    "ready_for_review": "marked it ready for review",
    "converted_to_draft": "moved it back to draft",
    "cross_referenced": "was mentioned in",
    "labeled": "added the label",
    "unlabeled": "removed the label",
    "merged": "merged it",
    "closed": "closed it",
    "reopened": "reopened it",
}
# Why a pull request you track by hand would stay on your list if you stopped: the other reasons it is tracked,
# most telling first, as the lane marker's menu says them.
KEPT_BY = (
    ("authored", "you opened it"),
    ("review_requested", "your review is requested"),
    ("engaged", "you have reviewed or commented on it"),
    ("watched_repo", "you watch its repository"),
    ("watched_epic", "you watch an epic it is under"),
)
# Why a pull request you only watch is on your list, for the pointer on the binoculars before its sentence: the
# first of these that holds. You are neither its author nor one of its reviewers. One you stepped back from
# reviewing, with Watch instead of reviewing, says so before any of them.
STEPPED_BACK_WORDS = "You stepped back from reviewing it."
WATCHED_BY = (
    ("followed", "You chose to watch it, from the list of mentions."),
    ("watched_repo", "You watch its repository."),
    ("watched_epic", "You watch an epic it is under."),
)
REVIEW_WORDS = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "requested changes",
    "COMMENTED": "commented in a review",
    "DISMISSED": "had a review dismissed",
    "PENDING": "started a review",
}


@dataclass(frozen=True)
class Filters:
    group_by: str = "none"
    role: str | None = None
    repo: str | None = None
    label: str | None = None
    epic: str | None = None
    author: str | None = None
    kind: str | None = None    # the type of change its title starts with (see title_type), as "type" in the address
    query: str | None = None
    pinned: bool = False
    session: bool = False      # only pull requests that have a Claude session

    def params(self, **changes) -> dict[str, str]:
        """The query-string parameters for these filters, with some changed. None removes one."""
        current = {
            "group": self.group_by if self.group_by != "none" else None,
            "role": self.role,
            "repo": self.repo,
            "label": self.label,
            "epic": self.epic,
            "author": self.author,
            "type": self.kind,
            "q": self.query,
            "pinned": "1" if self.pinned else None,
            "session": "1" if self.session else None,
        }
        current.update(changes)
        return {key: value for key, value in current.items() if value}

    @property
    def narrowing(self) -> bool:
        return any(
            (self.role, self.repo, self.label, self.epic, self.author, self.kind, self.query, self.pinned, self.session)
        )


@dataclass(frozen=True)
class EpicChip:
    key: str
    ref: str
    title: str
    inferred: bool


@dataclass(frozen=True)
class StackPlace:
    key: str
    kind: str              # 'stack' or 'set'
    position: int | None   # None for a set, or for a member joined only by a mention
    size: int


@dataclass(frozen=True)
class PrView:
    id: str
    ref: str
    repo: str
    title: str
    url: str | None
    author: str | None
    hidden: bool
    is_draft: bool
    status: Status
    labels: tuple[str, ...]
    epics: tuple[EpicChip, ...]
    stack: StackPlace | None
    pinned: bool
    ci: str | None
    updated_at: str | None
    updated: str
    waiting: str | None    # how long the current state has lasted
    times: tuple[str, str] = ("", "")     # both of those as the row gives them, "2d | 4h", and in words
    session: SessionView | None = None    # the Claude session a row should show, if there are any
    session_count: int = 0
    # The session its Claude tab shows: the one you had in front of you there last, else the row's. Empty for none.
    tab_session: str = ""
    cost: str | None = None               # what all its sessions have cost: '$3.20', or '~$3.20' if any is estimated
    cost_detail: str | None = None
    blockers: tuple[str, ...] = ()        # for a blocked row: who or what it waits on, to scan for
    # The security advisory whose private fork it is in. As much a secret as the repository's
    # name: nothing may show it while the row is hidden.
    advisory: grouping.Advisory | None = None
    followed: bool = False                # you track it by hand, from the list of mentions
    # Why it is on your list when you only watch it, neither its author nor a reviewer: said by the binoculars
    # before its sentence. Empty for any other row.
    watching: str = ""
    kept_by: str = ""                     # what keeps it on your list besides that, in words: "you opened it"
    # Your review was asked of you by name, not of a team you are in: the lane marker's list offers to take you off
    # its reviewers and watch it instead.
    can_step_back: bool = False
    # You only watch it: the lane marker's list offers to add you to its reviewers instead. `stepped_back` says you
    # watch it because you took yourself off them, with Watch instead of reviewing.
    can_review: bool = False
    stepped_back: bool = False

    @property
    def lane(self) -> str:
        return self.status.lane

    @property
    def snoozed(self) -> bool:
        return self.status.snoozed


@dataclass
class Group:
    key: str
    title: str | None
    note: str | None
    rows: list[PrView]


@dataclass
class Lane:
    key: str
    title: str
    hint: str
    groups: list[Group]
    snoozed: list[Group] = field(default_factory=list)  # rows you set aside, at the foot of the lane
    open_snoozed: bool = False                          # those are shown, not folded away: a search is typed in

    @property
    def count(self) -> int:
        """Every row in the lane, snoozed ones too."""
        return len({row.id for group in (*self.groups, *self.snoozed) for row in group.rows})

    @property
    def snoozed_count(self) -> int:
        return len({row.id for group in self.snoozed for row in group.rows})


@dataclass(frozen=True)
class Facet:
    value: str
    label: str
    count: int
    hint: str = ""


@dataclass(frozen=True)
class Launch:
    """What the pages need in order to offer a new review."""

    enabled: bool
    profiles: tuple[Profile, ...] = ()
    default_profile: str = ""
    environments: tuple[Environment, ...] = ()     # what a review can be given on top of its profile
    models: tuple[str, ...] = ()
    efforts: tuple[str, ...] = EFFORTS
    hint: str = ""             # what one click on "Review" starts


@dataclass
class Board:
    lanes: list[Lane]
    total: int
    shown: int
    facets: dict[str, list[Facet]]
    filters: Filters
    viewer: str
    last_sync: str | None
    synced: str | None
    hidden_count: int
    show_sensitive: bool
    launch: Launch = field(default_factory=lambda: Launch(False))
    with_session: int = 0
    session_summary: str = ""


def launch_options(config: Config) -> Launch:
    settings = config.sessions
    if settings.notes_dir is None:
        return Launch(False)
    default = settings.profile(None) or settings.profiles[0]
    models = list(settings.models)
    for profile in settings.profiles:
        if profile.model not in models:
            models.append(profile.model)
    return Launch(
        enabled=True,
        profiles=settings.profiles,
        default_profile=default.name,
        environments=settings.environments,
        models=tuple(models),
        hint=f"{default.label}, with {default.model} at {default.effort} effort",
    )


# ------------------------------------------------------------------ board


def build_board(
    conn: sqlite3.Connection,
    config: Config,
    store: StateStore,
    filters: Filters,
    *,
    show_sensitive: bool = False,
    now: datetime | None = None,
    sessions: dict[str, list[Session]] | None = None,
    in_terminal: frozenset[str] = frozenset(),
    used: dict[str, str] | None = None,
) -> Board:
    now = now or datetime.now(timezone.utc)
    viewer = db.get_meta(conn, "viewer") or ""
    last_sync = db.get_meta(conn, "last_sync")
    views, groups = _load_views(conn, config, store, viewer, show_sensitive, now, sessions or {}, in_terminal, used or {})
    everything = list(views.values())
    shown = [view for view in everything if _matches(view, filters)]

    def grouped(rows: list[PrView]) -> list[Group]:
        return _group(rows, filters.group_by, groups, conn, views, show_sensitive)

    # Rows you snoozed are folded away at the foot of their lane. A search looks through everything, so while one is
    # typed in, they are shown.
    lanes = []
    for key in LANES:
        rows = sorted((view for view in shown if view.lane == key), key=lambda view: _order(key, view))
        awake = [view for view in rows if not view.snoozed]
        snoozed = [view for view in rows if view.snoozed]
        lanes.append(Lane(key, LANE_TITLES[key], LANE_HINTS[key], grouped(awake), grouped(snoozed), bool(filters.query)))

    return Board(
        lanes=lanes,
        total=len(everything),
        shown=len(shown),
        facets=_facets(everything),
        filters=filters,
        viewer=viewer,
        last_sync=last_sync,
        synced=short_age(last_sync, now) if last_sync else None,
        hidden_count=sum(1 for view in everything if view.hidden),
        show_sensitive=show_sensitive,
        launch=launch_options(config),
        with_session=sum(1 for view in everything if view.session),
        session_summary=_session_summary([view.session for view in everything if view.session]),
    )


def snooze_span(days: int) -> str:
    """How long a snooze lasts, as the pages say it: "a week", "3 days", or nothing when it has no limit."""
    if not days:
        return ""
    words = _span_words(days)
    return f"a {words}" if words in ("week", "day") else words


def span_words(days: int) -> str:
    """A number of days as the pages say it after "the last": "week", "4 weeks", "30 days"."""
    return _span_words(days)


def _span_words(days: int) -> str:
    if days and days % 7 == 0:
        return "week" if days == 7 else f"{days // 7} weeks"
    return "day" if days == 1 else f"{days} days"


def _session_summary(sessions: list[SessionView]) -> str:
    """One line on what Claude is doing across the board, or nothing when it is doing nothing."""
    counts = [
        (sum(1 for s in sessions if s.kind in ("preparing", "running", "working")), "working"),
        (sum(1 for s in sessions if s.kind in ("ready", "asking", "done")), "ready for you"),
        (sum(1 for s in sessions if s.kind == "quiet"), "to check on"),
    ]
    return ", ".join(f"{count} {words}" for count, words in counts if count)


def _load_views(
    conn: sqlite3.Connection,
    config: Config,
    store: StateStore,
    viewer: str,
    show_sensitive: bool,
    now: datetime,
    sessions: dict[str, list[Session]],
    in_terminal: frozenset[str] = frozenset(),
    used: dict[str, str] | None = None,
) -> tuple[dict[str, PrView], list[grouping.RelatedGroup]]:
    facts = load_facts(conn)
    choices = store.all()
    verdicts = ai.load_verdicts(conn) if config.ai.enabled else {}
    epics = grouping.epics_by_pr(conn)
    groups = grouping.related_groups(conn)
    places: dict[str, StackPlace] = {}
    for index, group in enumerate(groups):
        for position, pr_id in enumerate(group.members, start=1):
            places[pr_id] = StackPlace(
                f"g{index}", group.kind, position if group.kind == "stack" else None, len(group.everyone)
            )
        for pr_id in group.loose:
            places[pr_id] = StackPlace(f"g{index}", group.kind, None, len(group.everyone))

    views: dict[str, PrView] = {}
    for pr_id, pr_facts in facts.items():
        row = pr_facts.row
        hidden = bool(row["is_sensitive"]) and not show_sensitive
        choice = choices.get(f"{row['repo']}#{row['number']}".lower(), PrState())
        reasons = set(json.loads(row["tracked_because"] or "[]"))
        is_stepped_back = stepped_back(pr_facts, viewer, choice.stepped_back_at)
        if is_stepped_back:
            reasons.discard("review_requested")    # GitHub has taken you off its reviewers; the cache learns at the next sync
        if reasons == {"followed"} and not choice.followed:
            continue          # you have just stopped tracking it by hand: it goes now, not at the next sync
        session_views = [
            describe(session, now, in_terminal=session.id in in_terminal) for session in sessions.get(pr_id, ())
        ]
        front = foremost(session_views)
        tab = for_tab(session_views, (used or {}).get(pr_id))
        cost, cost_detail = total_cost(session_views)
        status, _ = place(
            pr_facts, viewer, config, now, verdict=verdicts.get(pr_id), reviewing=reviewing_session(session_views),
            choice=choice, hidden=hidden,
        )
        chips = tuple(
            EpicChip(link.epic.id, link.epic.ref, link.epic.title, link.inferred)
            for link in epics.get(pr_id, ())
            if not (link.epic.is_sensitive and not show_sensitive)
        )
        views[pr_id] = PrView(
            id=pr_id,
            ref=HIDDEN_REF if hidden else f"{row['repo']}#{row['number']}",
            repo=HIDDEN_REF if hidden else row["repo"],
            title=HIDDEN_TITLE if hidden else row["title"],
            url=_link_for(pr_id, row["url"], hidden),
            author=row["author"],
            hidden=hidden,
            is_draft=bool(row["is_draft"]),
            status=status,
            labels=() if hidden else pr_facts.labels,
            epics=() if hidden else chips,
            stack=places.get(pr_id),
            pinned=choice.pinned,
            # GitHub runs no status checks in a security advisory's private fork: there, none is not a gap.
            ci=CI_WORDS.get(row["ci_state"] or "") or ("disabled" if grouping.advisory_of(row["repo"]) else None),
            updated_at=status.last_activity_at or row["updated_at"],
            updated=short_age(status.last_activity_at or row["updated_at"], now),
            waiting=short_age(status.since, now) if status.since else None,
            times=_times(status, status.last_activity_at or row["updated_at"], now),
            session=front,
            session_count=len(session_views),
            tab_session=tab.id if tab else "",
            cost=cost,
            cost_detail=cost_detail,
            blockers=status.blockers if status.lane == "blocked" else (),
            advisory=grouping.advisory_of(row["repo"]),
            followed=choice.followed,
            kept_by=next((words for reason, words in KEPT_BY if reason in reasons), ""),
            watching=(
                STEPPED_BACK_WORDS if choice.stepped_back_at else
                next((words for reason, words in WATCHED_BY if reason in reasons), "You are neither its author nor a reviewer.")
            ) if status.role == "watching" else "",
            can_step_back=status.role == "reviewer" and row["viewer_request"] == "direct",
            can_review=status.role == "watching",
            stepped_back=is_stepped_back,
        )
    return views, groups


def reviewing_session(session_views: list[SessionView]) -> SessionView | None:
    """A pull request's review in hand, whether it started here or GitHub names it: in a review of yours, or in the
    description of a pull request of yours. A session matched to it as work on it, not a review, is none."""
    return foremost([view for view in session_views if view.reviews])


def place(
    facts: PrFacts,
    viewer: str,
    config: Config,
    now: datetime,
    *,
    verdict: ai.Verdict | None = None,
    reviewing: SessionView | None = None,
    choice: PrState = NO_CHOICE,
    hidden: bool = False,
    for_history: bool = False,
) -> tuple[Status, str]:
    """Where a pull request goes, and what put it in that lane last: "rules", "claude" (its reading of the
    conversation), "session" (a Claude review in hand) or "you" (a lane you chose by hand).

    A pin keeps a pull request out of Stalled however quiet it is. A lane you chose holds until someone next acts,
    or until it has been quiet for as long as it takes to stall since you chose it.

    `for_history` places it as History counts lanes. A row goes stalled as it does on the list, but a Claude
    review in hand never goes stale, and a snooze is not marked, since snoozing is mostly tidying.
    """
    stall = not choice.pinned
    status = compute_status(facts, viewer, config.status, now, stall=stall, stepped_back_at=choice.stepped_back_at)
    by = "rules"
    read = apply_verdict(status, verdict, hide_words=hidden)
    if read.lane != status.lane:
        by = "claude"
    status = read
    if reviewing:
        # A session that your own pull request's description names moves the row as any other does. But its
        # sentence says only where GitHub named it, so the row keeps the rules' own words for where it stands.
        sentence = None if reviewing.found_in == "description" else reviewing.sentence
        touched_at = now.strftime(db.TIME_FORMAT) if for_history else reviewing.touched_at
        held = apply_session(status, reviewing.kind, sentence, touched_at, config.status, now, reviewing.began_at)
        if held.lane != status.lane:
            by = "session"
        status = held
    chosen = apply_override(status, choice.lane, choice.lane_set_at, now)
    if chosen.overridden:
        by = "you"
        if stall:
            quiet_since = max(filter(None, (status.last_activity_at, choice.lane_set_at)))
            quiet = went_quiet(chosen, quiet_since, now, config.status)
            if quiet.lane != chosen.lane:
                chosen, by = quiet, "rules"
    if not for_history:
        chosen = apply_snooze(chosen, choice.snoozed_at, now, config.status.snooze_days)
    return chosen, by


def _matches(view: PrView, filters: Filters) -> bool:
    if filters.pinned and not view.pinned:
        return False
    if filters.session and not view.session:
        return False
    if filters.role and view.status.role != filters.role:
        return False
    if filters.repo and view.repo.lower() != filters.repo.lower():
        return False
    if filters.author and (view.author or "").lower() != filters.author.lower():
        return False
    if filters.label and filters.label.lower() not in (name.lower() for name in view.labels):
        return False
    if filters.epic and filters.epic not in (chip.key for chip in view.epics):
        return False
    if filters.kind and title_type(view.title) != filters.kind:
        return False
    if filters.query:
        haystack = f"{view.ref} {view.title} {view.author or ''} {view.status.reason}".lower()
        if not all(word in haystack for word in filters.query.lower().split()):
            return False
    return True


def _order(lane: str, view: PrView) -> tuple:
    """Sort key within a lane. Pinned rows lead everywhere. Your turn puts whoever has waited longest first; every
    other lane puts the most recent activity first."""
    pinned = 0 if view.pinned else 1
    recent_first = _inverse(view.updated_at)
    if lane == "your_turn":
        return (pinned, view.status.since or "9", recent_first)
    return (pinned, recent_first)


def _inverse(timestamp: str | None) -> str:
    """A key that sorts later timestamps first."""
    return "".join(chr(255 - ord(char)) for char in (timestamp or ""))


def _group(
    rows: list[PrView],
    group_by: str,
    groups: list[grouping.RelatedGroup],
    conn: sqlite3.Connection,
    views: dict[str, PrView],
    show_sensitive: bool,
) -> list[Group]:
    if not rows:
        return []
    if group_by == "repo":
        return _bucketed(rows, lambda view: [(view.repo, view.repo, None)], "Other")
    if group_by == "label":
        return _bucketed(rows, lambda view: [(name, name, None) for name in view.labels], "No labels")
    if group_by == "epic":
        return _bucketed(
            rows,
            lambda view: [
                (chip.key, f"{chip.ref}  {chip.title}", None) for chip in view.epics
            ],
            "No epic",
        )
    if group_by == "stack":
        return _stacked(rows, groups, conn, views, show_sensitive)
    if group_by == "advisory":
        return _by_advisory(rows, views)
    return [Group("all", None, None, rows)]


def _bucketed(rows: list[PrView], keys, leftover: str) -> list[Group]:
    buckets: dict[str, Group] = {}
    rest: list[PrView] = []
    for view in rows:
        found = keys(view)
        if not found:
            rest.append(view)
        for key, title, note in found:
            buckets.setdefault(key, Group(key, title, note, [])).rows.append(view)
    ordered = sorted(buckets.values(), key=lambda group: (-len(group.rows), (group.title or "").lower()))
    if rest:
        ordered.append(Group("none", leftover, None, rest))
    return ordered


def _by_advisory(rows: list[PrView], views: dict[str, PrView]) -> list[Group]:
    """Group rows by the security advisory whose private fork they are in.

    A pull request belongs to an advisory by where it lives, not by what it says: one
    that only names an advisory in its text is not grouped under it.

    While a row is masked its advisory is as much a secret as its repository, so the
    group is numbered and not named. The numbers go by the advisories' own order across
    everything tracked, so one advisory has one number in every lane, whatever is
    filtered out.
    """
    numbers = {
        name: number
        for number, name in enumerate(sorted({view.advisory.id for view in views.values() if view.advisory}), start=1)
    }
    found: dict[str, Group] = {}
    rest: list[PrView] = []
    for view in rows:
        advisory = view.advisory
        if advisory is None:
            rest.append(view)
            continue
        title = f"Security advisory {numbers[advisory.id]}" if view.hidden else f"{advisory.id} in {advisory.repo}"
        found.setdefault(advisory.id, Group(advisory.key, title, None, [])).rows.append(view)
    ordered = [found[name] for name in sorted(found, key=lambda name: (-len(found[name].rows), numbers[name]))]
    if rest:
        ordered.append(Group("none", "Not a security advisory", None, rest))
    return ordered


def _stacked(
    rows: list[PrView],
    groups: list[grouping.RelatedGroup],
    conn: sqlite3.Connection,
    views: dict[str, PrView],
    show_sensitive: bool,
) -> list[Group]:
    in_lane = {view.id: view for view in rows}
    result: list[Group] = []
    placed: set[str] = set()
    for index, group in enumerate(groups):
        members = [in_lane[pr_id] for pr_id in group.everyone if pr_id in in_lane]
        if not members:
            continue
        placed.update(view.id for view in members)
        elsewhere = []
        for pr_id in group.everyone:
            if pr_id in in_lane:
                continue
            if pr_id in views:
                elsewhere.append(f"{views[pr_id].ref} ({LANE_TITLES[views[pr_id].lane].lower()})")
            else:
                other = conn.execute(
                    "SELECT repo, number, is_sensitive FROM pull_requests WHERE id = ?", (pr_id,)
                ).fetchone()
                if other:
                    name = HIDDEN_REF if other["is_sensitive"] and not show_sensitive else f"{other['repo']}#{other['number']}"
                    elsewhere.append(f"{name} (not tracked)")
        noun = "Stack" if group.kind == "stack" else "Related set"
        note = "Also in it: " + ", ".join(elsewhere) if elsewhere else None
        result.append(Group(f"g{index}", f"{noun} of {len(group.everyone)}", note, members))
    rest = [view for view in rows if view.id not in placed]
    if rest:
        result.append(Group("none", "Not in a stack", None, rest))
    return result


def title_type(title: str) -> str | None:
    """The type of change a pull request's title starts with, as a conventional commit's does: "feat" for "feat: …",
    "Feat(api): …" and "feat!: …" alike. GitHub's own title for a revert, 'Revert "…"', is a "revert". None for a
    title that starts with none of TITLE_TYPES, and for a masked one, which says nothing of its pull request.
    """
    found = TITLE_TYPE.match(title)
    kind = (found.group(1) or found.group(2)).lower() if found else None
    return kind if kind in TITLE_TYPES else None


def _facets(views: list[PrView]) -> dict[str, list[Facet]]:
    counts: dict[str, dict[str, list]] = {"repo": {}, "label": {}, "epic": {}, "author": {}, "role": {}, "type": {}}

    def add(kind: str, value: str, label: str, hint: str = "") -> None:
        entry = counts[kind].setdefault(value, [label, 0, hint or label])
        entry[1] += 1

    # A repository is listed by its short name unless two owners have one of that name.
    short_names: dict[str, set[str]] = {}
    for view in views:
        short_names.setdefault(view.repo.split("/")[-1].lower(), set()).add(view.repo.lower())

    for view in views:
        add("role", view.status.role, view.status.role)
        short = view.repo.split("/")[-1]
        add("repo", view.repo, short if len(short_names[short.lower()]) == 1 else view.repo, view.repo)
        if view.author:
            add("author", view.author, view.author)
        for name in view.labels:
            add("label", name, name)
        for chip in view.epics:
            add("epic", chip.key, chip.title, f"{chip.ref}  {chip.title}")
        kind = title_type(view.title)
        if kind:
            add("type", kind, kind, f"Titles that start with {kind}")
    return {
        kind: sorted(
            (Facet(value, label, count, hint) for value, (label, count, hint) in entries.items()),
            key=lambda facet: (-facet.count, facet.label.lower()),
        )
        for kind, entries in counts.items()
    }


# ----------------------------------------------------------------- detail


@dataclass(frozen=True)
class EventView:
    when: str
    at: str
    who: str | None
    is_bot: bool
    what: str
    text: str
    url: str | None


@dataclass(frozen=True)
class StackMember:
    id: str
    ref: str
    title: str
    marker: str
    lane: str | None      # None when the member is not tracked
    current: bool
    state: str
    is_draft: bool


MOVE_WORDS = {
    "you": "It is your move.",
    "author": "It is the author's move.",
    "reviewers": "It is waiting on other reviewers.",
    "outside": "It is waiting on something outside the review.",
    "unclear": "The conversation does not settle whose move it is.",
}
READ_WORDS = {
    "moved": "This reading decided the lane.",
    "settled": "This reading settled a case the rules were unsure of.",
    "noted": "This reading is shown on the row; the lane is the rules' own.",
}


@dataclass(frozen=True)
class ReadingView:
    """Claude's reading of a pull request, in the words the detail panel uses."""

    state: str                # 'read', 'failed', 'unread', or 'withheld' (a sensitive one that may not be read)
    move: str = ""
    waiting_on: str = ""
    confidence: str = ""
    reason: str = ""
    quotes: tuple[tuple[str, str, str, str | None, bool], ...] = ()   # who, how long ago, what, link, whether they wrote it
    effect: str = ""
    rules_reason: str = ""
    current: bool = True
    read: str = ""            # how long ago
    model: str = ""
    cost: str = ""
    error: str = ""


@dataclass
class Detail:
    view: PrView
    row: sqlite3.Row
    branch: str
    size: str
    reviews: list[tuple[str, str, str]]          # login, what they did, how long ago
    requested: list[str]
    epic_paths: list[tuple[bool, list[str]]]     # (inferred, path from epic down)
    stack_kind: str | None
    stack: list[StackMember]
    threads: dict[str, int]
    events: list[EventView]
    tracked_because: list[str]
    lanes: dict[str, str] = field(default_factory=lambda: dict(LANE_TITLES))
    sessions: list[SessionView] = field(default_factory=list)
    launch: Launch = field(default_factory=lambda: Launch(False))
    reading: ReadingView | None = None     # None when Claude does not read conversations at all

    @property
    def reviewing(self) -> bool:
        """Whether a first pass is under way, in which case another cannot be started."""
        return any(session.kind in ("preparing", "running") for session in self.sessions)


def build_detail(
    conn: sqlite3.Connection,
    config: Config,
    store: StateStore,
    pr_id: str,
    *,
    show_sensitive: bool = False,
    now: datetime | None = None,
    event_limit: int = 40,
    sessions: dict[str, list[Session]] | None = None,
    in_terminal: frozenset[str] = frozenset(),
    used: dict[str, str] | None = None,
) -> Detail | None:
    now = now or datetime.now(timezone.utc)
    viewer = db.get_meta(conn, "viewer") or ""
    sessions = sessions or {}
    views, groups = _load_views(conn, config, store, viewer, show_sensitive, now, sessions, in_terminal, used or {})
    view = views.get(pr_id)
    if view is None:
        return None
    row = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
    hidden = view.hidden

    reviews = [
        (r["author"], REVIEW_WORDS.get(r["state"], r["state"].lower()), short_age(r["submitted_at"], now))
        for r in conn.execute(
            "SELECT author, state, submitted_at FROM pr_reviews WHERE pr_id = ? AND is_bot = 0 ORDER BY submitted_at",
            (pr_id,),
        )
    ]
    requested = [r["reviewer"] for r in conn.execute("SELECT reviewer FROM pr_review_requests WHERE pr_id = ? ORDER BY reviewer", (pr_id,))]

    epic_paths = []
    if not hidden:
        for link in grouping.epics_by_pr(conn).get(pr_id, ()):
            path = [
                HIDDEN_REF if issue.is_sensitive and not show_sensitive else f"{issue.ref}  {issue.title}"
                for issue in reversed(link.chain)
            ]
            epic_paths.append((link.inferred, path))

    stack: list[StackMember] = []
    stack_kind = None
    for group in groups:
        if pr_id not in group.everyone:
            continue
        stack_kind = group.kind
        for position, member_id in enumerate(group.everyone, start=1):
            other = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (member_id,)).fetchone()
            masked = bool(other["is_sensitive"]) and not show_sensitive
            positioned = group.kind == "stack" and position <= len(group.members)
            stack.append(
                StackMember(
                    id=member_id,
                    ref=HIDDEN_REF if masked else f"{other['repo']}#{other['number']}",
                    title=HIDDEN_TITLE if masked else other["title"],
                    marker=f"{position}." if positioned else ("~" if group.kind == "stack" else ""),
                    lane=views[member_id].lane if member_id in views else None,
                    current=member_id == pr_id,
                    state=other["state"],
                    is_draft=bool(other["is_draft"]),
                )
            )

    thread_rows = conn.execute("SELECT is_resolved, started_by_bot, last_author FROM pr_threads WHERE pr_id = ?", (pr_id,)).fetchall()
    people = [t for t in thread_rows if not t["started_by_bot"]]
    open_threads = [t for t in people if not t["is_resolved"]]
    threads = {
        "total": len(people),
        "open": len(open_threads),
        "yours_to_answer": sum(1 for t in open_threads if t["last_author"] and t["last_author"].lower() != viewer.lower()),
        "from_bots": len(thread_rows) - len(people),
    }

    events = []
    for event in conn.execute(
        "SELECT * FROM pr_events WHERE pr_id = ? ORDER BY created_at DESC, id DESC LIMIT ?", (pr_id, event_limit)
    ):
        events.append(_event_view(event, hidden, now))

    return Detail(
        view=view,
        row=row,
        branch="" if hidden else f"{row['head_ref']} into {row['base_ref']}",
        size=f"+{row['additions'] or 0} −{row['deletions'] or 0} across {row['changed_files'] or 0} files, {row['commit_count'] or 0} commits",
        reviews=reviews,
        requested=requested,
        epic_paths=epic_paths,
        stack_kind=stack_kind,
        stack=stack,
        threads=threads,
        events=events,
        tracked_because=[
            "watched by hand" if reason == "followed" else reason for reason in json.loads(row["tracked_because"] or "[]")
        ],
        sessions=[describe(session, now, in_terminal=session.id in in_terminal) for session in sessions.get(pr_id, ())],
        launch=launch_options(config),
        reading=_reading_view(conn, config, view, bool(row["is_sensitive"]), now),
    )


def _reading_view(conn: sqlite3.Connection, config: Config, view: PrView, sensitive: bool, now: datetime) -> ReadingView | None:
    if not config.ai.enabled:
        return None
    if sensitive and not config.ai.sensitive:
        return ReadingView(state="withheld")
    verdict, current = ai.load_verdict(conn, view.id)
    if verdict is None:
        return ReadingView(state="unread")
    read = short_age(verdict.read_at, now)
    if not verdict.usable:
        return ReadingView(state="failed", error="" if view.hidden else (verdict.error or "Claude gave no usable answer."), read=read)
    status = view.status
    cost = ""
    if verdict.cost_usd is not None:
        cost = "under $0.01" if verdict.cost_usd < 0.01 else f"${verdict.cost_usd:.2f}"
    return ReadingView(
        state="read",
        move=MOVE_WORDS.get(verdict.next_move or "", ""),
        waiting_on="" if view.hidden else verdict.waiting_on,
        confidence=verdict.confidence or "",
        reason="" if view.hidden else verdict.reason,
        quotes=() if view.hidden else tuple(
            (quote.who, short_age(quote.at, now), quote.text, safe_url(quote.url), quote.spoken) for quote in verdict.evidence
        ),
        effect=READ_WORDS.get(status.read or "", "") if current else "",
        rules_reason=(status.rules_reason or "") if current and status.read else "",
        current=current,
        read=read,
        model=verdict.model or "",
        cost=cost,
    )


def _event_view(event: sqlite3.Row, hidden: bool, now: datetime) -> EventView:
    extra = json.loads(event["extra"]) if event["extra"] else {}
    kind = event["kind"]
    what = EVENT_WORDS.get(kind, kind.replace("_", " "))
    text = ""
    if kind == "review":
        what = REVIEW_WORDS.get(event["state"] or "", "reviewed")
        inline = extra.get("inline_comments") or 0
        if inline:
            what += f", with {inline} inline comment{'' if inline == 1 else 's'}"
    elif kind in ("review_requested", "review_request_removed"):
        what += f" {extra.get('reviewer') or 'someone'}"
    elif kind in ("labeled", "unlabeled"):
        what += f" “{extra.get('label') or '?'}”"
    elif kind == "cross_referenced":
        what += f" {HIDDEN_REF if hidden else extra.get('source') or 'another item'}"
    if not hidden and kind in ("comment", "review", "commit"):
        text = " ".join((event["body"] or "").split())
        if len(text) > 280:
            text = text[:279] + "…"
    return EventView(
        when=short_age(event["created_at"], now),
        at=event["created_at"],
        who=event["actor"],
        is_bot=bool(event["actor_is_bot"]),
        what=what,
        text=text,
        url=None if hidden else safe_url(event["url"]),
    )


# ------------------------------------------------------------------- misc


def _link_for(pr_id: str, url: str | None, hidden: bool) -> str | None:
    """Where a row's GitHub link points.

    A masked row links to this app, which sends the browser on to GitHub. The page
    opened is the same, but the address under the pointer, and in the page's source,
    does not name a sensitive repository.
    """
    if safe_url(url) is None:
        return None
    return f"/pr/{quote(pr_id, safe='')}/github" if hidden else url


def safe_url(url: str | None) -> str | None:
    """Only ever link to GitHub over HTTPS; everything in the cache came from the network."""
    return url if url and url.startswith("https://github.com/") else None


AGE_UNITS = ((604800, "w", "week"), (86400, "d", "day"), (3600, "h", "hour"), (60, "m", "minute"))


def _age(timestamp: str, now: datetime | None) -> tuple[int, int]:
    """How long ago a timestamp was, as a count and an index into AGE_UNITS."""
    now = now or datetime.now(timezone.utc)
    then = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    seconds = max((now - then).total_seconds(), 0)
    for index, (size, unit, _) in enumerate(AGE_UNITS):
        if seconds >= size * (2 if unit == "w" else 1):
            return int(seconds // size), index
    return 0, len(AGE_UNITS) - 1


def short_age(timestamp: str | None, now: datetime | None = None) -> str:
    """Render how long ago a timestamp was: 5m, 3h, 2d, 6w."""
    if not timestamp:
        return "?"
    count, index = _age(timestamp, now)
    return f"{count}{AGE_UNITS[index][1]}"


def long_age(timestamp: str | None, now: datetime | None = None) -> str:
    """The same span as short_age, in words: 5 minutes, 3 hours, 2 days, 6 weeks."""
    if not timestamp:
        return "an unknown time"
    count, index = _age(timestamp, now)
    if count == 0:
        return "a moment"
    return f"{count} {AGE_UNITS[index][2]}{'' if count == 1 else 's'}"


def _times(status: Status, updated_at: str | None, now: datetime) -> tuple[str, str]:
    """How long a row has waited and how long since a person last acted on it.

    Gives them in short, "2d | 4h", and in words for the pointer to rest on. Where the two
    come out the same, the short form gives the one. Where the rules cannot tell when the
    wait began, the wait is a question mark: "? | 4h".
    """
    updated = short_age(updated_at, now)
    last = f"last updated {long_age(updated_at, now)} ago"
    if not status.since:
        return f"? | {updated}", f"Waiting for an unknown time, {last}"
    waiting = short_age(status.since, now)
    who = "you" if "you" in status.waiting_on else "someone else"
    said = f"Waiting on {who} for {long_age(status.since, now)}, {last}"
    return (waiting if waiting == updated else f"{waiting} | {updated}"), said
