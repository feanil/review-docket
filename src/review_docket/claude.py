"""Everything that touches Claude Code: its command line, its output, and its transcripts.

These facts shape this module, all checked against Claude Code 2.1.335 (the one about a
pull request's checkout against 2.1.346):

- `claude -p --session-id <uuid>` starts a session under an ID we choose, and its
  JSON stream ends with the exact cost. That is how a review is started.
- `claude --resume <uuid>` carries that session on in a terminal, where it can be
  answered. That is what the terminal beside the list runs.
- `claude --desktop --resume <uuid>` hands that session to the Claude desktop app.
  It refuses `--session-id`, `--model`, `--effort` and `--name`, so the desktop app
  cannot start the session itself. It needs a terminal, so it runs under a
  pseudo-terminal here.
- Once a session continues in the desktop app, the only record of what happens is
  its transcript, which carries token counts but no cost. Cost from then on is an
  estimate from list prices.
- A directory given with `--add-dir` is more than files to Claude Code: it loads the
  skills, commands and agents it finds there. A directory named in the settings is
  files and nothing else. A pull request's checkout is given the second way; see
  `working_in`.

The transcript format and the `claude://` link are not documented, so everything
that reads them fails soft: a session whose transcript cannot be read simply shows
no live state.
"""

from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from .config import Price

HANDOFF_TIMEOUT = 45
ACTIVITY_KEPT = 8
TEXT_WIDTH = 220

# Dollars per million tokens: input, output, cache read, 5-minute cache write, 1-hour cache write.
# From Anthropic's published prices in December 2026. Override or add models under [prices].
BUILT_IN_PRICES: dict[str, Price] = {
    "claude-fable-5-2": Price(8, 40, 0.20, 10, 16),
    "claude-mythos-5-2": Price(8, 40, 0.20, 10, 16),
    "claude-fable-5-1": Price(10, 50, 0.25, 12.5, 20),
    "claude-mythos-5-1": Price(10, 50, 0.25, 12.5, 20),
    "claude-fable-5": Price(10, 50, 1.0, 12.5, 20),
    "claude-mythos-5": Price(10, 50, 1.0, 12.5, 20),
    "claude-opus-5-5": Price(4, 20, 0.20, 5, 8),
    "claude-sonnet-5-5": Price(2, 10, 0.10, 2.5, 4),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01, 0.125, 0.20),
}
# Models whose price steps up for long prompts: (prompt tokens above which it applies, multiplier).
LONG_PROMPT_RATES = {"claude-haiku-5-5": (100_000, 5.0)}


# ------------------------------------------------------------ environment


def child_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for a Claude Code process we start.

    When this app was itself started from inside a Claude session, that session's
    variables would make the new one behave as its child (some of them switch off
    the login the user has). Drop them so the result is the same as starting the
    app from a plain terminal.
    """
    env = dict(os.environ if environ is None else environ)
    if "CLAUDECODE" in env or "CLAUDE_CODE_ENTRYPOINT" in env:
        env = {
            key: value
            for key, value in env.items()
            if not key.startswith(("CLAUDE", "ANTHROPIC", "MCP_")) and key != "AI_AGENT"
        }
    return env


def claude_home(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def desktop_home(environ: dict[str, str] | None = None) -> Path:
    """Where the Claude desktop app keeps its own data."""
    env = os.environ if environ is None else environ
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude"
    return Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude"


# ---------------------------------------------------------------- starting


def working_in(directories: tuple[Path, ...], *, theme: str | None = None) -> list[str]:
    """The arguments that let a session work on the files in some directories, and take nothing else from them.

    `--add-dir` would hand over more than the files. Claude Code also loads the skills,
    commands and agents it finds in a directory added that way, and they can run
    commands. A pull request's checkout is its author's to fill, so a review would run
    with whatever they had put there. In a terminal Claude Code asks before it does,
    every time one starts. A first pass has nobody to ask, and loads them unasked.

    Naming the directory in the settings gives the session its files to read, change
    and run, and loads nothing from it. With nothing of the author's taken on trust,
    Claude Code has nothing to ask about.

    `theme` is Claude Code's own, for a session in a terminal here: "auto" has it follow the
    terminal from light to dark, as the terminal follows the desktop (see terminal.js). It is
    in the same settings, for this session alone; yours stay as they are.
    """
    settings: dict = {}
    if directories:
        settings["permissions"] = {"additionalDirectories": [str(path) for path in directories]}
    if theme:
        settings["theme"] = theme
    return ["--settings", json.dumps(settings)] if settings else []


def blank_name(repo: str, number: int) -> str:
    """The name a blank session goes by in Claude's own lists, when you give it none."""
    return f"Work on {repo.split('/')[-1]}#{number}"


