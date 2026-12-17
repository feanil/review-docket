"""Claude usage: how close you are to each limit of your Claude plan, and when each resets.

Claude Code says so itself, though it does not document it. A headless run's JSON stream
(`--output-format stream-json --verbose`) carries a `rate_limit_event` line after each answer,
checked against Claude Code 2.1.351:

- `unifiedWindows` holds `five_hour` and `seven_day`, each with `utilization` (0 to 1),
  `resetsAt` (seconds since the epoch) and `status` (`allowed`, `allowed_warning`, `rejected`).
- `usageScopes` holds the weekly limits of single models, such as Fable's: `claimed` is the one
  the run's own model counts against, if it has one, and `others` the rest, by an id that
  names no model. A run on a model with a limit of its own claims it, so the model's name
  is learned from the runs whose model is known: as each first pass runs, and when the app
  starts, from the logs of earlier ones, for a limit that has no name yet. A name learned is
  kept, so the logs are looked through only until one is found.
- `overageStatus` and `isUsingOverage` say whether extra usage is allowed, and in use.
- Claude Code's own first warning comes at 75%: `surpassedThreshold` is 0.75 then.

The figures come from two places. A review's first pass is a headless run whose stream the
session manager reads anyway, so each one brings them for nothing. And a check: one tiny run
on Haiku, with no tools, no settings and a one-word answer, about 870 tokens. The meter on the
list's top bar has one made when it is opened, and the app has one made after a sync when the
newest figures are more than a few minutes old. Claude Code sessions in a terminal, and Claude
used anywhere else, are counted in the figures but bring none: only the next run here does.

Everything here is read defensively. A line it does not understand is passed over, and the
meter shows what it had.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

from . import claude
from .config import Config

FILE_NAME = "claude-usage.json"       # in data_dir: the newest figures, and the names learned for each model's limit
NEAR = 0.75                # the meter turns amber here, where Claude Code first warns
COOLDOWN = 60              # seconds: opening the meter again sooner than this shows the last check's figures
STALE = 5 * 60             # seconds: after a sync, figures older than this are checked again
CHECK_TIMEOUT = 60         # seconds a check may take
NAMING_LOGS = 50           # the most review logs looked through, newest first, for the name of a model's limit
CHECK_MODEL = "haiku"
CHECK_PROMPT = "Reply with the single word OK."
SCOPE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

# What a check runs, after the command. Safe mode leaves out the user's plugins, skills, hooks and settings, as for
# a reading, and no tools and a one-line system prompt keep it to a few hundred tokens.
CHECK_ARGUMENTS = (
    "-p", "--safe-mode",
    "--system-prompt", "Answer in one word.",
    "--model", CHECK_MODEL,
    "--output-format", "stream-json", "--verbose",
    "--no-session-persistence",
    "--tools", "",                   # last, because it takes any number of values: no tools at all
)

Run = Callable[[list[str], str], str]


class UsageError(Exception):
    """A check could not be made. Its words say why, for the meter's panel."""


@dataclass(frozen=True)
class Limit:
    key: str                         # "five_hour", "seven_day", or "scope:<id>" for one model's own limit
    utilization: float               # 0 to 1, as Claude Code gives it; at 1 or more the limit is reached
    resets_at: float | None          # seconds since the epoch
    at_limit: bool


@dataclass(frozen=True)
class Report:
    at: float                        # when Claude Code gave it, in seconds since the epoch
    limits: tuple[Limit, ...]
    extra: str | None                # overageStatus: whether extra usage is allowed
    using_extra: bool


