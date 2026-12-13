"""Match your Claude Code sessions on this machine to the tracked pull requests that have none.

A session belongs to a pull request when what it did shows it, by any one of three signs. Each
is meant to be right when it says so, at the cost of missing some: a session that only
mentions a pull request, in Claude's words or in what a tool gave back, is not matched by that,
however few others it mentions.

- You named it: the pull request's address (https://github.com/owner/repo/pull/123, or
  owner/repo#123) is in something you typed in the session, and what you typed names no other
  tracked pull request. A prompt about two of them is about neither one alone.
- It opened it: the session ran `gh pr create`, or a GitHub tool that creates pull requests, and
  what came back is the pull request's address.
- It worked on its branch: the session was on the pull request's branch, in a folder named for
  its repository (a checkout of it, or a worktree inside one). Not a branch the pull request
  merges into, nor main or master, which every checkout has.

Claude Code also keeps in a transcript what it loaded into the session from elsewhere, such as
your instructions and memory files, and notes, summaries and helpers' work of its own. None of
that counts as anything you typed or anything the session did.

A match is either a review of the pull request or work on it. It is work when the session opened
the pull request, or when the pull request is yours: you do not review your own. Work does not
count as a review in hand, and so does not move a pull request into Your turn. Being on the
pull request's branch makes it neither: a reviewer checks out the branch to try it.

Every session on this machine is looked at, except those you took off the list in the app,
which stay off. Each transcript is read once, a line at a time, whatever its size, and only
the lines that could name a pull request are taken apart.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import claude
from .sessions import PullRequest

NOT_ITS_OWN = ("main", "master")      # branches every checkout has: being on one says nothing of a pull request
# A pull request's address, as a link or in GitHub's short form. Owner and repository go by any case, as on GitHub.
NAMED = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)|(?<![\w/.-])([\w.-]+/[\w.-]+)#(\d+)(?!\d)", re.IGNORECASE)
# The folder and branch an entry of a transcript was written in, and whether it is one of yours, read off the line
# as it is, without taking it apart: nearly every line has them, and most lines are long.
CWD = re.compile(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"')
BRANCH = re.compile(r'"gitBranch"\s*:\s*"((?:[^"\\]|\\.)*)"')
YOURS = re.compile(r'"type"\s*:\s*"user"')
# What opens a pull request: the GitHub command-line tool's way, and a GitHub tool's (an MCP server's) way.
OPENS = re.compile(r"\bgh\s+pr\s+create\b")
OPENS_TOOL = re.compile(r"create_pull_request", re.IGNORECASE)
# Why a session was matched to a pull request, in words.
REASONS = {
    "typed": "you named it in a prompt",
    "opened": "it opened this pull request",
    "branch": "it worked on its branch, in its repository's folder",
}


@dataclass
class Said:
    """What one session's transcript says that matching goes by."""

    typed: set[tuple[str, int]] = field(default_factory=set)      # pull requests named in what you typed
    opened: set[tuple[str, int]] = field(default_factory=set)     # pull requests it opened
    worked: set[tuple[str, str]] = field(default_factory=set)     # the folders it worked in, each with its branch


@dataclass(frozen=True)
class Match:
    pull: PullRequest
    session: claude.LocalSession
    reasons: tuple[str, ...]          # keys of REASONS

    @property
    def why(self) -> str:
        return "; ".join(REASONS[reason] for reason in self.reasons)

    def is_work(self, viewer: str) -> bool:
        """Whether the session is work on the pull request and not a review of it: it opened the pull request, or
        the pull request is `viewer`'s own."""
        return "opened" in self.reasons or bool(viewer) and self.pull.author.lower() == viewer.lower()


def names_in(text: str) -> set[tuple[str, int]]:
    """The pull requests a piece of text names, as (owner/repo in lower case, number)."""
    found = set()
    for found_match in NAMED.finditer(text):
        repo, number = found_match.group(1, 2) if found_match.group(1) else found_match.group(3, 4)
        found.add((repo.lower(), int(number)))
    return found


def read_said(path: Path) -> Said:
    """Read what a transcript says that matching goes by. A transcript that cannot be read says nothing."""
    said = Said()
    opening: set[str] = set()          # the tool calls that open a pull request, by id, whose answers are yet to come
    try:
        handle = path.open("rb")
    except OSError:
        return said
    with handle:
        for raw in handle:
            line = raw.decode("utf-8", "replace")
            folder, branch = CWD.search(line), BRANCH.search(line)
            if folder and branch:
                said.worked.add((_unquote(folder.group(1)), _unquote(branch.group(1))))
            if OPENS.search(line) or OPENS_TOOL.search(line):
                opening |= openings_in(_entry(line))
            if opening and "tool_use_id" in line:
                said.opened |= opened_in(_entry(line), opening)
            if YOURS.search(line) and ("/pull/" in line or "#" in line) and names_in(line):
                said.typed |= names_in(typed_in(_entry(line)))
    return said