def new_command(
    claude: str, *, session_id: str, name: str, model: str, effort: str, work_dirs: tuple[Path, ...] = (),
    theme: str | None = None, allowed_tools: tuple[str, ...] = (), append_system_prompt: str = "",
) -> list[str]:
    """The command that begins a blank session in a terminal: no prompt, Claude Code's own permissions.

    It is given its ID here, as a first pass is, so that the app can find it again. Its environments, if
    it has any, give it tools to use without asking, and what they say, on the end of the system prompt.
    """
    command = [claude, "--session-id", session_id, "--name", name, "--model", model, "--effort", effort]
    if append_system_prompt:
        command += ["--append-system-prompt", append_system_prompt]
    command += working_in(work_dirs, theme=theme)
    if allowed_tools:
        command += ["--allowedTools", *allowed_tools]       # last: it takes as many values as follow it
    return command


def start_command(
    claude: str,
    *,
    session_id: str,
    name: str,
    model: str,
    effort: str,
    permission_mode: str,
    work_dirs: tuple[Path, ...] = (),
    allowed_tools: tuple[str, ...] = (),
    max_budget_usd: float | None = None,
) -> list[str]:
    """The command that runs a first pass. The prompt goes in on standard input.

    Standard input, not an argument: `--allowedTools` takes any number of values, so
    a prompt placed after it would be read as one more. `work_dirs` are the
    directories whose files the session may work on: the pull request's checkout.
    """
    command = [
        claude, "-p",
        "--session-id", session_id,
        "--name", name,
        "--model", model,
        "--effort", effort,
        "--permission-mode", permission_mode,
        "--output-format", "stream-json", "--verbose",
    ]
    if max_budget_usd is not None:
        command += ["--max-budget-usd", f"{max_budget_usd:g}"]
    command += working_in(work_dirs)
    if allowed_tools:
        command += ["--allowedTools", *allowed_tools]
    return command


def resume_command(
    claude: str,
    *,
    session_id: str,
    model: str | None,
    effort: str | None,
    permission_mode: str | None,
    work_dirs: tuple[Path, ...] = (),
    allowed_tools: tuple[str, ...] = (),
    theme: str | None = None,
    append_system_prompt: str = "",
) -> list[str]:
    """The command that carries a session on in a terminal, with the settings its first pass had.

    Without them Claude Code would pick up whatever model is your default today,
    and lose sight of the checkout. A session this app did not start has no first
    pass, and gives only what its transcript says. `theme` is as for working_in.
    `append_system_prompt` is said again each time, as it was when the session began:
    Claude Code keeps what it was given first only until it compacts the conversation.
    """
    command = [claude, "--resume", session_id]
    for flag, value in (("--model", model), ("--effort", effort), ("--permission-mode", permission_mode)):
        if value:
            command += [flag, value]
    if append_system_prompt:
        command += ["--append-system-prompt", append_system_prompt]
    command += working_in(work_dirs, theme=theme)
    if allowed_tools:
        command += ["--allowedTools", *allowed_tools]
    return command


def session_name(repo: str, number: int, title: str, *, sensitive: bool) -> str:
    """The name the session carries in Claude's own lists.

    A sensitive pull request's title can describe the flaw it fixes, so it is left out.
    """
    name = f"Review {repo.split('/')[-1]}#{number}"
    if not sensitive and title.strip():
        name += f": {title}"
    name = "".join(char if char.isprintable() else " " for char in name)
    name = " ".join(name.split())
    return name if len(name) <= 110 else name[:109] + "…"


def process_runs_session(pid: int, session_id: str) -> bool:
    """Say whether `pid` is still the process we started for this session.

    Process IDs are reused, so being alive is not enough: the session ID has to be
    on its command line.
    """
    if pid <= 0:
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return session_id.encode() in raw
    except FileNotFoundError:
        if Path("/proc/self").exists():
            return False
    except OSError:
        return False
    try:  # no /proc (macOS)
        shown = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return session_id in shown.stdout


# ---------------------------------------------------- reading what it wrote