def parse_report(info: object, at: float) -> tuple[Report, str | None] | None:
    """Read a `rate_limit_event`'s `rate_limit_info`. Gives the report and the id of the model limit the run claimed."""
    if not isinstance(info, dict):
        return None
    limits: list[Limit] = []
    windows = info.get("unifiedWindows")
    if isinstance(windows, dict):
        for key in ("five_hour", "seven_day"):
            window = windows.get(key)
            if isinstance(window, dict):
                limits += _limit(key, window.get("utilization"), window.get("resetsAt"), window.get("status") == "rejected")
    elif info.get("rateLimitType") in ("five_hour", "seven_day"):
        # Before Claude Code gave each window, an event spoke for the one closest to its limit alone.
        limits += _limit(info["rateLimitType"], info.get("utilization"), info.get("resetsAt"), info.get("status") == "rejected")

    scopes = info.get("usageScopes") if isinstance(info.get("usageScopes"), dict) else {}
    found: list[tuple[str, dict]] = []
    claimed_id = None
    claimed = scopes.get("claimed")
    if isinstance(claimed, dict) and isinstance(claimed.get("usage_scope"), str) and SCOPE_ID.fullmatch(claimed["usage_scope"]):
        claimed_id = claimed["usage_scope"]
        found.append((claimed_id, claimed))
    others = scopes.get("others")
    if isinstance(others, dict):
        found += [(key, value) for key, value in others.items()
                  if isinstance(key, str) and SCOPE_ID.fullmatch(key) and isinstance(value, dict) and key != claimed_id]
    for scope_id, scope in found:
        limits += _limit(f"scope:{scope_id}", scope.get("utilization"), scope.get("resets_at"), scope.get("at_limit") is True)

    if not limits:
        return None
    extra = info.get("overageStatus")
    report = Report(
        at=at, limits=tuple(limits), extra=extra if isinstance(extra, str) and extra else None,
        using_extra=info.get("isUsingOverage") is True,
    )
    return report, claimed_id


def _limit(key: str, utilization: object, resets_at: object, rejected: bool) -> list[Limit]:
    if not _number(utilization):
        return []
    share = max(float(utilization), 0.0)
    reset = float(resets_at) if _number(resets_at) and resets_at > 0 else None
    return [Limit(key=key, utilization=share, resets_at=reset, at_limit=rejected or share >= 1)]


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_stream(text: str) -> tuple[dict | None, str | None, str | None]:
    """From a headless run's JSON stream: its last `rate_limit_info`, the model it ran on, and the error it ended with."""
    info = model = error = None
    for line in text.splitlines():
        if not any(marker in line for marker in ('"rate_limit_event"', '"init"', '"result"')):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        kind = entry.get("type")
        if kind == "rate_limit_event" and isinstance(entry.get("rate_limit_info"), dict):
            info = entry["rate_limit_info"]
        elif kind == "system" and entry.get("subtype") == "init" and isinstance(entry.get("model"), str):
            model = entry["model"]
        elif kind == "result" and entry.get("is_error"):
            error = " ".join(str(entry.get("result") or "Claude Code reported an error.").split())[:300]
    return info, model, error


def model_family(model: str | None) -> str | None:
    """The name a model's own limit goes by: "Fable" for claude-fable-5-2 or fable."""
    match = re.match(r"(?:claude-)?([a-z]+)", (model or "").lower())
    name = match.group(1) if match else None
    return name.capitalize() if name and name != "claude" else None


# ------------------------------------------------------------------ keeping


