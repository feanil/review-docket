"""The user's own choices about pull requests: pins, lane changes, snoozes, pull requests tracked by hand, and
reviews you stepped back from to watch instead.

There are two stores, and which one a choice goes to depends only on whether
the pull request is sensitive:

- The shared store (`state_dir`) holds choices about ordinary pull requests. It
  is meant to travel between machines, so each pull request gets its own small
  file and two machines rarely touch the same one.
- The local store (under `data_dir`) holds choices about sensitive pull
  requests. It never leaves the machine.

Nothing about a sensitive pull request, not even its name, may reach the shared
store. Every write goes through `_write`, which enforces that.

The local store also says when you last opened the list of mentions on this
machine. That names no pull request, but what counts as new there goes by what
this machine has fetched, so it stays with it.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path

_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
MENTIONS_FILE = "mentions.json"
# Snoozed was once a lane of its own, so a snooze was written as one: "lane": "snoozed". It is read as a snooze.
OLD_SNOOZED_LANE = "snoozed"


@dataclass(frozen=True)
class PrState:
    pinned: bool = False
    lane: str | None = None          # a lane the user chose by hand
    lane_set_at: str | None = None
    followed: bool = False           # tracked by hand, from the list of mentions, whatever the searches find
    # When you took yourself off its reviewers from here, to watch it instead: see status.stepped_back.
    stepped_back_at: str | None = None
    snoozed_at: str | None = None    # when you set it aside, in its lane, until someone next acts on it

    @property
    def is_empty(self) -> bool:
        return self == PrState()


class StateStore:
    def __init__(self, shared_dir: Path, local_dir: Path) -> None:
        self.shared_dir = Path(shared_dir)
        self.local_dir = Path(local_dir)

    def get(self, repo: str, number: int, *, sensitive: bool) -> PrState:
        return _read(self._path(repo, number, sensitive=sensitive))

    def all(self) -> dict[str, PrState]:
        """Every stored choice, keyed by lowercased 'owner/repo#number'."""
        found: dict[str, PrState] = {}
        for base in (self.shared_dir, self.local_dir):
            for path in sorted((base / "prs").glob("*/*/*.json")):
                state = _read(path)
                if not state.is_empty:
                    found[f"{path.parent.parent.name}/{path.parent.name}#{path.stem}".lower()] = state
        return found

    def followed(self) -> list[tuple[str, int]]:
        """The pull requests you track by hand, as (owner/repo, number), lowercased as their files are named."""
        found = []
        for key, state in self.all().items():
            if state.followed:
                repo, _, number = key.partition("#")
                found.append((repo, int(number)))
        return sorted(found)

    def set_pinned(self, repo: str, number: int, *, sensitive: bool, pinned: bool) -> PrState:
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, replace(current, pinned=pinned))

    def set_lane(self, repo: str, number: int, *, sensitive: bool, lane: str | None, at: str) -> PrState:
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, replace(current, lane=lane, lane_set_at=at if lane else None))

    def set_snoozed(self, repo: str, number: int, *, sensitive: bool, at: str | None) -> PrState:
        """Snooze a pull request at `at`, or wake it (None). Any lane you chose for it stays as it was."""
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, replace(current, snoozed_at=at))

    def set_followed(self, repo: str, number: int, *, sensitive: bool, followed: bool) -> PrState:
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, replace(current, followed=followed))

    def set_stepped_back(self, repo: str, number: int, *, sensitive: bool, at: str | None, followed: bool) -> PrState:
        """Note that you took yourself off its reviewers at `at` (None: you take it back), and whether you track it
        by hand: stepping back keeps it on your list that way."""
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, replace(current, stepped_back_at=at, followed=followed))

    def mentions_seen_at(self) -> str | None:
        """When you last opened the list of mentions on this machine, or None if you never have."""
        try:
            raw = json.loads((self.local_dir / MENTIONS_FILE).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        seen = raw.get("seen_at") if isinstance(raw, dict) else None
        return seen if isinstance(seen, str) else None

    def set_mentions_seen(self, at: str) -> str:
        """Note that you have seen every mention found up to `at`. It only moves forward."""
        current = self.mentions_seen_at()
        if current is not None and current >= at:
            return current
        path = self.local_dir / MENTIONS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps({"seen_at": at}, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        return at

    def _write(self, repo: str, number: int, sensitive: bool, state: PrState) -> PrState:
        path = self._path(repo, number, sensitive=sensitive)
        # A pull request's sensitivity can change (a repository goes private or
        # public), so make sure the other store holds nothing about it.
        self._path(repo, number, sensitive=not sensitive).unlink(missing_ok=True)
        if state.is_empty:
            path.unlink(missing_ok=True)
            return state
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        written = asdict(state)
        if not state.followed:
            del written["followed"]          # a file says so only of a pull request you track by hand
        if state.stepped_back_at is None:
            del written["stepped_back_at"]   # and only of one you stepped back from reviewing
        if state.snoozed_at is None:
            del written["snoozed_at"]        # and only of one you snoozed
        temporary.write_text(json.dumps(written, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        return state

    def _path(self, repo: str, number: int, *, sensitive: bool) -> Path:
        owner, _, name = repo.partition("/")
        if not (_SAFE_NAME.fullmatch(owner) and _SAFE_NAME.fullmatch(name)) or int(number) < 1:
            raise ValueError(f"Not a pull request reference: {repo}#{number}")
        base = self.local_dir if sensitive else self.shared_dir
        return base / "prs" / owner.lower() / name.lower() / f"{int(number)}.json"


def _read(path: Path) -> PrState:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return PrState()
    if not isinstance(raw, dict):
        return PrState()
    lane = raw.get("lane") if isinstance(raw.get("lane"), str) else None
    at = raw.get("lane_set_at") if isinstance(raw.get("lane_set_at"), str) else None
    stepped_back_at = raw.get("stepped_back_at") if isinstance(raw.get("stepped_back_at"), str) else None
    snoozed_at = raw.get("snoozed_at") if isinstance(raw.get("snoozed_at"), str) else None
    if lane == OLD_SNOOZED_LANE:
        lane, at, snoozed_at = None, None, snoozed_at or at
    return PrState(
        pinned=raw.get("pinned") is True, lane=lane, lane_set_at=at, followed=raw.get("followed") is True,
        stepped_back_at=stepped_back_at, snoozed_at=snoozed_at,
    )