@dataclass
class Usage:
    """Token counts for one model."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    long_prompt_input: int = 0      # the same kinds again, for prompts past a price step
    long_prompt_output: int = 0
    long_prompt_cache_read: int = 0
    long_prompt_cache_write_5m: int = 0
    long_prompt_cache_write_1h: int = 0

    @property
    def total(self) -> int:
        return sum(vars(self).values())

    def add(self, model: str, raw: dict) -> None:
        cache = raw.get("cache_creation") or {}
        write_1h = int(cache.get("ephemeral_1h_input_tokens") or 0)
        write_5m = int(cache.get("ephemeral_5m_input_tokens") or 0)
        written = int(raw.get("cache_creation_input_tokens") or 0)
        if written > write_1h + write_5m:      # no breakdown given: price it as the cheaper kind
            write_5m = written - write_1h
        counts = {
            "input": int(raw.get("input_tokens") or 0),
            "output": int(raw.get("output_tokens") or 0),
            "cache_read": int(raw.get("cache_read_input_tokens") or 0),
            "cache_write_5m": write_5m,
            "cache_write_1h": write_1h,
        }
        step = LONG_PROMPT_RATES.get(_base_model(model))
        prompt = counts["input"] + counts["cache_read"] + write_5m + write_1h
        prefix = "long_prompt_" if step and prompt > step[0] else ""
        for kind, count in counts.items():
            setattr(self, prefix + kind, getattr(self, prefix + kind) + count)


@dataclass(frozen=True)
class Activity:
    at: str | None
    text: str


# The tools with which Claude asks you something and waits for the answer: a question of its own, and a plan for you
# to approve. Until the answer comes back as the tool's result, Claude is waiting on you.
QUESTION_TOOLS = frozenset({"AskUserQuestion", "ExitPlanMode"})
# The Claude desktop app's tool for ending a turn. Called with `blocked`, it says Claude's work stops until you answer.
WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
# How a transcript marks what was written in the Claude desktop app. A terminal's is "cli"; a headless run's, "sdk-cli".
DESKTOP_APP = "claude-desktop"


@dataclass
class Reading:
    """What has been learned so far from a stream of Claude Code messages.

    Feed it lines from a headless run's JSON stream, or from a session transcript:
    the two share the shape of the messages inside.
    """

    since: str | None = None                 # ignore usage and turns at or before this time
    usage: dict[str, Usage] = field(default_factory=dict)
    activity: deque = field(default_factory=lambda: deque(maxlen=ACTIVITY_KEPT))
    last_kind: str | None = None             # 'ended', 'tool', or 'prompt': how the latest message left things
    last_at: str | None = None
    last_from: str | None = None             # where the latest message was written, as the transcript says: see DESKTOP_APP
    model: str | None = None
    result: dict | None = None
    # The latest usage figures in a headless run's stream, and when they were written, until taken: see usage.py.
    rate_limit: dict | None = None
    rate_limit_at: str | None = None
    _open_id: str | None = None
    _open_model: str | None = None
    _open_usage: dict | None = None
    _questions: set = field(default_factory=set)    # the questions asked of you that have no answer yet, by tool call
    _blocked: bool = False                           # whether this turn's wrap-up said its work waits on your answer

    @property
    def asking(self) -> bool:
        """Whether Claude is waiting on you to answer something it asked.

        It is when it asked with one of its tools for asking, or when it ended its turn saying its work cannot go
        on until you answer. A turn that only ends on a question, or on an offer to do more, is not asking.
        """
        return bool(self._questions) or (self.last_kind == "ended" and self._blocked)

    def feed(self, line: bytes | str, seen_at: str | None = None) -> None:
        """Take in one line. `seen_at` dates messages that carry no time of their own."""
        if isinstance(line, str):
            line = line.encode()
        # Transcripts hold very large lines that are of no interest. Skip them unparsed.
        if not any(marker in line for marker in (b'"assistant"', b'"user"', b'"result"', b'"init"', b'"rate_limit_event"')):
            return
        try:
            entry = json.loads(line)
        except ValueError:
            return
        if not isinstance(entry, dict):
            return
        kind = entry.get("type")
        if kind == "system" and entry.get("subtype") == "init":
            self.model = entry.get("model") or self.model
        elif kind == "result":
            self._close()
            self.result = entry
        elif kind == "rate_limit_event" and isinstance(entry.get("rate_limit_info"), dict):
            self.rate_limit = entry["rate_limit_info"]
            self.rate_limit_at = entry.get("written_at") or seen_at
        elif kind in ("assistant", "user"):
            self._message(kind, entry, seen_at)

    def finish(self) -> None:
        """Count the message still being assembled. Call when no more lines are coming for now."""
        self._close()

    def _message(self, kind: str, entry: dict, seen_at: str | None) -> None:
        at = entry.get("timestamp")
        if self.since and at and at <= self.since:
            return
        at = at or seen_at
        message = entry.get("message")
        # Claude Code's own notes are no turn of yours or Claude's. Nor is the summary it writes when it compacts a
        # session: written as yours, after a turn has ended (or while you were away), it would read as a new prompt
        # that Claude never answers, and so as a session gone quiet mid-task.
        if not isinstance(message, dict) or entry.get("isMeta") or entry.get("isCompactSummary"):
            return
        sidechain = bool(entry.get("isSidechain") or entry.get("parent_tool_use_id"))
        content = message.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]

        if kind == "assistant":
            # One reply is written as several entries, each repeating the reply's token counts.
            if message.get("id") != self._open_id:
                self._close()
                self._open_id = message.get("id")
            self._open_model = message.get("model") or self._open_model
            if isinstance(message.get("usage"), dict):
                self._open_usage = message["usage"]
            if sidechain:
                return
            self.model = self.model or message.get("model")
            for block in blocks:
                text = _describe(block)
                if text:
                    self.activity.append(Activity(at, text))
                self._note_asked(block)
            stop = message.get("stop_reason")
            if any(isinstance(block, dict) and block.get("type") == "tool_use" for block in blocks) or stop == "tool_use":
                self.last_kind = "tool"
            elif stop:
                self.last_kind = "ended"
            self.last_at = at or self.last_at
            self.last_from = entry.get("entrypoint") or self.last_from
        elif not sidechain:
            answered = [block.get("tool_use_id") for block in blocks if isinstance(block, dict) and block.get("type") == "tool_result"]
            if answered:
                self._questions.difference_update(answered)
            else:
                # Something you typed, or Claude Code wrote for you: whatever was asked is answered, or set aside.
                self._questions.clear()
                self._blocked = False
            text = " ".join(
                block.get("text", "") for block in blocks if isinstance(block, dict) and block.get("type") == "text"
            )
            self.last_kind = "ended" if "[Request interrupted" in text else "prompt"
            self.last_at = at or self.last_at
            self.last_from = entry.get("entrypoint") or self.last_from

    def _note_asked(self, block) -> None:
        """Note a tool call in Claude's reply that asks something of you."""
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            return
        given = block.get("input") if isinstance(block.get("input"), dict) else {}
        if block.get("name") in QUESTION_TOOLS:
            self._questions.add(block.get("id"))
        elif block.get("name") == WRAP_UP_TOOL and given.get("blocked") is True:
            self._blocked = True

    def _close(self) -> None:
        if self._open_usage is not None and self._open_model:
            self.usage.setdefault(self._open_model, Usage()).add(self._open_model, self._open_usage)
        self._open_id = self._open_model = self._open_usage = None


