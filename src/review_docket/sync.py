"""Fetch tracked pull requests from GitHub into the local cache.

A sync has a cheap pass and an expensive one. The cheap pass runs a few searches
to learn which pull requests are tracked and when each last changed. The
expensive pass fetches full details, and only for pull requests that changed
since their details were last fetched.

One pull request can also be fetched again on its own, at once, as after you review
or merge it in the desktop window's GitHub panel: see Syncer.refresh.

Mentions of you go the same way, apart: one search finds the issues and pull
requests that mention you or your teams, and only those that changed are read
again to find the mentions in them.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import pairwise

from . import mentions, queries
from .config import Config
from .db import get_meta, set_meta, upsert, utc_now
from .github import GitHubClient, GitHubError
from .refs import Ref, find_refs
from .state import StateStore

DETAIL_BATCH = 10
EPIC_BATCH = 20
ISSUE_BATCH = 50
LOOKUP_BATCH = 25
MENTION_BATCH = 10
TEAMS_PER_SEARCH = 10
MAX_EPIC_DEPTH = 8
MAX_BRANCH_ROUNDS = 4
BODY_LIMIT = 20_000
BRANCH_LOOKUP_TTL = timedelta(hours=6)
MISSING_REF_TTL = timedelta(days=7)
ISSUE_REFRESH_AFTER = timedelta(hours=24)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

EVENT_KINDS = {
    "IssueComment": "comment",
    "PullRequestReview": "review",
    "PullRequestCommit": "commit",
    "ReviewRequestedEvent": "review_requested",
    "ReviewRequestRemovedEvent": "review_request_removed",
    "ReviewDismissedEvent": "review_dismissed",
    "ReadyForReviewEvent": "ready_for_review",
    "ConvertToDraftEvent": "converted_to_draft",
    "HeadRefForcePushedEvent": "force_pushed",
    "CrossReferencedEvent": "cross_referenced",
    "LabeledEvent": "labeled",
    "UnlabeledEvent": "unlabeled",
    "MergedEvent": "merged",
    "ClosedEvent": "closed",
    "ReopenedEvent": "reopened",
}


@dataclass
class Found:
    """A pull request the cheap pass turned up, and why it is tracked."""

    id: str
    repo: str
    number: int
    is_private: bool
    updated_at: str | None
    reasons: set[str] = field(default_factory=set)
    light: dict | None = None


@dataclass
class SyncStats:
    tracked: int = 0
    fetched: int = 0
    unchanged: int = 0
    no_longer_tracked: int = 0
    skipped_sensitive: int = 0
    mentions_read: int = 0       # issues and pull requests whose mentions of you were read again
    mentions_dropped: int = 0    # mentions gone: too old for the list, or their comment deleted
    requests: int = 0
    cost: int = 0
    remaining: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """Whether the sync brought anything new: a pull request fetched again, one no longer tracked, or a
        change in where you were mentioned."""
        return bool(self.fetched or self.no_longer_tracked or self.mentions_read or self.mentions_dropped)

    def summary(self) -> str:
        warnings = f" {len(self.warnings)} warning(s)." if self.warnings else ""
        return f"{self.tracked} tracked, {self.fetched} refetched.{warnings}"


class Syncer:
    def __init__(
        self,
        config: Config,
        conn: sqlite3.Connection,
        github: GitHubClient,
        log: Callable[[str], None] | None = None,
        store: StateStore | None = None,
    ) -> None:
        self.config = config
        self.conn = conn
        self.gh = github
        # Where the pull requests you track by hand are listed.
        self.store = store or StateStore(config.state_dir, config.local_state_dir)
        self.log = log or (lambda message: None)
        self.stats = SyncStats()
        self.viewer = ""
        self.now = utc_now()

    # ------------------------------------------------------------------ run

    def run(self, *, full: bool = False) -> SyncStats:
        self.viewer = self.gh.query(queries.VIEWER).data["viewer"]["login"]
        set_meta(self.conn, "viewer", self.viewer)
        if not self.config.sensitive.track:
            self._purge_sensitive()

        found = self._discover()
        dropped = self._apply_policy(found)
        stale = [pr_id for pr_id in self._tracked_ids() if pr_id not in found and pr_id not in dropped]

        to_fetch = [item.id for item in found.values() if full or self._needs_detail(item)]
        self.stats.unchanged = len(found) - len(to_fetch)
        self.log(
            f"{len(found)} tracked pull requests; fetching details for {len(to_fetch)}"
            + (f", rechecking {len(stale)} that dropped out" if stale else "")
        )
        fetched = self._fetch_details(to_fetch + stale, found)
        self.stats.fetched = len(fetched)

        self._mark_tracked(found, stale + sorted(dropped))
        self._fetch_missing_issues()
        self._resolve_mentions(fetched)
        self._link_branches(full=full)
        self._sync_mentions_of_you()

        set_meta(self.conn, "last_sync", self.now)
        self.conn.commit()

        self.stats.tracked = self.conn.execute(
            "SELECT COUNT(*) FROM pull_requests WHERE tracked = 1"
        ).fetchone()[0]
        self.stats.no_longer_tracked = len(stale) + len(dropped)
        self.stats.requests = self.gh.requests
        self.stats.cost = self.gh.cost
        self.stats.remaining = self.gh.remaining
        return self.stats

    def refresh(self, pr_id: str) -> bool:
        """Fetch one pull request on your list again, and say whether that changed anything the pages show.

        It is for a change just made to it on GitHub, such as your review or its merge. A sync might not see
        that change yet: it learns what changed from searches, and GitHub's search catches up with a change a
        little while after it is made. This asks GitHub for the pull request itself.

        Why it is on your list comes from those searches, so here it is worked out from what was known and
        what the pull request says now (see _reasons_now). The next sync settles anything this cannot.
        """
        conn = self.conn
        before = conn.execute("SELECT * FROM pull_requests WHERE id = ? AND tracked = 1", (pr_id,)).fetchone()
        if before is None:
            return False
        self.viewer = get_meta(conn, "viewer") or ""
        if not self.viewer:
            self.viewer = self.gh.query(queries.VIEWER).data["viewer"]["login"]
            set_meta(conn, "viewer", self.viewer)
        nodes = self._detail_nodes([pr_id])
        if not nodes:
            return False                  # gone, or not to be had just now: the next sync finds out which
        pr = nodes[0]
        item = Found(
            id=pr_id,
            repo=pr["repository"]["nameWithOwner"],
            number=pr["number"],
            is_private=pr["repository"]["isPrivate"],
            updated_at=pr["updatedAt"],
        )
        if self._apply_policy({pr_id: item}):
            self._mark_tracked({}, [pr_id])            # set not to be tracked here, as the next sync would find
        else:
            item.reasons = self._reasons_now(pr, set(json.loads(before["tracked_because"] or "[]")))
            self._store_pr(pr, item.reasons)
            self._mark_tracked({pr_id: item} if item.reasons else {}, [] if item.reasons else [pr_id])
            self._resolve_mentions([pr_id])
        conn.commit()
        after = conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()
        return _shown(before) != _shown(after)

    def _reasons_now(self, pr: dict, reasons: set[str]) -> set[str]:
        """Why a pull request fetched on its own is on your list, from why it was and what it says now.

        Every search a sync runs asks for open pull requests only, and so does its lookup of those you watch by
        hand: one that is closed or merged stays on your list only if a watched epic keeps it there. While it
        is open, a review asked of you stays a reason only while GitHub still asks it of you, and a review or a
        comment of yours makes it one you took part in, as the searches would find.
        """
        if pr["prState"] != "OPEN":
            return reasons & {"watched_epic"}
        reasons = set(reasons)
        if "review_requested" in reasons and not self._asked_of_you(pr):
            reasons.discard("review_requested")
        track = self.config.track
        owner = pr["repository"]["nameWithOwner"].split("/")[0].lower()
        searched = not track.owners or owner in {name.lower() for name in track.owners}
        me = self.viewer.lower()
        took_part = bool(pr.get("viewerLatestReview")) or any(
            node and node.get("__typename") == "IssueComment" and (_login(node.get("author")) or "").lower() == me
            for node in pr["timelineItems"]["nodes"]
        )
        if took_part and track.engaged and searched:
            reasons.add("engaged")
        return reasons

    def _asked_of_you(self, pr: dict) -> bool:
        """Whether GitHub asks for your review of a pull request: of you by name, or of a team you are in."""
        teams = set()
        for request in pr["reviewRequests"]["nodes"]:
            reviewer = _reviewer((request or {}).get("requestedReviewer"))
            if reviewer is None:
                continue
            name, kind = reviewer
            if kind == "user" and name.lower() == self.viewer.lower():
                return True
            if kind == "team":
                teams.add(name.lower())
        return bool(teams) and bool(teams & {team.lower() for team in self._viewer_teams()})

    # ------------------------------------------------------------ discovery

    def _search_queries(self) -> list[tuple[str, str]]:
        track = self.config.track
        scope = "is:pr is:open archived:false"
        owners = " ".join(f"user:{owner}" for owner in track.owners)
        involved = f"{scope} {owners}".strip()
        result = []
        if track.review_requested:
            result.append(("review_requested", f"{involved} review-requested:@me"))
        if track.engaged:
            result.append(("engaged", f"{involved} reviewed-by:@me"))
            result.append(("engaged", f"{involved} commenter:@me"))
        if track.authored:
            result.append(("authored", f"{involved} author:@me"))
        for repo in track.watch_repos:
            result.append(("watched_repo", f"{scope} repo:{repo}"))
        return result

    def _discover(self) -> dict[str, Found]:
        found: dict[str, Found] = {}
        for reason, query in self._search_queries():
            for node in self._search(query):
                self._add_found(found, node, reason, light=node)
        self._discover_epics(found)
        self._discover_followed(found)
        return found

    def _discover_followed(self, found: dict[str, Found]) -> None:
        """Track the open pull requests you chose to track by hand, from the list of mentions."""
        wanted = self.store.followed()
        for batch in _chunks(wanted, LOOKUP_BATCH):
            refs = [(*repo.split("/", 1), number) for repo, number in batch]
            result = self.gh.query(queries.issue_or_pr_lookup(refs))
            self._note_errors(result.errors, "pull requests you chose to watch")
            for index in range(len(batch)):
                node = (result.data.get(f"r{index}") or {}).get("issueOrPullRequest")
                if node and node.get("__typename") == "PullRequest" and node.get("prState") == "OPEN":
                    self._add_found(found, node, "followed", light=None)

    def _search(self, query: str) -> Iterator[dict]:
        after = None
        while True:
            result = self.gh.query(queries.SEARCH_PRS, {"query": query, "after": after})
            self._note_errors(result.errors, f"search {query!r}")
            search = result.data["search"]
            for node in search["nodes"]:
                if node and node.get("id"):
                    yield node
            if not search["pageInfo"]["hasNextPage"]:
                return
            after = search["pageInfo"]["endCursor"]

    def _discover_epics(self, found: dict[str, Found]) -> None:
        """Walk each watched epic's sub-issue tree and track the pull requests linked to it."""
        entries = self.config.track.watch_epics
        if not entries:
            return
        refs = []
        for entry in entries:
            repo, _, number = entry.partition("#")
            owner, _, name = repo.partition("/")
            refs.append((owner, name, int(number)))
        result = self.gh.query(queries.issue_or_pr_lookup(refs))
        frontier = []
        for index, entry in enumerate(entries):
            node = (result.data.get(f"r{index}") or {}).get("issueOrPullRequest")
            if node and node["__typename"] == "Issue":
                frontier.append(node["id"])
            else:
                self._warn(f"Watched epic {entry} is not an issue this token can read.")

        seen: set[str] = set()
        for _ in range(MAX_EPIC_DEPTH):
            frontier = [issue_id for issue_id in dict.fromkeys(frontier) if issue_id not in seen]
            if not frontier:
                break
            seen.update(frontier)
            next_frontier: list[str] = []
            for batch in _chunks(frontier, EPIC_BATCH):
                level = self.gh.query(queries.EPIC_LEVEL, {"ids": batch})
                self._note_errors(level.errors, "watched epics")
                for issue in level.data["nodes"]:
                    if not issue or issue.get("__typename") != "Issue":
                        continue
                    self._store_issue(issue)
                    children = issue["subIssues"]
                    if children["totalCount"] > len(children["nodes"]):
                        self._warn(
                            f"{issue['repository']['nameWithOwner']}#{issue['number']} has "
                            f"{children['totalCount']} sub-issues; only the first "
                            f"{len(children['nodes'])} were followed."
                        )
                    next_frontier.extend(child["id"] for child in children["nodes"] if child)
                    for pr in issue["closedByPullRequestsReferences"]["nodes"]:
                        if pr:
                            self._add_found(found, pr, "watched_epic", light=None)
            frontier = next_frontier

    @staticmethod
    def _add_found(found: dict[str, Found], node: dict, reason: str, light: dict | None) -> None:
        item = found.get(node["id"])
        if item is None:
            item = found[node["id"]] = Found(
                id=node["id"],
                repo=node["repository"]["nameWithOwner"],
                number=node["number"],
                is_private=node["repository"]["isPrivate"],
                updated_at=node.get("updatedAt"),
            )
        item.reasons.add(reason)
        if light is not None:
            item.light = light

    def _apply_policy(self, found: dict[str, Found]) -> set[str]:
        """Remove pull requests this machine should not track. Returns the IDs removed."""
        dropped: set[str] = set()
        for pr_id, item in list(found.items()):
            if self.config.track.is_excluded(item.repo):
                dropped.add(pr_id)
            elif not self.config.sensitive.track and self._is_sensitive(item.repo, item.is_private):
                dropped.add(pr_id)
                self.stats.skipped_sensitive += 1
        for pr_id in dropped:
            del found[pr_id]
        return dropped

    def _is_sensitive(self, repo: str, is_private: bool) -> bool:
        return self.config.sensitive.is_sensitive(repo, is_private)

    def _purge_sensitive(self) -> None:
        """Remove sensitive rows from the cache on a machine that is set not to hold them."""
        conn = self.conn
        ids = [row[0] for row in conn.execute("SELECT id FROM pull_requests WHERE is_sensitive = 1")]
        for pr_id in ids:
            conn.execute("DELETE FROM pr_relations WHERE from_pr = ? OR to_pr = ?", (pr_id, pr_id))
        conn.execute("DELETE FROM pull_requests WHERE is_sensitive = 1")
        conn.execute(
            "DELETE FROM pr_issue_links WHERE issue_id IN (SELECT id FROM issues WHERE is_sensitive = 1)"
        )
        conn.execute("DELETE FROM issues WHERE is_sensitive = 1")
        conn.execute("DELETE FROM mentions WHERE thread_id IN (SELECT id FROM mention_threads WHERE is_sensitive = 1)")
        conn.execute("DELETE FROM mention_threads WHERE is_sensitive = 1")

    def _tracked_ids(self) -> list[str]:
        return [row[0] for row in self.conn.execute("SELECT id FROM pull_requests WHERE tracked = 1")]

    def _needs_detail(self, item: Found) -> bool:
        row = self.conn.execute(
            "SELECT detail_updated_at FROM pull_requests WHERE id = ?", (item.id,)
        ).fetchone()
        if row is None or row["detail_updated_at"] is None or item.updated_at is None:
            return True
        return row["detail_updated_at"] != item.updated_at

    # -------------------------------------------------------------- details

    def _fetch_details(self, ids: list[str], found: dict[str, Found]) -> list[str]:
        fetched: list[str] = []
        for batch in _chunks(ids, DETAIL_BATCH):
            for node in self._detail_nodes(batch):
                reasons = found[node["id"]].reasons if node["id"] in found else set()
                self._store_pr(node, reasons)
                fetched.append(node["id"])
            self.conn.commit()
            if len(ids) > DETAIL_BATCH:
                self.log(f"  details: {len(fetched)} of {len(ids)}")
        return fetched

    def _detail_nodes(self, ids: list[str]) -> list[dict]:
        """Fetch details for a batch, falling back to one at a time if the batch fails."""
        try:
            result = self.gh.query(queries.PR_DETAILS, {"ids": ids})
        except GitHubError as error:
            if len(ids) == 1:
                self._warn(f"Could not fetch details for one pull request: {error}")
                return []
            nodes: list[dict] = []
            for pr_id in ids:
                nodes.extend(self._detail_nodes([pr_id]))
            return nodes
        self._note_errors(result.errors, "pull request details")
        return [
            node
            for node in result.data["nodes"]
            if node and node.get("__typename") == "PullRequest"
        ]

    def _store_pr(self, pr: dict, reasons: set[str]) -> None:
        conn = self.conn
        pr_id = pr["id"]
        repo = pr["repository"]["nameWithOwner"]
        last_commit = (pr["commits"]["nodes"] or [None])[-1]
        commit = last_commit["commit"] if last_commit else None
        review = pr.get("viewerLatestReview") or {}
        stack = pr.get("stack")
        entry = pr.get("stackEntry") or {}

        upsert(
            conn,
            "pull_requests",
            "id",
            {
                "id": pr_id,
                "repo": repo,
                "number": pr["number"],
                "title": pr["title"],
                "url": pr["url"],
                "author": _login(pr.get("author")),
                "state": pr["prState"],
                "is_draft": int(pr["isDraft"]),
                "is_sensitive": int(self._is_sensitive(repo, pr["repository"]["isPrivate"])),
                "created_at": pr["createdAt"],
                "updated_at": pr["updatedAt"],
                "closed_at": pr["closedAt"],
                "merged_at": pr["mergedAt"],
                "base_ref": pr["baseRefName"],
                "head_ref": pr["headRefName"],
                "head_sha": pr["headRefOid"],
                "default_branch": (pr["repository"].get("defaultBranchRef") or {}).get("name"),
                "is_cross_repository": int(pr["isCrossRepository"]),
                "additions": pr["additions"],
                "deletions": pr["deletions"],
                "changed_files": pr["changedFiles"],
                "body": pr["body"],
                "milestone": (pr.get("milestone") or {}).get("title"),
                "review_decision": pr["reviewDecision"],
                "mergeable": pr["mergeable"],
                "ci_state": _ci_state(commit),
                "commit_count": pr["commits"]["totalCount"],
                "last_commit_at": commit["committedDate"] if commit else None,
                "viewer_is_author": int(pr["viewerDidAuthor"]),
                "viewer_request": self._viewer_request(pr, reasons),
                "viewer_review_state": review.get("reviewState"),
                "viewer_review_at": review.get("submittedAt"),
                "viewer_review_sha": (review.get("reviewCommit") or {}).get("oid"),
                "viewer_pending_at": _pending_at(pr),
                "viewer_pending_body": _pending_body(pr),
                "stack_id": stack["id"] if stack else None,
                "stack_number": stack["number"] if stack else None,
                "stack_position": entry.get("position"),
                "stack_size": stack["size"] if stack else None,
                "detail_updated_at": pr["updatedAt"],
                "synced_at": self.now,
            },
        )

        conn.execute("DELETE FROM pr_labels WHERE pr_id = ?", (pr_id,))
        conn.executemany(
            "INSERT OR IGNORE INTO pr_labels (pr_id, name, color) VALUES (?, ?, ?)",
            [(pr_id, label["name"], label["color"]) for label in pr["labels"]["nodes"] if label],
        )

        conn.execute("DELETE FROM pr_review_requests WHERE pr_id = ?", (pr_id,))
        for request in pr["reviewRequests"]["nodes"]:
            reviewer = _reviewer(request and request.get("requestedReviewer"))
            if reviewer:
                conn.execute(
                    "INSERT OR IGNORE INTO pr_review_requests (pr_id, reviewer, kind) VALUES (?, ?, ?)",
                    (pr_id, *reviewer),
                )

        conn.execute("DELETE FROM pr_reviews WHERE pr_id = ?", (pr_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO pr_reviews (pr_id, author, state, submitted_at, is_bot) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (
                    pr_id,
                    _login(item.get("author")) or "ghost",
                    item["reviewState"],
                    item["submittedAt"],
                    int(_is_bot(item.get("author"))),
                )
                for item in pr["latestOpinionatedReviews"]["nodes"]
                if item
            ],
        )

        conn.execute("DELETE FROM pr_threads WHERE pr_id = ?", (pr_id,))
        for thread in pr["reviewThreads"]["nodes"]:
            if thread:
                self._store_thread(pr_id, thread)

        conn.execute("DELETE FROM pr_issue_links WHERE pr_id = ? AND kind = 'closing'", (pr_id,))
        for issue in pr["closingIssuesReferences"]["nodes"]:
            issue_id = self._store_issue(issue) if issue else None
            if issue_id:
                self._link_issue(pr_id, issue_id, "closing")

        conn.execute("DELETE FROM pr_issue_links WHERE pr_id = ? AND kind = 'mentioned_by'", (pr_id,))
        conn.execute("DELETE FROM pr_relations WHERE to_pr = ? AND kind = 'crossref'", (pr_id,))
        self._forget_events(pr_id, pr["timelineItems"])
        for item in pr["timelineItems"]["nodes"] + pr["crossReferences"]["nodes"]:
            if item:
                self._store_event(pr_id, item)

        self._store_stack(pr_id, stack)

    def _viewer_request(self, pr: dict, reasons: set[str]) -> str | None:
        for request in pr["reviewRequests"]["nodes"]:
            reviewer = (request or {}).get("requestedReviewer") or {}
            if reviewer.get("login", "").lower() == self.viewer.lower():
                return "direct"
        # The search matched "review requested from me", but not by name: it came through a team.
        return "team" if "review_requested" in reasons else None

    def _store_thread(self, pr_id: str, thread: dict) -> None:
        opening = (thread["opening"]["nodes"] or [None])[0] or {}
        recent = [comment for comment in thread["recent"]["nodes"] if comment]
        people = [comment for comment in recent if not _is_bot(comment.get("author"))]
        last = people[-1] if people else {}
        upsert(
            self.conn,
            "pr_threads",
            "id",
            {
                "id": thread["id"],
                "pr_id": pr_id,
                "path": thread["path"],
                "line": thread["line"],
                "is_resolved": int(thread["isResolved"]),
                "is_outdated": int(thread["isOutdated"]),
                "comment_count": thread["recent"]["totalCount"],
                "started_by": _login(opening.get("author")),
                "started_by_bot": int(_is_bot(opening.get("author"))),
                "started_at": opening.get("createdAt"),
                "last_author": _login(last.get("author")),
                "last_comment_at": last.get("createdAt"),
                "recent_comments": json.dumps(
                    [
                        {
                            "author": _login(comment.get("author")),
                            "bot": _is_bot(comment.get("author")),
                            "at": comment["createdAt"],
                            "url": comment["url"],
                            "body": (comment["body"] or "")[:BODY_LIMIT],
                        }
                        for comment in recent
                    ]
                ),
            },
        )

    def _forget_events(self, pr_id: str, timeline: dict) -> None:
        """Drop cached timeline rows that the fresh timeline replaces.

        GitHub removes items from a timeline: a force-push discards commits, and
        comments get deleted. When the whole timeline was fetched, the cache is
        simply rebuilt. When only the newest part was, everything from that part's
        start onward is rebuilt, and the commits are too, since a rebase re-dates them.
        """
        conn = self.conn
        conn.execute("DELETE FROM pr_events WHERE pr_id = ? AND kind = 'cross_referenced'", (pr_id,))
        fetched = [item for item in timeline["nodes"] if item]
        if timeline["totalCount"] <= len(fetched):
            conn.execute("DELETE FROM pr_events WHERE pr_id = ?", (pr_id,))
            return
        times = [item.get("submittedAt") or item.get("createdAt") for item in fetched]
        oldest = min((time for time in times if time), default=None)
        conn.execute("DELETE FROM pr_events WHERE pr_id = ? AND kind = 'commit'", (pr_id,))
        if oldest:
            conn.execute("DELETE FROM pr_events WHERE pr_id = ? AND created_at >= ?", (pr_id, oldest))

    def _store_event(self, pr_id: str, item: dict) -> None:
        kind = EVENT_KINDS.get(item["__typename"])
        if kind is None or not item.get("id"):
            return
        if kind == "review" and item["reviewState"] == "PENDING":
            return  # the viewer's own unsubmitted review; tracked on the pull request row instead
        who = item.get("actor") or item.get("author")
        actor, actor_is_bot = _login(who), _is_bot(who)
        created_at = item.get("createdAt")
        state = body = url = None
        extra: dict = {}

        if kind == "comment":
            body, url = item["body"], item["url"]
        elif kind == "review":
            state, body, url = item["reviewState"], item["body"], item["url"]
            created_at = item["submittedAt"] or item["createdAt"]
            extra = {
                "commit": (item.get("reviewCommit") or {}).get("oid"),
                "inline_comments": item["comments"]["totalCount"],
            }
        elif kind == "commit":
            commit = item["prCommit"]
            author = commit.get("author") or {}
            actor = _login(author.get("user")) or author.get("name")
            actor_is_bot = (actor or "").endswith("[bot]")
            created_at = commit["committedDate"]
            body = commit["messageHeadline"]
            extra = {"oid": commit["oid"]}
        elif kind in ("review_requested", "review_request_removed"):
            reviewer = _reviewer(item.get("requestedReviewer"))
            extra = {"reviewer": reviewer[0], "reviewer_kind": reviewer[1]} if reviewer else {}
        elif kind == "force_pushed":
            extra = {"after": (item.get("afterCommit") or {}).get("oid")}
        elif kind in ("labeled", "unlabeled"):
            extra = {"label": (item.get("label") or {}).get("name")}
        elif kind == "cross_referenced":
            extra = self._store_cross_reference(pr_id, item)
            if extra is None:
                return

        if not created_at:
            return
        upsert(
            self.conn,
            "pr_events",
            "id",
            {
                "id": item["id"],
                "pr_id": pr_id,
                "kind": kind,
                "actor": actor,
                "actor_is_bot": int(actor_is_bot),
                "created_at": created_at,
                "state": state,
                "body": body[:BODY_LIMIT] if body else body,
                "url": url,
                "extra": json.dumps(extra) if extra else None,
            },
        )

    def _store_cross_reference(self, pr_id: str, item: dict) -> dict | None:
        """Record that an issue or another pull request mentions this one."""
        source = item.get("source") or {}
        if source.get("__typename") == "Issue":
            issue_id = self._store_issue(source)
            if not issue_id:
                return None
            self._link_issue(pr_id, issue_id, "mentioned_by")
        elif source.get("__typename") == "PullRequest":
            source_id = self._store_stub(source)
            if not source_id or source_id == pr_id:
                return None
            self._relate(source_id, pr_id, "crossref")
        else:
            return None
        return {
            "source_type": source["__typename"],
            "source": f"{source['repository']['nameWithOwner']}#{source['number']}",
            "will_close": bool(item.get("willCloseTarget")),
        }

    def _store_stack(self, pr_id: str, stack: dict | None) -> None:
        """Record GitHub's native stack: every member, and which sits on which."""
        conn = self.conn
        if not stack:
            conn.execute(
                "DELETE FROM pr_relations WHERE kind = 'stack_native' AND (from_pr = ? OR to_pr = ?)",
                (pr_id, pr_id),
            )
            return
        members: list[tuple[int, str]] = []
        for entry in stack["entries"]["nodes"]:
            if not entry or not entry.get("pullRequest"):
                continue
            member_id = self._store_stub(entry["pullRequest"])
            if not member_id:
                continue
            members.append((entry["position"], member_id))
            conn.execute(
                "UPDATE pull_requests SET stack_id = ?, stack_number = ?, stack_position = ?, "
                "stack_size = ? WHERE id = ?",
                (stack["id"], stack["number"], entry["position"], stack["size"], member_id),
            )
        members.sort()
        for _, member_id in members:
            conn.execute(
                "DELETE FROM pr_relations WHERE kind = 'stack_native' AND (from_pr = ? OR to_pr = ?)",
                (member_id, member_id),
            )
        for (_, below), (_, above) in pairwise(members):
            self._relate(above, below, "stack_native")

    # ----------------------------------------------------------- small rows

    def _store_issue(self, issue: dict) -> str | None:
        repo = issue["repository"]["nameWithOwner"]
        sensitive = self._is_sensitive(repo, issue["repository"]["isPrivate"])
        if sensitive and not self.config.sensitive.track:
            return None
        summary = issue.get("subIssuesSummary") or {}
        upsert(
            self.conn,
            "issues",
            "id",
            {
                "id": issue["id"],
                "repo": repo,
                "number": issue["number"],
                "title": issue["title"],
                "url": issue["url"],
                "state": issue["issueState"],
                "issue_type": (issue.get("issueType") or {}).get("name"),
                "parent_id": (issue.get("parent") or {}).get("id"),
                "sub_issues_total": summary.get("total") or 0,
                "sub_issues_completed": summary.get("completed") or 0,
                "labels": json.dumps([label["name"] for label in issue["labels"]["nodes"] if label]),
                "is_sensitive": int(sensitive),
                "updated_at": issue["updatedAt"],
                "synced_at": self.now,
            },
        )
        return issue["id"]

    def _store_stub(self, pr: dict) -> str | None:
        """Record the basics of a pull request that a tracked one relates to."""
        repo = pr["repository"]["nameWithOwner"]
        sensitive = self._is_sensitive(repo, pr["repository"]["isPrivate"])
        if sensitive and not self.config.sensitive.track:
            return None
        upsert(
            self.conn,
            "pull_requests",
            "id",
            {
                "id": pr["id"],
                "repo": repo,
                "number": pr["number"],
                "title": pr["title"],
                "url": pr["url"],
                "author": _login(pr.get("author")),
                "state": pr["prState"],
                "is_draft": int(pr["isDraft"]),
                "is_sensitive": int(sensitive),
                "updated_at": pr["updatedAt"],
                "base_ref": pr["baseRefName"],
                "head_ref": pr["headRefName"],
                "default_branch": (pr["repository"].get("defaultBranchRef") or {}).get("name"),
                "is_cross_repository": int(pr["isCrossRepository"]),
            },
        )
        return pr["id"]

    def _link_issue(self, pr_id: str, issue_id: str, kind: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO pr_issue_links (pr_id, issue_id, kind) VALUES (?, ?, ?)",
            (pr_id, issue_id, kind),
        )

    def _relate(self, from_pr: str, to_pr: str, kind: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO pr_relations (from_pr, to_pr, kind) VALUES (?, ?, ?)",
            (from_pr, to_pr, kind),
        )

    def _mark_tracked(self, found: dict[str, Found], untracked: list[str]) -> None:
        conn = self.conn
        for item in found.values():
            values: dict = {
                "tracked": 1,
                "tracked_because": json.dumps(sorted(item.reasons)),
                "synced_at": self.now,
            }
            if item.light:
                last = (item.light["commits"]["nodes"] or [None])[-1]
                values.update(
                    state=item.light["prState"],
                    is_draft=int(item.light["isDraft"]),
                    review_decision=item.light["reviewDecision"],
                    ci_state=_ci_state(last["commit"] if last else None),
                    viewer_pending_at=_pending_at(item.light),
                    viewer_pending_body=_pending_body(item.light),
                )
            assignments = ", ".join(f"{column} = ?" for column in values)
            conn.execute(
                f"UPDATE pull_requests SET {assignments} WHERE id = ?", [*values.values(), item.id]
            )
        conn.executemany(
            "UPDATE pull_requests SET tracked = 0 WHERE id = ?", [(pr_id,) for pr_id in untracked]
        )

    # --------------------------------------------------------------- issues

    def _fetch_missing_issues(self) -> None:
        """Fetch the ancestors of known issues, so each can be traced up to its epic."""
        conn = self.conn
        cutoff = (_now() - ISSUE_REFRESH_AFTER).strftime(TIME_FORMAT)
        pending = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM issues WHERE (synced_at IS NULL OR synced_at < ?) AND id IN "
                "(SELECT parent_id FROM issues WHERE parent_id IS NOT NULL)",
                (cutoff,),
            )
        ]
        unreachable: set[str] = set()
        for _ in range(MAX_EPIC_DEPTH + 2):
            missing = [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT parent_id FROM issues WHERE parent_id IS NOT NULL "
                    "AND parent_id NOT IN (SELECT id FROM issues)"
                )
            ]
            wanted = [i for i in dict.fromkeys(pending + missing) if i not in unreachable]
            pending = []
            if not wanted:
                return
            for batch in _chunks(wanted, ISSUE_BATCH):
                result = self.gh.query(queries.ISSUES_BY_ID, {"ids": batch})
                returned = set()
                for issue in result.data["nodes"]:
                    if issue and issue.get("__typename") == "Issue" and self._store_issue(issue):
                        returned.add(issue["id"])
                unreachable.update(set(batch) - returned)

    # ------------------------------------------------------------- mentions

    def _resolve_mentions(self, pr_ids: list[str]) -> None:
        """Turn references in descriptions into links to issues and other pull requests."""
        conn = self.conn
        per_pr: dict[str, list[Ref]] = {}
        wanted: dict[str, Ref] = {}
        for pr_id in pr_ids:
            pr = conn.execute(
                "SELECT repo, number, author, body FROM pull_requests WHERE id = ?", (pr_id,)
            ).fetchone()
            if pr is None:
                continue
            texts = [pr["body"] or ""]
            if pr["author"]:
                texts += [
                    row["body"] or ""
                    for row in conn.execute(
                        "SELECT body FROM pr_events WHERE pr_id = ? AND kind = 'comment' "
                        "AND actor = ? ORDER BY created_at",
                        (pr_id, pr["author"]),
                    )
                ]
            refs = [
                ref
                for ref in find_refs("\n\n".join(texts), pr["repo"])
                if not (ref.repo.lower() == pr["repo"].lower() and ref.number == pr["number"])
            ]
            per_pr[pr_id] = refs
            for ref in refs:
                wanted.setdefault(ref.key, ref)

        resolved = self._resolve_refs(list(wanted.values()))

        for pr_id, refs in per_pr.items():
            conn.execute("DELETE FROM pr_issue_links WHERE pr_id = ? AND kind = 'mention'", (pr_id,))
            conn.execute(
                "DELETE FROM pr_relations WHERE from_pr = ? AND kind IN ('mention', 'depends_on')",
                (pr_id,),
            )
            for ref in refs:
                target = resolved.get(ref.key)
                if target is None:
                    continue
                target_kind, target_id = target
                if target_kind == "issue":
                    self._link_issue(pr_id, target_id, "mention")
                elif target_id != pr_id:
                    self._relate(pr_id, target_id, "depends_on" if ref.depends else "mention")

    def _resolve_refs(self, refs: list[Ref]) -> dict[str, tuple[str, str] | None]:
        """Say whether each reference is an issue or a pull request, asking GitHub only when needed."""
        conn = self.conn
        resolved: dict[str, tuple[str, str] | None] = {}
        unknown: list[Ref] = []
        cutoff = (_now() - MISSING_REF_TTL).strftime(TIME_FORMAT)
        for ref in refs:
            row = conn.execute(
                "SELECT id FROM pull_requests WHERE repo = ? COLLATE NOCASE AND number = ?",
                (ref.repo, ref.number),
            ).fetchone()
            if row:
                resolved[ref.key] = ("pr", row["id"])
                continue
            row = conn.execute(
                "SELECT id FROM issues WHERE repo = ? COLLATE NOCASE AND number = ?",
                (ref.repo, ref.number),
            ).fetchone()
            if row:
                resolved[ref.key] = ("issue", row["id"])
                continue
            missing = conn.execute(
                "SELECT 1 FROM lookups WHERE kind = 'ref' AND key = ? AND checked_at > ?",
                (ref.key, cutoff),
            ).fetchone()
            if missing:
                resolved[ref.key] = None
            else:
                unknown.append(ref)

        for batch in _chunks(unknown, LOOKUP_BATCH):
            result = self.gh.query(
                queries.issue_or_pr_lookup([(ref.owner, ref.name, ref.number) for ref in batch])
            )
            for index, ref in enumerate(batch):
                node = (result.data.get(f"r{index}") or {}).get("issueOrPullRequest") or {}
                target: tuple[str, str] | None = None
                if node.get("__typename") == "Issue":
                    issue_id = self._store_issue(node)
                    target = ("issue", issue_id) if issue_id else None
                elif node.get("__typename") == "PullRequest":
                    stub_id = self._store_stub(node)
                    target = ("pr", stub_id) if stub_id else None
                if target is None:
                    self._remember_lookup("ref", ref.key)
                resolved[ref.key] = target
        return resolved

    # ------------------------------------------------------- mentions of you

    def _sync_mentions_of_you(self) -> None:
        """Find the issues and pull requests that mentioned you or your teams lately, and read those that changed.

        A failure here is a warning: the list of pull requests is fetched and stands without it.
        """
        settings = self.config.mentions
        conn = self.conn
        if not settings.enabled:
            dropped = conn.execute("DELETE FROM mentions").rowcount
            conn.execute("DELETE FROM mention_threads")
            self.stats.mentions_dropped += dropped
            return
        since = mentions.window_start(self.config)
        try:
            teams = self._viewer_teams() if settings.teams else []
            found: dict[str, str | None] = {}
            for query in self._mention_queries(teams, since[:10]):
                for node in self._search_mentions(query):
                    repo = node["repository"]["nameWithOwner"]
                    if self.config.track.is_excluded(repo):
                        continue
                    if not self.config.sensitive.track and self._is_sensitive(repo, node["repository"]["isPrivate"]):
                        continue
                    found[node["id"]] = node.get("updatedAt")
            known = dict(conn.execute("SELECT id, updated_at FROM mention_threads").fetchall())
            stale = [thread_id for thread_id, updated in found.items() if updated is None or known.get(thread_id) != updated]
            for batch in _chunks(stale, MENTION_BATCH):
                result = self.gh.query(queries.MENTION_THREADS, {"ids": batch})
                self._note_errors(result.errors, "reading mentions of you")
                for node in result.data.get("nodes") or []:
                    if node and node.get("__typename") in ("Issue", "PullRequest"):
                        self._store_mention_thread(node, teams, since)
                conn.commit()
        except GitHubError as error:
            self._warn(f"Could not look for mentions of you: {error}")
            return
        # Every search answered, so a thread it no longer finds has had nothing happen in the window: forget it.
        gone = [thread_id for thread_id in known if thread_id not in found]
        for batch in _chunks(gone, 500):
            marks = ", ".join("?" for _ in batch)
            self.stats.mentions_dropped += conn.execute(f"DELETE FROM mentions WHERE thread_id IN ({marks})", batch).rowcount
            conn.execute(f"DELETE FROM mention_threads WHERE id IN ({marks})", batch)
        self.stats.mentions_dropped += conn.execute("DELETE FROM mentions WHERE created_at < ?", (since,)).rowcount

    def _viewer_teams(self) -> list[str]:
        """Your teams, as 'org/slug'. An organization that will not say (it wants single sign-on for this token,
        say) is left out without a word: mentions of its teams could not be searched for either."""
        result = self.gh.query(queries.VIEWER_TEAMS, {"login": self.viewer})
        teams = set()
        organizations = ((result.data.get("viewer") or {}).get("organizations") or {}).get("nodes") or []
        for organization in organizations:
            for team in ((organization or {}).get("teams") or {}).get("nodes") or []:
                if team and team.get("combinedSlug"):
                    teams.add(team["combinedSlug"])
        return sorted(teams)

    @staticmethod
    def _mention_queries(teams: list[str], since: str) -> list[str]:
        """The searches for mentions: you, and your teams a few at a time, each with what changed since `since`."""
        if not teams:
            return [f"mentions:@me updated:>={since}"]
        queries_ = []
        for index, batch in enumerate(_chunks(teams, TEAMS_PER_SEARCH)):
            terms = (["mentions:@me"] if index == 0 else []) + [f"team:{team}" for team in batch]
            queries_.append(f"({' OR '.join(terms)}) updated:>={since}")
        return queries_

    def _search_mentions(self, query: str) -> Iterator[dict]:
        after = None
        while True:
            result = self.gh.query(queries.SEARCH_MENTIONS, {"query": query, "after": after})
            self._note_errors(result.errors, "the search for mentions of you")
            search = result.data["search"]
            for node in search["nodes"]:
                if node and node.get("id") and node.get("repository"):
                    yield node
            if not search["pageInfo"]["hasNextPage"]:
                return
            after = search["pageInfo"]["endCursor"]

    def _store_mention_thread(self, node: dict, teams: list[str], since: str) -> None:
        """Keep a thread that mentions you, and its mentions of you in the window.

        Each mention keeps when this machine first found it, which is what makes it new in the list.
        """
        conn = self.conn
        is_pr = node["__typename"] == "PullRequest"
        repo = node["repository"]["nameWithOwner"]
        upsert(
            conn,
            "mention_threads",
            "id",
            {
                "id": node["id"],
                "kind": "pr" if is_pr else "issue",
                "repo": repo,
                "number": node["number"],
                "title": node.get("title") or "",
                "url": node.get("url") or "",
                "state": (node.get("prState") if is_pr else node.get("issueState")) or "OPEN",
                "is_draft": int(bool(node.get("isDraft"))),
                "author": _login(node.get("author")),
                "is_sensitive": int(self._is_sensitive(repo, node["repository"]["isPrivate"])),
                "viewer_is_author": int(bool(node.get("viewerDidAuthor")) or (_login(node.get("author")) or "").lower() == self.viewer.lower()),
                "can_request": int(mentions.can_request(node)),
                "updated_at": node.get("updatedAt"),
                "read_at": self.now,
            },
        )
        found = mentions.mentions_in(node, self.viewer, teams, self.config.status.bots, since)
        first_found = dict(conn.execute("SELECT id, found_at FROM mentions WHERE thread_id = ?", (node["id"],)).fetchall())
        conn.execute("DELETE FROM mentions WHERE thread_id = ?", (node["id"],))
        self.stats.mentions_dropped += len(set(first_found) - {mention.id for mention in found})
        conn.executemany(
            "INSERT OR REPLACE INTO mentions (id, thread_id, actor, created_at, found_at, place, path, url, whom, excerpt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (mention.id, node["id"], mention.actor, mention.created_at, first_found.get(mention.id, self.now),
                 mention.place, mention.path, mention.url, mention.whom, mention.excerpt)
                for mention in found
            ],
        )
        self.stats.mentions_read += 1

    # ------------------------------------------------------------- branches

    def _link_branches(self, *, full: bool) -> None:
        """Find pull requests stacked by branch: one targets the branch another was opened from."""
        conn = self.conn
        cutoff = "" if full else (_now() - BRANCH_LOOKUP_TTL).strftime(TIME_FORMAT)
        chain: set[str] = set()

        for _ in range(MAX_BRANCH_ROUNDS):
            requests: dict[tuple[str, str, str], None] = {}
            rows = conn.execute(
                "SELECT id, repo, base_ref, head_ref, default_branch, is_cross_repository, tracked "
                "FROM pull_requests WHERE state = 'OPEN'"
            ).fetchall()
            for pr in rows:
                if not pr["tracked"] and pr["id"] not in chain:
                    continue
                base, head, default = pr["base_ref"], pr["head_ref"], pr["default_branch"]
                if base and default and base != default and not self._branch_owner(pr["repo"], base, pr["id"]):
                    requests[("head", pr["repo"], base)] = None
                if head and not pr["is_cross_repository"]:
                    requests[("base", pr["repo"], head)] = None

            todo = [
                request
                for request in requests
                if not conn.execute(
                    "SELECT 1 FROM lookups WHERE kind = ? AND key = ? AND checked_at > ?",
                    (f"branch_{request[0]}", f"{request[1]}@{request[2]}", cutoff),
                ).fetchone()
            ]
            if not todo:
                break
            for batch in _chunks(todo, LOOKUP_BATCH):
                documents = []
                for direction, repo, branch in batch:
                    owner, _, name = repo.partition("/")
                    documents.append((owner, name, direction, branch))
                result = self.gh.query(queries.branch_lookup(documents))
                self._note_errors(result.errors, "branch lookups")
                for index, (direction, repo, branch) in enumerate(batch):
                    self._remember_lookup(f"branch_{direction}", f"{repo}@{branch}")
                    connection = (result.data.get(f"b{index}") or {}).get("pullRequests") or {}
                    for node in connection.get("nodes") or []:
                        stub_id = self._store_stub(node) if node else None
                        if stub_id:
                            chain.add(stub_id)

        conn.execute("DELETE FROM pr_relations WHERE kind = 'base_branch'")
        rows = conn.execute(
            "SELECT id, repo, base_ref FROM pull_requests WHERE state = 'OPEN' "
            "AND base_ref IS NOT NULL AND default_branch IS NOT NULL AND base_ref != default_branch"
        ).fetchall()
        for pr in rows:
            owner_id = self._branch_owner(pr["repo"], pr["base_ref"], pr["id"])
            if owner_id:
                self._relate(pr["id"], owner_id, "base_branch")

    def _branch_owner(self, repo: str, branch: str, exclude: str) -> str | None:
        """Return the open pull request, in the same repository, that was opened from `branch`."""
        row = self.conn.execute(
            "SELECT id FROM pull_requests WHERE repo = ? AND head_ref = ? AND state = 'OPEN' "
            "AND is_cross_repository = 0 AND id != ? ORDER BY updated_at DESC LIMIT 1",
            (repo, branch, exclude),
        ).fetchone()
        return row["id"] if row else None

    # ---------------------------------------------------------------- misc

    def _remember_lookup(self, kind: str, key: str) -> None:
        self.conn.execute(
            "INSERT INTO lookups (kind, key, checked_at) VALUES (?, ?, ?) "
            "ON CONFLICT (kind, key) DO UPDATE SET checked_at = excluded.checked_at",
            (kind, key, self.now),
        )

    def _note_errors(self, errors: list[dict], context: str) -> None:
        for error in errors:
            if error.get("type") == "NOT_FOUND":
                continue
            self._warn(f"GitHub reported a problem during {context}: {error.get('message', error)}")

    def _warn(self, message: str) -> None:
        if message not in self.stats.warnings:
            self.stats.warnings.append(message)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _shown(row: sqlite3.Row) -> dict:
    """A pull request's row, but for when it was last synced, which nothing shows."""
    return {key: row[key] for key in row.keys() if key != "synced_at"}


