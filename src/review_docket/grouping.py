"""Group pull requests by epic, by stack and by security advisory, from what the sync stored."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass

# Relations that say one pull request sits on top of another, in that order.
ORDERED_KINDS = {"stack_native", "base_branch", "depends_on"}
# Relations that only say two pull requests mention each other.
LOOSE_KINDS = {"mention", "crossref"}
FORMAL_LINKS = {"closing"}


# GitHub gives a security advisory a private fork to work out its fix in, and names the fork
# after the repository and the advisory: owner/repo-ghsa-xxxx-xxxx-xxxx.
ADVISORY_FORK = re.compile(r"(?P<repo>.+)-ghsa-(?P<rest>[0-9a-z]{4}(?:-[0-9a-z]{4}){2})", re.IGNORECASE)


@dataclass(frozen=True)
class Advisory:
    """A security advisory, as far as the name of its private fork tells."""

    id: str        # as GitHub writes it: GHSA-xxxx-xxxx-xxxx
    repo: str      # the repository the advisory is for

    @property
    def key(self) -> str:
        """A handle that does not give the advisory away.

        It is what a page carries for the group, and what a browser remembers a folded group
        by, so it has to be safe to leave lying about while the advisory's name is masked.
        Too short to be worked back to the one advisory it came from, it is still the same
        every time, so a group stays folded whether or not names are on show.
        """
        return "advisory-" + hashlib.sha256(self.id.encode()).hexdigest()[:10]


def advisory_of(repo: str) -> Advisory | None:
    """The security advisory a repository was made for, if it is an advisory's private fork."""
    found = ADVISORY_FORK.fullmatch(repo)
    if found is None:
        return None
    return Advisory(id=f"GHSA-{found['rest'].lower()}", repo=found["repo"])