def _describe(block) -> str | None:
    """One line saying what a piece of Claude's reply did."""
    if not isinstance(block, dict):
        return None
    if block.get("type") == "text":
        text = " ".join(str(block.get("text") or "").split())
        return _clip(text) if text else None
    if block.get("type") != "tool_use":
        return None
    name = str(block.get("name") or "a tool")
    given = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name == "Bash":
        return _clip("$ " + " ".join(str(given.get("command") or "").split()))
    if name in ("Read", "Edit", "Write", "NotebookEdit"):
        verb = {"Read": "Read", "Write": "Wrote", "Edit": "Edited", "NotebookEdit": "Edited"}[name]
        return _clip(f"{verb} {given.get('file_path') or given.get('notebook_path') or 'a file'}")
    if name in ("Grep", "Glob"):
        return _clip(f"Searched for {given.get('pattern') or '?'}")
    if name in ("Agent", "Task"):
        return _clip(f"Started a helper: {given.get('description') or 'no description'}")
    if name == "Skill":
        return _clip(f"Loaded the {given.get('skill') or '?'} skill")
    return _clip(f"Used {name}")


def _clip(text: str) -> str:
    return text if len(text) <= TEXT_WIDTH else text[: TEXT_WIDTH - 1] + "…"


class Follower:
    """Reads a growing file a chunk at a time, handing each complete line to a Reading."""

    def __init__(self, reading: Reading) -> None:
        self.reading = reading
        self._offsets: dict[Path, int] = {}
        self._partial: dict[Path, bytes] = {}

    def read(self, path: Path, seen_at: str | None = None) -> bool:
        """Read whatever `path` has gained. Returns whether there was anything new."""
        try:
            size = path.stat().st_size
        except OSError:
            return False
        offset = self._offsets.get(path, 0)
        if size < offset:          # the file was replaced by a shorter one; start over
            offset = 0
            self._partial.pop(path, None)
        if size == offset:
            return False
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                data = handle.read(size - offset)
        except OSError:
            return False
        self._offsets[path] = offset + len(data)
        lines = (self._partial.pop(path, b"") + data).split(b"\n")
        if lines[-1]:
            self._partial[path] = lines[-1]
        for line in lines[:-1]:
            if line:
                self.reading.feed(line, seen_at)
        return True