def _chunks(items: list, size: int) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _login(actor: dict | None) -> str | None:
    return actor.get("login") if actor else None


def _is_bot(actor: dict | None) -> bool:
    if not actor:
        return False
    return actor.get("__typename") == "Bot" or (actor.get("login") or "").endswith("[bot]")


def _reviewer(reviewer: dict | None) -> tuple[str, str] | None:
    """Return (name, kind) for a requested reviewer, where kind is 'user' or 'team'."""
    if not reviewer:
        return None
    if reviewer.get("__typename") == "Team":
        organization = (reviewer.get("organization") or {}).get("login")
        slug = reviewer.get("slug")
        return (f"{organization}/{slug}" if organization else slug, "team") if slug else None
    login = reviewer.get("login")
    return (login, "user") if login else None


def _pending_at(pr: dict) -> str | None:
    """When the viewer started a review they have not yet submitted, if they have one."""
    nodes = [node for node in (pr.get("pendingReviews") or {}).get("nodes") or [] if node]
    return nodes[0]["createdAt"] if nodes else None


def _pending_body(pr: dict) -> str | None:
    """What the viewer's unsubmitted review says so far, if they have one."""
    nodes = [node for node in (pr.get("pendingReviews") or {}).get("nodes") or [] if node]
    return nodes[0].get("body") if nodes else None


def _ci_state(commit: dict | None) -> str | None:
    rollup = (commit or {}).get("statusCheckRollup")
    return rollup["state"] if rollup else None