class UsageKeeper:
    """The newest figures, where they came from, and the checks that bring fresh ones.

    `on` says whether the meter is shown at all: by default, when Claude is turned on, for
    readings or for reviews. `run` makes a check: it is given the command and the prompt and
    gives back what Claude Code printed, raising UsageError if it could not. `clock` gives
    the time, as a datetime.
    """

    def __init__(self, config: Config, *, on: bool | None = None, run: Run | None = None, clock=None) -> None:
        self.on = (config.ai.enabled or config.sessions.notes_dir is not None) if on is None else on
        self.path = config.data_dir / FILE_NAME
        self.command = config.sessions.claude
        self.cwd = config.data_dir
        self.logs = config.session_logs_dir
        self._run = run or self._run_claude
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._checking = threading.Lock()        # held while a check runs: one at a time
        self._process: subprocess.Popen | None = None
        self._stopped = False
        self.report: Report | None = None
        self.names: dict[str, str] = {}          # a model limit's id: the model it was learned from
        self.unlimited = False                   # a check found no limits at all, as with an API key
        self.checked_at: float | None = None     # when the last check began
        self.error: str | None = None            # why the last check failed, until one succeeds
        self._load()

    def now(self) -> float:
        return self._clock().timestamp()

    # The figures

    def note(self, info: object, *, model: str | None = None, at: str | float | None = None) -> bool:
        """Take in a `rate_limit_info` from a run on `model`. Says whether it was newer than what was there."""
        when = _seconds(at) or self.now()
        parsed = parse_report(info, when)
        if parsed is None:
            return False
        report, claimed_id = parsed
        with self._lock:
            name = model_family(model)
            if claimed_id and name and self.names.get(claimed_id) != name:
                self.names[claimed_id] = name
            newer = self.report is None or report.at >= self.report.at
            if newer:
                self.report = report
                self.unlimited = False
            self._save()
        return newer

    def learn_names(self) -> None:
        """Name the model limits that have no name from the logs of earlier reviews, newest first.

        Each first pass's log says the model it ran on and the limit it claimed, as the stream did
        while it ran. Only a limit with no name is named: one already learned is newer or as new.
        Finding a name for each limit shown ends the search, and with no figures yet any name found
        is kept for the first ones.
        """
        wanted = self._unnamed()
        if wanted is None:
            return
        logs = sorted(self.logs.glob("*.jsonl"), key=_modified, reverse=True)[:NAMING_LOGS]
        found: dict[str, str] = {}
        for path in logs:
            if self._stopped:
                return
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            info, model, _ = read_stream(text)
            name = model_family(model)
            parsed = parse_report(info, 0) if info is not None and name else None
            claimed_id = parsed[1] if parsed else None
            if claimed_id and claimed_id not in found:
                found[claimed_id] = name
                if wanted and wanted <= found.keys():
                    break
        with self._lock:
            added = {key: value for key, value in found.items() if key not in self.names}
            if added:
                self.names.update(added)
                self._save()

    def learn_names_soon(self) -> None:
        """learn_names, on a thread of its own, so that the app starts at once. Nothing while every limit has a name."""
        if self.on and self._unnamed() is not None:
            threading.Thread(target=self.learn_names, daemon=True, name="review-docket-usage-names").start()

    def _unnamed(self) -> set[str] | None:
        """The ids of the model limits shown with no name. Empty with no figures yet; None when there is nothing to find."""
        report = self.report
        if report is None:
            return set()
        ids = {limit.key.removeprefix("scope:") for limit in report.limits if limit.key.startswith("scope:")}
        return (ids - self.names.keys()) or None

    def level(self, now: float | None = None) -> str | None:
        """How the closed meter looks: None with no figures, else 'ok', 'near' or 'at'."""
        report = self.report
        if report is None:
            return None
        now = self.now() if now is None else now
        levels = [_level(limit, now) for limit in report.limits]
        return "at" if "at" in levels else "near" if "near" in levels else "ok"

    # Checks

    def check(self, *, force: bool = False) -> None:
        """Have Claude Code give fresh figures, unless a check began less than COOLDOWN ago. Waits for one under way."""
        if not self.on or self._stopped:
            return
        if not self._checking.acquire(timeout=CHECK_TIMEOUT + 5):
            return
        try:
            now = self.now()
            if self._stopped or (not force and self.checked_at is not None and now - self.checked_at < COOLDOWN):
                return
            self.checked_at = now
            try:
                printed = self._run([self.command, *CHECK_ARGUMENTS], CHECK_PROMPT)
            except UsageError as error:
                self.error = str(error)
                return
            info, model, error = read_stream(printed)
            if info is not None and parse_report(info, now) is not None:
                self.note(info, model=model, at=now)
            elif error:
                self.error = error         # not signed in, say: the figures there were are kept
                return
            else:
                # It answered and gave no figures: there are no limits to show, as with an API key.
                with self._lock:
                    self.unlimited = True
                    self._save()
            self.error = None
        finally:
            self._checking.release()

    def check_if_stale(self) -> None:
        """Check, as after a sync, if the newest figures are older than STALE and no check has been made since."""
        if not self.on or self.unlimited:
            return
        now = self.now()
        if self.report is not None and now - self.report.at < STALE:
            return
        if self.checked_at is not None and now - self.checked_at < STALE:
            return
        self.check()

    def check_soon(self) -> None:
        """check_if_stale, on a thread of its own: the job that asks goes on at once."""
        if self.on and not self.unlimited:
            threading.Thread(target=self.check_if_stale, daemon=True, name="review-docket-usage").start()

    def stop(self) -> None:
        """End a check under way and make no more. For when the app is closing."""
        with self._lock:
            self._stopped = True
            process = self._process
        if process is not None:
            process.kill()

    def _run_claude(self, arguments: list[str], prompt: str) -> str:
        self.cwd.mkdir(parents=True, exist_ok=True)
        try:
            process = subprocess.Popen(
                arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                cwd=str(self.cwd), env=claude.child_env(),
            )
        except FileNotFoundError as error:
            raise UsageError(f"Could not run {self.command!r}. Is Claude Code installed?") from error
        with self._lock:
            self._process = process
        try:
            printed, said = process.communicate(prompt, timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            process.kill()
            process.communicate()
            raise UsageError(f"Claude Code did not answer within {CHECK_TIMEOUT} seconds.") from error
        finally:
            with self._lock:
                self._process = None
        if process.returncode != 0 and '"rate_limit_event"' not in printed and '"result"' not in printed:
            words = " ".join((said or "").split())[:300]
            raise UsageError(words or f"Claude Code stopped with status {process.returncode} and said nothing.")
        return printed

    # What is kept

    def _load(self) -> None:
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(kept, dict):
            return
        names = kept.get("names")
        if isinstance(names, dict):
            self.names = {key: value for key, value in names.items()
                          if isinstance(key, str) and isinstance(value, str) and SCOPE_ID.fullmatch(key)}
        self.unlimited = kept.get("unlimited") is True
        report = kept.get("report")
        if isinstance(report, dict) and _number(report.get("at")) and isinstance(report.get("limits"), list):
            limits = []
            for limit in report["limits"]:
                if isinstance(limit, dict) and isinstance(limit.get("key"), str):
                    limits += [
                        Limit(key=found.key, utilization=found.utilization, resets_at=found.resets_at,
                              at_limit=found.at_limit or limit.get("at_limit") is True)
                        for found in _limit(limit["key"], limit.get("utilization"), limit.get("resets_at"), False)
                    ]
            if limits:
                extra = report.get("extra")
                self.report = Report(
                    at=float(report["at"]), limits=tuple(limits),
                    extra=extra if isinstance(extra, str) else None, using_extra=report.get("using_extra") is True,
                )

    def _save(self) -> None:
        """Write the figures down, for the next start. Called with the lock held."""
        report = self.report
        kept = {
            "report": None if report is None else {
                "at": report.at,
                "limits": [
                    {"key": limit.key, "utilization": limit.utilization, "resets_at": limit.resets_at, "at_limit": limit.at_limit}
                    for limit in report.limits
                ],
                "extra": report.extra,
                "using_extra": report.using_extra,
            },
            "names": self.names,
            "unlimited": self.unlimited,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.path.with_suffix(".tmp")
            fresh.write_text(json.dumps(kept, indent=1), encoding="utf-8")
            os.replace(fresh, self.path)
        except OSError:
            pass          # the figures are still shown; only the next start goes without them


def _seconds(at: str | float | None) -> float | None:
    if _number(at):
        return float(at)
    if isinstance(at, str) and at:
        try:
            return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _level(limit: Limit, now: float) -> str:
    if limit.resets_at is not None and limit.resets_at <= now:
        return "reset"            # it has reset since: what it is now is not known until the next figures
    if limit.at_limit:
        return "at"
    return "near" if limit.utilization >= NEAR else "ok"


# ----------------------------------------------------------------- showing


@dataclass(frozen=True)
class LimitView:
    label: str
    percent: int | None           # None once it has reset since the figures were given
    level: str                    # 'ok', 'near', 'at' or 'reset'
    words: str


@dataclass(frozen=True)
class UsageView:
    level: str | None             # the closed meter's: None with no figures yet
    label: str                    # the meter's name for a screen reader, with how close it is in words, never figures
    limits: tuple[LimitView, ...]
    extra: str | None
    given: str | None             # when the figures were given, for the panel to say only when a check fails
    error: str | None             # why the last check failed, as a sentence
    unlimited: bool


LABELS = {"five_hour": "5-hour", "seven_day": "Week, all models"}
ORDER = {"five_hour": 0, "seven_day": 1}


def build_view(keeper: UsageKeeper, now: float | None = None, zone: tzinfo | None = None) -> UsageView:
    """What the meter and its panel show."""
    now = keeper.now() if now is None else now
    report = keeper.report
    level = keeper.level(now)
    label = {"near": "Claude usage, close to a limit", "at": "Claude usage, at a limit"}.get(level or "", "Claude usage")
    if report is None:
        return UsageView(level, label, (), None, None, _sentence(keeper.error), keeper.unlimited)
    limits = sorted(report.limits, key=lambda limit: (ORDER.get(limit.key, 2), _limit_label(limit, keeper.names)))
    shown = []
    for limit in limits:
        state = _level(limit, now)
        if state == "reset":
            words = f"Reset {_clock_words(limit.resets_at, now, zone, span=False)}, after these figures."
            percent = None
        else:
            reset = f"Resets {_clock_words(limit.resets_at, now, zone)}" if limit.resets_at else "Reset time not given"
            words = f"Reached. {reset}." if state == "at" else f"{reset}."
            percent = min(round(limit.utilization * 100), 100)
        shown.append(LimitView(_limit_label(limit, keeper.names), percent, state, words))
    if report.using_extra:
        extra = "Using extra usage."
    elif report.extra == "allowed":
        extra = "Extra usage is allowed, not in use."
    elif report.extra:
        extra = "Extra usage is not available."
    else:
        extra = None
    given = _clock_words(report.at, now, zone, span=False)
    return UsageView(level, label, tuple(shown), extra, given, _sentence(keeper.error), keeper.unlimited)


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _limit_label(limit: Limit, names: dict[str, str]) -> str:
    if limit.key in LABELS:
        return LABELS[limit.key]
    name = names.get(limit.key.removeprefix("scope:"))
    return f"Week, {name}" if name else "Week, one model"


def _clock_words(at: float, now: float, zone: tzinfo | None, *, span: bool = True) -> str:
    """A time as you would say it: "2:10 pm, in 1 h 12 min", "Mon 5:00 pm" or "Dec 31, 7:00 pm".

    The day's name serves for a time within a week either way, as when the figures were given.
    """
    when = datetime.fromtimestamp(at, zone) if zone else datetime.fromtimestamp(at).astimezone()
    today = (datetime.fromtimestamp(now, zone) if zone else datetime.fromtimestamp(now).astimezone()).date()
    hour = f"{when.hour % 12 or 12}:{when.minute:02d} {'am' if when.hour < 12 else 'pm'}"
    left = at - now
    if when.date() == today:
        said = hour
    elif abs(when.date() - today) < timedelta(days=7):
        said = f"{when:%a} {hour}"
    else:
        said = f"{when:%b} {when.day}, {hour}"
    if span and 0 < left < 24 * 3600:
        said += f", in {_span(left)}"
    return said


def _span(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _sentence(words: str | None) -> str | None:
    """Words that end as a sentence does, so that another can follow them."""
    if not words:
        return words
    return words if words.endswith((".", "!", "?")) else f"{words}."