def find_transcript(session_id: str, home: Path | None = None) -> Path | None:
    """Find a session's transcript. Claude Code files it under a folder named for the working directory."""
    projects = (home or claude_home()) / "projects"
    try:
        return next(iter(projects.glob(f"*/{session_id}.jsonl")), None)
    except OSError:
        return None


def helper_transcripts(transcript: Path) -> list[Path]:
    """The transcripts of helpers (subagents) a session started. Their tokens count toward its cost."""
    try:
        return sorted((transcript.parent / transcript.stem / "subagents").glob("*.jsonl"))
    except OSError:
        return []


@dataclass
class Transcript:
    """What a session's transcript says about it so far."""

    cwd: str | None              # the folder the session runs in
    began_at: str | None
    reading: Reading


def read_transcript(path: Path) -> Transcript:
    """Read a whole transcript, its helpers' tokens included, and say where and when the session began."""
    follower = Follower(Reading())
    follower.read(path)
    for helper in helper_transcripts(path):
        follower.read(helper)
    follower.reading.finish()
    cwd = began_at = None
    try:
        with path.open("rb") as handle:
            for line in handle:
                if b'"cwd"' not in line and b'"timestamp"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    cwd = cwd or (entry.get("cwd") if isinstance(entry.get("cwd"), str) else None)
                    began_at = began_at or (entry.get("timestamp") if isinstance(entry.get("timestamp"), str) else None)
                if cwd and began_at:
                    break
    except OSError:
        pass
    return Transcript(cwd, began_at, follower.reading)


# ------------------------------------------------------------ your sessions on this machine

SESSION_FILE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
HEAD_FIRST = 32_000       # how much of the start of a transcript is read for what began it: nearly always enough
HEAD_BYTES = 256_000      # how far it is read when that was not
TAIL_BYTES = 64_000       # and how much of its end, for where it is now
TITLE_WIDTH = 160
# What Claude Code writes as though you said it: a slash command, its output, or a note about them.
NOT_ASKED = ("<command-", "<local-command", "Caveat:", "<system-reminder>")


@dataclass(frozen=True)
class LocalSession:
    """One of your Claude Code sessions on this machine, as its transcript describes it."""

    id: str
    cwd: str | None          # the folder it works in, as of its last entry
    branch: str | None       # the git branch there, as of its last entry
    title: str | None        # the name you gave it, else Claude's summary of it, else the first thing you asked
    last_at: str             # when its transcript was last written: when it was last worked in
    named: str | None = None  # the name you gave it, if you did


def recent_sessions(home: Path | None = None, most: int = 30) -> list[LocalSession]:
    """Your Claude Code sessions on this machine, the most recently worked in first.

    Each is read once for as long as its transcript is unchanged. A helper's (subagent's)
    transcript is not a session of its own, and lies a folder deeper, out of the way.
    """
    projects = (home or claude_home()) / "projects"
    found: list[tuple[int, int, Path]] = []
    try:
        paths = list(projects.glob("*/*.jsonl"))
    except OSError:
        return []
    for path in paths:
        if not SESSION_FILE.fullmatch(path.stem):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue            # gone since it was listed
        found.append((stat.st_mtime_ns, stat.st_size, path))
    found.sort(key=lambda item: item[0], reverse=True)
    return [_local_session(str(path), mtime, size) for mtime, size, path in found[:most]]