def openings_in(entry: dict) -> set[str]:
    """The ids of the tool calls, in one entry of Claude's, that open a pull request: `gh pr create` run in a shell, or a
    GitHub tool that creates one. A helper's (subagent's) are its own."""
    if entry.get("type") != "assistant" or entry.get("isSidechain"):
        return set()
    content = entry["message"].get("content") if isinstance(entry.get("message"), dict) else None
    found = set()
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, dict) or block.get("type") != "tool_use" or not isinstance(block.get("id"), str):
            continue
        command = (block.get("input") or {}).get("command") if isinstance(block.get("input"), dict) else None
        if (isinstance(command, str) and OPENS.search(command)) or OPENS_TOOL.search(str(block.get("name") or "")):
            found.add(block["id"])
    return found


def opened_in(entry: dict, opening: set[str]) -> set[tuple[str, int]]:
    """The pull requests that tool calls opening one say they opened, in what they gave back in one entry."""
    if entry.get("type") != "user" or entry.get("isSidechain"):
        return set()
    content = entry["message"].get("content") if isinstance(entry.get("message"), dict) else None
    found = set()
    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("tool_use_id") in opening:
            if not block.get("is_error"):
                found |= names_in(json.dumps(block.get("content"), ensure_ascii=False))
    return found


def _entry(line: str) -> dict:
    """One line of a transcript, taken apart. A line that is not an entry is an empty one."""
    try:
        entry = json.loads(line)
    except ValueError:
        return {}
    return entry if isinstance(entry, dict) else {}


def typed_in(entry: dict) -> str:
    """What you typed, in one entry of a transcript: the words of a prompt of yours, and nothing a tool gave back.

    Claude Code also files a few things it wrote itself as yours: notes it adds (meta), the summary
    it writes when it compacts a conversation, and a helper's (subagent's) work. None of those count.
    """
    if not isinstance(entry, dict) or entry.get("type") != "user":
        return ""
    if entry.get("isMeta") or entry.get("isCompactSummary") or entry.get("isSidechain"):
        return ""
    content = (entry.get("message") or {}).get("content") if isinstance(entry.get("message"), dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block["text"] for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return ""


def worked_on(said: Said, pull: PullRequest) -> bool:
    """Whether a session worked on a pull request's branch, in a folder named for its repository."""
    branch, repo_name = pull.head_ref, pull.repo.split("/")[-1].lower()
    if not branch or branch in NOT_ITS_OWN or branch == pull.base_ref:
        return False
    return any(
        on == branch and repo_name in (part.lower() for part in Path(folder).parts)
        for folder, on in said.worked
    )


def find(
    pulls: list[PullRequest],
    without_session: set[str],
    sessions: Iterable[claude.LocalSession],
    read: Callable[[str], Said | None],
) -> list[Match]:
    """Match sessions to the pull requests in `without_session`, the ids of tracked ones that have none.

    `pulls` are all the tracked pull requests: a prompt that names two of them, whether they have
    a session or not, names more than one. `read` says what a session's transcript says, or None
    if it is not on this machine. Matches come in the order of the pull requests, by
    repository and number, and for each, the session worked in most recently first.
    """
    by_name = {(pull.repo.lower(), pull.number): pull for pull in pulls}
    wanted = [pull for pull in pulls if pull.id in without_session]
    found: list[Match] = []
    for session in sessions:
        said = read(session.id)
        if said is None:
            continue
        typed = {by_name[name].id for name in said.typed if name in by_name}
        opened = {by_name[name].id for name in said.opened if name in by_name}
        for pull in wanted:
            reasons = []
            if typed == {pull.id}:
                reasons.append("typed")
            if pull.id in opened:
                reasons.append("opened")
            if worked_on(said, pull):
                reasons.append("branch")
            if reasons:
                found.append(Match(pull, session, tuple(reasons)))
    found.sort(key=lambda match: match.session.last_at, reverse=True)
    found.sort(key=lambda match: (match.pull.repo.lower(), match.pull.number))
    return found


def tracked_pulls(conn: sqlite3.Connection) -> list[PullRequest]:
    """The pull requests being tracked, as starting or connecting a review needs them."""
    rows = conn.execute(
        "SELECT id, repo, number, title, url, author, base_ref, head_ref, is_sensitive FROM pull_requests WHERE tracked = 1"
    ).fetchall()
    return [
        PullRequest(
            id=row["id"], repo=row["repo"], number=row["number"], title=row["title"] or "", url=row["url"] or "",
            author=row["author"] or "", base_ref=row["base_ref"] or "", head_ref=row["head_ref"] or "",
            is_sensitive=bool(row["is_sensitive"]),
        )
        for row in rows
    ]


def transcript_reader(home: Path | None = None) -> Callable[[str], Said | None]:
    """What each session's transcript on this machine says, read when first asked for."""
    def read(session_id: str) -> Said | None:
        path = claude.find_transcript(session_id, home)
        return None if path is None else read_said(path)

    return read


def _unquote(text: str) -> str:
    """A string as JSON wrote it, with its escapes undone."""
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text
