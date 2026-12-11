"""The user's own choices about pull requests: pins and lane changes.

There are two stores, and which one a choice goes to depends only on whether
the pull request is sensitive:

- The shared store (`state_dir`) holds choices about ordinary pull requests. It
  is meant to travel between machines, so each pull request gets its own small
  file and two machines rarely touch the same one.
- The local store (under `data_dir`) holds choices about sensitive pull
  requests. It never leaves the machine.

Nothing about a sensitive pull request, not even its name, may reach the shared
store. Every write goes through `_write`, which enforces that.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class PrState:
    pinned: bool = False
    lane: str | None = None          # a lane the user chose by hand
    lane_set_at: str | None = None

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

    def set_pinned(self, repo: str, number: int, *, sensitive: bool, pinned: bool) -> PrState:
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, PrState(pinned, current.lane, current.lane_set_at))

    def set_lane(self, repo: str, number: int, *, sensitive: bool, lane: str | None, at: str) -> PrState:
        current = self.get(repo, number, sensitive=sensitive)
        return self._write(repo, number, sensitive, PrState(current.pinned, lane, at if lane else None))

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
        temporary.write_text(json.dumps(asdict(state), indent=2, sort_keys=True) + "\n", encoding="utf-8")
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
    return PrState(pinned=raw.get("pinned") is True, lane=lane, lane_set_at=at)