def read_local_session(path: Path) -> LocalSession | None:
    """What one session's transcript says of it, as the list of your sessions has it. None if it cannot be read."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return _local_session(str(path), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=2048)
def _local_session(path: str, mtime_ns: int, size: int) -> LocalSession:
    """What a transcript says of its session. The time and size it had are part of the key, so a change is read afresh.

    Only its start and its end are read: a long session's transcript runs to megabytes, and a
    search looks through every one. The start says what began it, and its end where it is now.
    """
    file = Path(path)
    said, read = _Said(), HEAD_FIRST
    said.take(_entries(_read(file, 0, read)))
    if not said.title and size > read:
        said, read = _Said(), HEAD_BYTES
        said.take(_entries(_read(file, 0, read)))
    if size > read:
        tail = _read(file, max(size - TAIL_BYTES, read), TAIL_BYTES)
        said.take(_entries(tail.split(b"\n", 1)[-1]), start=False)     # its first line is likely cut short
    when = datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    title = _cut(" ".join(said.title.split()), TITLE_WIDTH) if said.title else None
    named = _cut(" ".join(said.named.split()), TITLE_WIDTH) if said.named else None
    return LocalSession(file.stem, said.cwd, said.branch, title, when, named)


@dataclass
class _Said:
    """What a transcript has said of its session so far, read in order."""

    cwd: str | None = None
    branch: str | None = None
    asked: str | None = None
    summary: str | None = None
    named: str | None = None

    @property
    def title(self) -> str | None:
        return self.named or self.summary or self.asked

    def take(self, entries, *, start: bool = True) -> None:
        """Take what entries say. Later ones say where it is now. What began it is only at its start."""
        for entry in entries:
            self.cwd = _text_field(entry, "cwd") or self.cwd
            self.branch = _text_field(entry, "gitBranch") or self.branch
            kind = entry.get("type")
            if kind == "custom-title":
                self.named = _text_field(entry, "customTitle") or self.named
            elif kind == "summary" and start:
                self.summary = self.summary or _text_field(entry, "summary")
            elif kind == "user" and start and self.asked is None and not entry.get("isMeta"):
                self.asked = _asked(entry.get("message"))


def _read(path: Path, at: int, most: int) -> bytes:
    try:
        with path.open("rb") as handle:
            handle.seek(at)
            return handle.read(most)
    except OSError:
        return b""


def _entries(chunk: bytes):
    for line in chunk.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue            # cut short at either end of what was read
        if isinstance(entry, dict):
            yield entry


def _text_field(entry: dict, name: str) -> str | None:
    value = entry.get(name)
    return value if isinstance(value, str) and value.strip() else None


def _asked(message) -> str | None:
    """What you said in a message, if it was you saying something and not a command's echo."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = next((block.get("text") for block in content if isinstance(block, dict) and block.get("type") == "text"), None)
    if not isinstance(content, str) or not content.strip() or content.lstrip().startswith(NOT_ASKED):
        return None
    return content


# ------------------------------------------------------------ sessions named on GitHub