@dataclass(frozen=True)
class Issue:
    id: str
    repo: str
    number: int
    title: str
    url: str
    state: str | None
    parent_id: str | None
    sub_issues_total: int
    sub_issues_completed: int
    is_sensitive: bool

    @property
    def ref(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass(frozen=True)
class EpicLink:
    """A pull request's place under an epic."""

    epic: Issue              # the top of the hierarchy
    chain: tuple[Issue, ...]  # from the linked issue up to the epic, inclusive
    inferred: bool           # True when the link is a mention, not a formal link

    @property
    def via(self) -> Issue:
        return self.chain[0]


@dataclass(frozen=True)
class RelatedGroup:
    """Pull requests that belong together: a stack (ordered) or a set (unordered)."""

    kind: str                 # 'stack' or 'set'
    members: tuple[str, ...]  # pull request IDs; for a stack, bottom first
    loose: tuple[str, ...]    # in a stack: joined only by a mention, so with no position
    edge_kinds: frozenset[str]

    @property
    def everyone(self) -> tuple[str, ...]:
        return self.members + self.loose


def load_issues(conn: sqlite3.Connection) -> dict[str, Issue]:
    return {
        row["id"]: Issue(
            id=row["id"],
            repo=row["repo"],
            number=row["number"],
            title=row["title"],
            url=row["url"],
            state=row["state"],
            parent_id=row["parent_id"],
            sub_issues_total=row["sub_issues_total"],
            sub_issues_completed=row["sub_issues_completed"],
            is_sensitive=bool(row["is_sensitive"]),
        )
        for row in conn.execute("SELECT * FROM issues")
    }


def chain_to_epic(issue: Issue, issues: dict[str, Issue]) -> tuple[Issue, ...] | None:
    """Return the path from `issue` up to its epic, or None if it is not part of one.

    An epic is an issue with sub-issues. An issue with neither a known parent nor
    sub-issues of its own is just an issue.
    """
    chain = [issue]
    seen = {issue.id}
    current = issue
    while current.parent_id and current.parent_id in issues and current.parent_id not in seen:
        current = issues[current.parent_id]
        seen.add(current.id)
        chain.append(current)
    if len(chain) == 1 and issue.sub_issues_total == 0:
        return None
    return tuple(chain)


def epics_by_pr(conn: sqlite3.Connection) -> dict[str, list[EpicLink]]:
    """Map each pull request to the epics it falls under.

    Formal links win: mentions are only consulted for a pull request that no
    formal link places under an epic, and what they yield is marked as inferred.
    """
    issues = load_issues(conn)
    links: dict[str, list[tuple[str, str]]] = {}
    for row in conn.execute("SELECT pr_id, issue_id, kind FROM pr_issue_links"):
        links.setdefault(row["pr_id"], []).append((row["issue_id"], row["kind"]))

    result: dict[str, list[EpicLink]] = {}
    for pr_id, pr_links in links.items():
        formal = _epic_links(pr_links, issues, formal=True)
        chosen = formal or _epic_links(pr_links, issues, formal=False)
        if chosen:
            result[pr_id] = chosen
    return result


def _epic_links(
    pr_links: list[tuple[str, str]], issues: dict[str, Issue], *, formal: bool
) -> list[EpicLink]:
    found: dict[str, EpicLink] = {}
    for issue_id, kind in pr_links:
        if (kind in FORMAL_LINKS) != formal or issue_id not in issues:
            continue
        chain = chain_to_epic(issues[issue_id], issues)
        if chain is None:
            continue
        epic = chain[-1]
        existing = found.get(epic.id)
        # Prefer the most specific path to the same epic.
        if existing is None or len(chain) > len(existing.chain):
            found[epic.id] = EpicLink(epic=epic, chain=chain, inferred=not formal)
    return sorted(found.values(), key=lambda link: (link.epic.repo, link.epic.number))


def related_groups(conn: sqlite3.Connection) -> list[RelatedGroup]:
    """Find stacks and cross-repository sets among open pull requests.

    Only groups with at least one tracked pull request are returned. Mentions
    between pull requests in the same repository are too common to mean much, so
    a loose relation only joins pull requests from different repositories.
    """
    prs = {
        row["id"]: row
        for row in conn.execute(
            "SELECT id, repo, number, tracked FROM pull_requests WHERE state = 'OPEN'"
        )
    }
    edges: list[tuple[str, str, str]] = []
    for row in conn.execute("SELECT from_pr, to_pr, kind FROM pr_relations"):
        upper, lower, kind = row["from_pr"], row["to_pr"], row["kind"]
        if upper not in prs or lower not in prs or upper == lower:
            continue
        if kind in ORDERED_KINDS or (kind in LOOSE_KINDS and prs[upper]["repo"] != prs[lower]["repo"]):
            edges.append((upper, lower, kind))

    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for upper, lower, _ in edges:
        parent[find(upper)] = find(lower)

    components: dict[str, set[str]] = {}
    for node in parent:
        components.setdefault(find(node), set()).add(node)

    def sort_key(pr_id: str) -> tuple[str, int]:
        return (prs[pr_id]["repo"], prs[pr_id]["number"])

    groups = []
    for members in components.values():
        if len(members) < 2 or not any(prs[pr_id]["tracked"] for pr_id in members):
            continue
        member_edges = [edge for edge in edges if edge[0] in members]
        ordered = [(upper, lower) for upper, lower, kind in member_edges if kind in ORDERED_KINDS]
        positioned = {pr_id for edge in ordered for pr_id in edge} or members
        groups.append(
            RelatedGroup(
                kind="stack" if ordered else "set",
                members=tuple(_bottom_first(positioned, ordered, sort_key)),
                loose=tuple(sorted(members - positioned, key=sort_key)),
                edge_kinds=frozenset(kind for _, _, kind in member_edges),
            )
        )
    groups.sort(key=lambda group: sort_key(group.members[0]))
    return groups


def _bottom_first(members: set[str], ordered: list[tuple[str, str]], sort_key) -> list[str]:
    """Order pull requests so that each comes after the ones it sits on."""
    below: dict[str, set[str]] = {pr_id: set() for pr_id in members}
    for upper, lower in ordered:
        below[upper].add(lower)
    result: list[str] = []
    placed: set[str] = set()
    remaining = set(members)
    while remaining:
        ready = sorted((pr_id for pr_id in remaining if below[pr_id] <= placed), key=sort_key)
        if not ready:
            # A cycle ("A depends on B" and "B depends on A"): fall back to a stable order.
            ready = sorted(remaining, key=sort_key)[:1]
        for pr_id in ready:
            result.append(pr_id)
            placed.add(pr_id)
            remaining.discard(pr_id)
    return result