# How a pull request's description, or a review, names the Claude Code session behind it: a line
# of its own, anywhere in it, Session: `<id>`. See "Sessions found on GitHub" in docs/claude.md.
SESSION_LINE = re.compile(
    r"^[ \t>]*(?:Claude(?: Code)? )?Session(?: ID)?:[ \t]*`?"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})`?[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)


def sessions_named_in(text: str | None) -> list[str]:
    """The Claude Code session IDs that a description or a review names, in order, each once."""
    found: list[str] = []
    for match in SESSION_LINE.finditer(text or ""):
        session_id = match.group(1).lower()
        if session_id not in found:
            found.append(session_id)
    return found


# ------------------------------------------------- showing a first pass as it runs

READ_AT_ONCE = 2_000_000     # bytes of a first pass's stream taken in one look at it
SAID_LENGTH = 40_000         # characters of one thing Claude says, shown whole up to this
OUTPUT_LINES = 3             # lines of what a tool gave back shown under it, as Claude Code shows them
OUTPUT_WIDTH = 300
DETAIL_WIDTH = 500


def read_lines(path: Path, start: int, most: int = READ_AT_ONCE) -> tuple[list[bytes], int, bool]:
    """The complete lines a growing file has from byte `start`, about `most` bytes of them.

    Returns the lines, the byte the next read starts at, and whether more was left
    unread. A line still being written is left for the next read.
    """
    try:
        with path.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(start)
            data = handle.read(most)
            end = data.rfind(b"\n")
            while end < 0 and start + len(data) < size:      # one line longer than `most`
                more = handle.read(most)
                if not more:
                    break
                data += more
                end = data.rfind(b"\n")
    except OSError:
        return [], start, False
    if end < 0:
        return [], start, False
    following = start + end + 1
    return [line for line in data[: end + 1].split(b"\n") if line], following, len(data) >= most and following < size


def shown(line: bytes | str, checkout: str | None = None) -> list[dict]:
    """What one line of a first pass's stream shows on the page that watches it.

    Claude's words, each tool it uses, and the start of what each tool gave back.
    Its thinking, its helpers' own steps and the stream's housekeeping are left
    out, as Claude Code leaves them off its own screen. Paths inside the pull
    request's `checkout` are shown from the checkout down.
    """
    if isinstance(line, str):
        line = line.encode()
    if b'"assistant"' not in line and b'"user"' not in line:
        return []
    try:
        entry = json.loads(line)
    except ValueError:
        return []
    if not isinstance(entry, dict) or entry.get("type") not in ("assistant", "user"):
        return []
    if any(entry.get(key) for key in ("parent_tool_use_id", "isSidechain", "isMeta", "isSynthetic")):
        return []
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    results = [block for block in content if isinstance(block, dict) and block.get("type") == "tool_result"]
    told = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if entry["type"] == "assistant" and block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text:
                told.append({"kind": "said", "text": _cut(text, SAID_LENGTH)})
        elif entry["type"] == "assistant" and block.get("type") == "tool_use":
            told.append({
                "kind": "tool",
                "id": str(block.get("id") or ""),
                "name": str(block.get("name") or "A tool"),
                "detail": _tool_detail(block, checkout),
            })
        elif entry["type"] == "user" and block.get("type") == "tool_result":
            # What the tool reported about itself says more than its output for a file read whole.
            reported = entry.get("tool_use_result") if len(results) == 1 else None
            told.append({
                "kind": "result",
                "id": str(block.get("tool_use_id") or ""),
                "error": bool(block.get("is_error")),
                **_output(block.get("content"), reported),
            })
    return told


def _tool_detail(block: dict, checkout: str | None) -> str:
    """What a tool was used on, on one line: the command, the file, the pattern."""
    given = block.get("input") if isinstance(block.get("input"), dict) else {}
    name = block.get("name")
    inside = checkout.rstrip("/") + "/" if checkout else None

    def place(path) -> str:
        path = str(path or "")
        return path[len(inside):] if inside and path.startswith(inside) else path

    if name == "Bash":
        detail = given.get("command")
    elif name in ("Read", "Edit", "Write", "NotebookEdit"):
        detail = place(given.get("file_path") or given.get("notebook_path"))
    elif name in ("Grep", "Glob"):
        detail = str(given.get("pattern") or "") + (f"  in {place(given['path'])}" if given.get("path") else "")
    elif name in ("Agent", "Task"):
        detail = given.get("description")
    elif name == "Skill":
        detail = given.get("skill")
    elif name == "WebFetch":
        detail = given.get("url")
    elif name == "WebSearch":
        detail = given.get("query")
    else:
        detail = json.dumps(given, ensure_ascii=False) if given else ""
    return _cut(" ".join(str(detail or "").split()), DETAIL_WIDTH)


def _output(content, reported) -> dict:
    """The first few lines of what a tool gave back, and how many more there were."""
    if isinstance(reported, dict) and isinstance(reported.get("file"), dict) and reported["file"].get("numLines") is not None:
        count = reported["file"]["numLines"]
        return {"lines": [f"Read {count} line{'' if count == 1 else 's'}"], "more": 0}
    if isinstance(content, list):
        content = "\n".join(
            str(part.get("text") or "") if part.get("type") == "text" else f"[{part.get('type') or 'something'}]"
            for part in content
            if isinstance(part, dict)
        )
    lines = str(content or "").rstrip().splitlines()
    if not lines:
        return {"lines": ["(No output)"], "more": 0}
    return {"lines": [_cut(line.rstrip(), OUTPUT_WIDTH) for line in lines[:OUTPUT_LINES]], "more": max(len(lines) - OUTPUT_LINES, 0)}


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


# -------------------------------------------------------------------- cost


@dataclass(frozen=True)
class Estimate:
    usd: float
    tokens: int
    unpriced: tuple[str, ...]      # models that were used but have no known price


def estimate_cost(usage: dict[str, Usage], prices: tuple[tuple[str, Price], ...] = ()) -> Estimate:
    """Work out what token counts cost at list prices."""
    table = {**BUILT_IN_PRICES, **dict(prices)}
    total = 0.0
    tokens = 0
    unpriced = []
    for model, used in usage.items():
        tokens += used.total
        price = _price_for(model, table)
        if price is None:
            if used.total:
                unpriced.append(model)
            continue
        step = LONG_PROMPT_RATES.get(_base_model(model), (0, 1.0))[1]
        for kind in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"):
            rate = getattr(price, kind)
            total += getattr(used, kind) * rate + getattr(used, "long_prompt_" + kind) * rate * step
    return Estimate(usd=total / 1_000_000, tokens=tokens, unpriced=tuple(sorted(unpriced)))


def _base_model(model: str) -> str:
    """Strip what Claude Code and the API append to a model name: `[1m]`, a date."""
    model = model.split("[")[0]
    return re.sub(r"-\d{8}$", "", model)


def _price_for(model: str, table: dict[str, Price]) -> Price | None:
    if model in table:
        return table[model]
    return table.get(_base_model(model))


# ---------------------------------------------------------- the desktop app


@dataclass(frozen=True)
class Opened:
    ok: bool
    message: str = ""


def desktop_knows(session_id: str, home: Path | None = None) -> bool:
    """Say whether the desktop app already lists this session."""
    sessions = (home or desktop_home()) / "claude-code-sessions"
    try:
        return next(iter(sessions.glob(f"*/*/local_{session_id}.json")), None) is not None
    except OSError:
        return False


def desktop_link(session_id: str) -> str:
    return f"claude://claude.ai/epitaxy/local_{session_id}"


def focus_in_desktop(session_id: str, run=subprocess.run) -> Opened:
    """Bring a session the desktop app already lists to the front."""
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    if shutil.which(opener) is None:
        return Opened(False, f"Could not find `{opener}`, which opens links to the Claude desktop app.")
    try:
        done = run(
            [opener, desktop_link(session_id)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, env=child_env(),
        )
    except (OSError, subprocess.SubprocessError) as error:
        return Opened(False, f"Could not open the Claude desktop app: {error}")
    return Opened(done.returncode == 0, "" if done.returncode == 0 else "The Claude desktop app did not accept the link.")


def bundled_claudes(home: Path | None = None) -> list[str]:
    """Copies of Claude Code that the desktop app ships, newest first.

    The desktop app keeps its own copy up to date, so it can be newer than the one
    on the PATH, and on Linux only 2.1.335 and later can hand a session over.
    """
    root = (home or desktop_home()) / "claude-code"
    found = []
    try:
        candidates = [*root.glob("*/claude"), *root.glob("*/*/claude")]
    except OSError:
        return []
    for path in candidates:
        version = tuple(int(part) for part in re.findall(r"\d+", path.relative_to(root).parts[0]))
        if path.is_file() and os.access(path, os.X_OK):
            found.append((version, str(path)))
    return [path for _, path in sorted(found, reverse=True)]


def hand_to_desktop(claude: str, session_id: str, cwd: Path, *, fallbacks: list[str] | None = None) -> Opened:
    """Hand a session to the Claude desktop app, which opens it.

    Tries the configured command first, then the copies the desktop app ships.
    """
    tried = []
    last = "Claude Code is not installed where this app can find it."
    for command in [claude, *(bundled_claudes() if fallbacks is None else fallbacks)]:
        resolved = shutil.which(command)
        if resolved is None or resolved in tried:
            continue
        tried.append(resolved)
        code, output = _run_in_terminal([resolved, "--desktop", "--resume", session_id], cwd)
        if code == 0:
            return Opened(True)
        last = output or f"`claude --desktop` exited with status {code}."
    return Opened(False, last)


def readable(fd: int, patience: float) -> bool:
    """Wait up to `patience` seconds for a file to have something to read, and say whether it has.

    select() cannot watch a file numbered 1024 or above, and refuses outright. In the
    desktop window this process has that many open, because every browser view holds
    dozens. poll() has no such limit, so it takes over there. A far end that has
    closed counts as something to read: the read that follows is what finds it gone.
    """
    try:
        return bool(select.select([fd], [], [], patience)[0])
    except ValueError:
        watch = select.poll()
        watch.register(fd, select.POLLIN)
        return bool(watch.poll(patience * 1000))


def _run_in_terminal(command: list[str], cwd: Path, timeout: float = HANDOFF_TIMEOUT) -> tuple[int, str]:
    """Run a command that insists on a terminal, and return its exit status and what it printed."""
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(
            command, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
            env=child_env(), start_new_session=True, close_fds=True,
        )
    except OSError as error:
        os.close(master)
        os.close(slave)
        return 127, str(error)
    os.close(slave)
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if readable(master, 0.2):
                try:
                    data = os.read(master, 4096)
                except OSError:      # the terminal closed: the command is finishing
                    break
                if not data:
                    break
                if sum(len(chunk) for chunk in chunks) < 16_000:
                    chunks.append(data)
            elif process.poll() is not None:
                break
        try:
            code = process.wait(timeout=max(0.0, min(5.0, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            return 124, "Claude Code did not finish opening the session in time."
        return code, _plain(b"".join(chunks))
    finally:
        os.close(master)


def _plain(raw: bytes) -> str:
    """Terminal output as one plain line: no colour codes, no cursor movement."""
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[=>]", "", text)
    return " ".join(text.replace("\r", "\n").split())[:600]
