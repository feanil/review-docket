"""Load the per-machine configuration file.

Nothing the app keeps lives in its source folder. The configuration file is
config.toml in the user's configuration folder, and the data goes in the user's
data folder unless the configuration says otherwise; both follow the XDG base
directory variables, on a Mac as much as on Linux.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

CONFIG_ENV_VAR = "REVIEW_DOCKET_CONFIG"
CONFIG_FILE_NAME = "config.toml"
APP_FOLDER = "review-docket"
# The example configuration, every setting explained. It ships inside the package, for `init`.
EXAMPLE_NAME = "config.example.toml"
GITHUB_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")


class ConfigError(Exception):
    """The configuration file is missing or invalid."""


@dataclass(frozen=True)
class GitHubConfig:
    projects: bool = False


@dataclass(frozen=True)
class TrackConfig:
    review_requested: bool = True
    engaged: bool = True
    authored: bool = True
    watch_repos: tuple[str, ...] = ()
    watch_epics: tuple[str, ...] = ()
    owners: tuple[str, ...] = ()
    exclude_repos: tuple[str, ...] = ()

    def is_excluded(self, repo: str) -> bool:
        return _matches_any(repo, self.exclude_repos)


@dataclass(frozen=True)
class SensitiveConfig:
    track: bool = True
    private_repos: bool = True
    repos: tuple[str, ...] = ()

    def is_sensitive(self, repo: str, is_private: bool) -> bool:
        """Say whether pull requests in this repository must stay on this machine."""
        if is_private and self.private_repos:
            return True
        return _matches_any(repo, self.repos)


@dataclass(frozen=True)
class StatusConfig:
    stalled_after_days: int = 28   # quiet this long, in any lane, and a row moves to Stalled
    snooze_days: int = 7           # a snooze ends by itself after this long; 0 means only when someone acts
    blocked_labels: tuple[str, ...] = ("*blocked*",)
    bots: tuple[str, ...] = ()


@dataclass(frozen=True)
class ServerConfig:
    port: int = 8642
    sync_minutes: int = 10


EFFORTS = ("low", "medium", "high", "xhigh", "max")
# "bypassPermissions" is left out on purpose: these sessions read code written by strangers.
PERMISSION_MODES = ("manual", "acceptEdits", "auto", "dontAsk", "plan")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,79}")
PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
PROMPT_FIELDS = (
    "url", "repo", "owner", "repo_name", "number", "title", "author",
    "base", "head", "head_sha", "checkout", "notes_dir", "review_file", "notes_file",
)

# A review ends as a file the app can post, not as something Claude posts: see pending.py.
DEFAULT_PROMPT = """\
Review pull request {url}.

The pull request's code is checked out at {checkout}, on the branch pr-{number}.
The branch it targets is there as origin/{base}. Read the code in that checkout
rather than only the diff, and do not push or post anything to GitHub yourself.

Keep your working notes under {notes_dir}/{repo_name}/, in files whose names
start with pr-{number}-.

When the review is ready, write it to {review_file} as JSON, in this form:

    {{"body": "The review's summary, in Markdown.",
      "comments": [
        {{"path": "src/widgets/parser.py", "line": 42, "body": "A comment on that line."}},
        {{"path": "src/widgets/parser.py", "start_line": 10, "line": 14, "body": "A comment on those lines."}},
        {{"path": "docs/format.md", "body": "A comment on the file as a whole."}}
      ]}}

A line is its number in the file as the pull request leaves it, and has to be a
line that the pull request's diff shows. To comment on a line the pull request
removes, give its number in the file as it was and add "side": "LEFT". Whatever
belongs to no one line goes in the summary.

The app posts that file to the pull request as a pending review: a draft that
only I can see, which I read, change and submit on GitHub myself. Then stop and
summarize what you found.
"""


@dataclass(frozen=True)
class Profile:
    """One way of starting a review: what to ask Claude for, and with which model and effort."""

    name: str
    label: str
    prompt: str = DEFAULT_PROMPT
    model: str = "fable"
    effort: str = "high"
    permission_mode: str = "auto"
    skills: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    max_budget_usd: float | None = None


@dataclass(frozen=True)
class Environment:
    """What a review or a blank session can be given on top of its profile, when you choose it as you start one: more
    folders to work on, tools to use without asking, and what to know about them. A development environment, say, or
    your own clones."""

    name: str
    label: str
    # Folders the session may work on, beside the pull request's checkout: given as files, as the checkout is.
    add_dirs: tuple[Path, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    prompt: str = ""                  # added to a review's prompt, or a blank session's system prompt, filled in alike


@dataclass(frozen=True)
class Price:
    """What a model costs, in US dollars per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write_5m: float
    cache_write_1h: float


@dataclass(frozen=True)
class SessionsConfig:
    claude: str = "claude"
    notes_dir: Path | None = None            # None: starting reviews is off until it is set
    sensitive_notes_dir: Path | None = None
    checkouts_dir: Path | None = None
    # Repositories whose pull requests are checked out in a folder of their own, as (repository, folder) with the
    # repository in lowercase. A pull request goes in <folder>/pr-<number>, in place of checkouts_dir/<repo>/pr-<number>.
    checkouts_by_repo: tuple[tuple[str, Path], ...] = ()
    clone_url: str = "https://github.com/{repo}.git"
    default_profile: str = "review"
    max_running: int = 3
    post_reviews: bool = True                # put a finished first pass's draft on GitHub as a pending review
    terminal_theme: str = "auto"             # the terminal beside the list: 'auto' follows the desktop; 'dark' or 'light' stays
    models: tuple[str, ...] = ("fable", "opus", "sonnet", "haiku")
    profiles: tuple[Profile, ...] = (Profile(name="review", label="Review"),)
    environments: tuple[Environment, ...] = ()
    prices: tuple[tuple[str, Price], ...] = ()

    def profile(self, name: str | None) -> Profile | None:
        wanted = name or self.default_profile
        return next((profile for profile in self.profiles if profile.name == wanted), None)

    def environment(self, name: str) -> Environment | None:
        return next((environment for environment in self.environments if environment.name == name), None)

    def checkouts_for(self, repo: str) -> Path | None:
        """The folder this repository's pull requests are checked out in, if it has one of its own."""
        wanted = repo.lower()
        return next((folder for name, folder in self.checkouts_by_repo if name == wanted), None)


@dataclass(frozen=True)
class AiConfig:
    """Whether and how Claude reads pull request conversations to correct the lanes."""

    enabled: bool = False
    model: str = "sonnet"
    effort: str = "low"
    after_sync: bool = True       # read what changed after every sync
    sensitive: bool = False       # also read sensitive pull requests
    parallel: int = 4
    max_per_pass: int = 100
    daily_budget_usd: float = 5.0  # readings stop for the day once they have cost this much; 0 for no limit


@dataclass(frozen=True)
class MentionsConfig:
    """Whether to look for places on GitHub where you, or a team you are on, were mentioned."""

    enabled: bool = True
    days: int = 30          # how far back the list of mentions goes
    teams: bool = True      # count mentions of your teams as well as of you


@dataclass(frozen=True)
class DesktopConfig:
    keep_open: int = 20      # how many pull requests keep their panes in the desktop window
    focus_follows_mouse: bool = False     # the page the pointer comes into takes the keyboard


@dataclass(frozen=True)
class Config:
    data_dir: Path
    state_dir: Path
    github: GitHubConfig = field(default_factory=GitHubConfig)
    track: TrackConfig = field(default_factory=TrackConfig)
    sensitive: SensitiveConfig = field(default_factory=SensitiveConfig)
    status: StatusConfig = field(default_factory=StatusConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    sessions: SessionsConfig = field(default_factory=SessionsConfig)
    ai: AiConfig = field(default_factory=AiConfig)
    desktop: DesktopConfig = field(default_factory=DesktopConfig)
    mentions: MentionsConfig = field(default_factory=MentionsConfig)

    @property
    def cache_db_path(self) -> Path:
        return self.data_dir / "cache.db"

    @property
    def local_state_dir(self) -> Path:
        """Where choices about sensitive pull requests are kept. Never synced."""
        return self.data_dir / "local-state"

    @property
    def sessions_db_path(self) -> Path:
        """The record of Claude sessions started from this machine. Never synced."""
        return self.data_dir / "sessions.db"

    @property
    def history_db_path(self) -> Path:
        """History: where each pull request moved, day by day. Kept apart from the cache, which can be thrown away
        and rebuilt from GitHub, where History cannot. Never synced: each machine keeps its own."""
        return self.data_dir / "history.db"

    @property
    def session_logs_dir(self) -> Path:
        return self.data_dir / "session-logs"

    @property
    def repos_dir(self) -> Path:
        """The app's own clones, which pull request checkouts are made from."""
        return self.data_dir / "repos"

    @property
    def checkouts_dir(self) -> Path:
        return self.sessions.checkouts_dir or self.data_dir / "checkouts"

    def notes_dir_for(self, *, sensitive: bool) -> Path | None:
        """Where a review's notes go. Sensitive ones never share a folder with the rest."""
        if self.sessions.notes_dir is None:
            return None
        if sensitive:
            return self.sessions.sensitive_notes_dir or self.data_dir / "notes"
        return self.sessions.notes_dir


def _matches_any(repo: str, patterns: tuple[str, ...]) -> bool:
    lowered = repo.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern.lower()) for pattern in patterns)


def config_home(environ: Mapping[str, str] | None = None) -> Path:
    """The folder the configuration file is looked for in: $XDG_CONFIG_HOME/review-docket, or ~/.config/review-docket."""
    return _xdg_home("XDG_CONFIG_HOME", Path(".config"), environ) / APP_FOLDER


def data_home(environ: Mapping[str, str] | None = None) -> Path:
    """The folder data_dir and state_dir are in unless the configuration names others.

    $XDG_DATA_HOME/review-docket, or ~/.local/share/review-docket. data_dir is its
    "local" folder and state_dir its "shared" one, named for which leaves this machine.
    """
    return _xdg_home("XDG_DATA_HOME", Path(".local", "share"), environ) / APP_FOLDER


def _xdg_home(variable: str, fallback: Path, environ: Mapping[str, str] | None) -> Path:
    """A base directory from its XDG variable, which the specification says to ignore unless absolute."""
    env = os.environ if environ is None else environ
    value = env.get(variable, "")
    return Path(value) if value and Path(value).is_absolute() else Path.home() / fallback


def find_config_path(explicit: str | None = None, *, environ: Mapping[str, str] | None = None) -> Path:
    """Pick the configuration file: an explicit path, then $REVIEW_DOCKET_CONFIG, then config.toml in config_home()."""
    env = os.environ if environ is None else environ
    candidate = explicit or env.get(CONFIG_ENV_VAR)
    if candidate:
        return Path(candidate).expanduser().resolve()
    return config_home(env) / CONFIG_FILE_NAME


def load_config(explicit: str | None = None, *, environ: Mapping[str, str] | None = None) -> Config:
    path = find_config_path(explicit, environ=environ)
    if not path.is_file():
        raise ConfigError(_no_config_message(path))
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error
    return parse_config(raw, base_dir=path.parent, environ=environ)


def example_config() -> str:
    """The example configuration's text."""
    return resources.files(__package__).joinpath(EXAMPLE_NAME).read_text(encoding="utf-8")


def starter_config(*, owners: Sequence[str] = (), notes_dir: str | None = None) -> str:
    """The example configuration, with the few settings `init` takes filled in.

    The rest of the file, its comments included, is the example's as it stands, so
    that every setting is there to read about and change.
    """
    text = example_config()
    if owners:
        for owner in owners:
            if not GITHUB_LOGIN.fullmatch(owner):
                raise ConfigError(f"{owner!r} is not a GitHub user or organization name")
        text = _set_line(text, r"owners = \[\]", "owners = " + json.dumps(list(dict.fromkeys(owners))))
    if notes_dir:
        text = _set_line(text, r'# notes_dir = "~/reviews"', f"notes_dir = {json.dumps(notes_dir)}")
    return text


def write_starter_config(path: Path, *, owners: Sequence[str] = (), notes_dir: str | None = None) -> None:
    """Write a starter configuration file, but never over one that is there."""
    if path.exists():
        raise ConfigError(f"There is already a configuration file at {path}. Edit it, or move it away and run init again.")
    text = starter_config(owners=owners, notes_dir=notes_dir)
    parse_config(tomllib.loads(text), base_dir=path.parent)      # what the app will make of it when it starts
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
    except FileExistsError as error:
        raise ConfigError(f"There is already a configuration file at {path}.") from error


def _set_line(text: str, pattern: str, replacement: str) -> str:
    """Put a value in place of the start of one line of the example, or fail loudly if the example has changed."""
    changed, count = re.subn(rf"^{pattern}", lambda _: replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise AssertionError(f"{EXAMPLE_NAME} no longer has a line starting {pattern!r} for init to fill in")
    return changed


def _no_config_message(path: Path) -> str:
    message = (
        f"No configuration file at {path}. Run `review-docket init` to write one there,"
        f" or point --config or ${CONFIG_ENV_VAR} at one you have."
    )
    # The app used to read config.toml from the folder it was started in, which was its source folder.
    left_behind = Path.cwd() / CONFIG_FILE_NAME
    if left_behind.is_file() and left_behind.resolve() != path:
        message += (
            f" There is a {CONFIG_FILE_NAME} in this folder, which Review Docket no longer reads by itself."
            f" Pass --config {left_behind}, or move it to {path}; if you move it, give data_dir and"
            " state_dir under [paths] as full paths to where your data is now, since relative paths"
            " are read from the configuration file's own folder."
        )
    return message


def parse_config(raw: dict, base_dir: Path, *, environ: Mapping[str, str] | None = None) -> Config:
    """Build a Config from parsed TOML, rejecting keys and values we do not understand.

    Relative paths in it are read from base_dir, the configuration file's folder.
    """
    known_sections = {
        "github", "track", "sensitive", "paths", "status", "server", "sessions", "profiles", "environments", "prices",
        "ai", "desktop", "mentions",
    }
    unknown = set(raw) - known_sections
    if unknown:
        raise ConfigError(f"Unknown configuration section(s): {', '.join(sorted(unknown))}")

    paths = _section(raw, "paths", {"data_dir": str, "state_dir": str})
    home = data_home(environ)
    data_dir = _resolve(paths["data_dir"], base_dir) if "data_dir" in paths else home / "local"
    state_dir = _resolve(paths["state_dir"], base_dir) if "state_dir" in paths else home / "shared"
    if state_dir == data_dir or data_dir in state_dir.parents:
        raise ConfigError("[paths] state_dir must not be inside data_dir: one syncs and the other must not")

    github = _section(raw, "github", {"projects": bool})
    track = _section(
        raw,
        "track",
        {
            "review_requested": bool,
            "engaged": bool,
            "authored": bool,
            "watch_repos": list,
            "watch_epics": list,
            "owners": list,
            "exclude_repos": list,
        },
    )
    sensitive = _section(raw, "sensitive", {"track": bool, "private_repos": bool, "repos": list})
    status = _section(
        raw,
        "status",
        # fold_after_days is from when quiet rows were folded away in their lane. They stall now, so it does nothing,
        # but a configuration that still has it is not wrong.
        {"stalled_after_days": int, "fold_after_days": int, "snooze_days": int, "blocked_labels": list, "bots": list},
    )
    status.pop("fold_after_days", None)
    server = _section(raw, "server", {"port": int, "sync_minutes": int})
    if status.get("stalled_after_days", 1) < 1:
        raise ConfigError("[status] stalled_after_days must be at least 1")
    if status.get("snooze_days", 0) < 0:
        raise ConfigError("[status] snooze_days must be 0 (no time limit) or more")
    if not 1 <= server.get("port", 8642) <= 65535:
        raise ConfigError("[server] port must be between 1 and 65535")
    if server.get("sync_minutes", 0) < 0:
        raise ConfigError("[server] sync_minutes must be 0 (off) or more")

    for epic in track.get("watch_epics", []):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", epic):
            raise ConfigError(f"watch_epics entries look like 'owner/repo#123', not {epic!r}")
    for repo in track.get("watch_repos", []):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ConfigError(f"watch_repos entries look like 'owner/repo', not {repo!r}")

    return Config(
        data_dir=data_dir,
        state_dir=state_dir,
        github=GitHubConfig(**github),
        track=TrackConfig(**_tuples(track)),
        sensitive=SensitiveConfig(**_tuples(sensitive)),
        status=StatusConfig(**_tuples(status)),
        server=ServerConfig(**server),
        sessions=_sessions(raw, base_dir, data_dir, state_dir),
        ai=_ai(raw),
        desktop=_desktop(raw),
        mentions=_mentions(raw),
    )


def _mentions(raw: dict) -> MentionsConfig:
    section = _section(raw, "mentions", {"enabled": bool, "days": int, "teams": bool})
    if not 1 <= section.get("days", MentionsConfig.days) <= 365:
        raise ConfigError("[mentions] days must be between 1 and 365")
    return MentionsConfig(**section)


def _desktop(raw: dict) -> DesktopConfig:
    section = _section(raw, "desktop", {"keep_open": int, "focus_follows_mouse": bool})
    if not 1 <= section.get("keep_open", DesktopConfig.keep_open) <= 50:
        raise ConfigError("[desktop] keep_open must be between 1 and 50")
    return DesktopConfig(**section)


def _ai(raw: dict) -> AiConfig:
    section = _section(
        raw,
        "ai",
        {
            "enabled": bool,
            "model": str,
            "effort": str,
            "after_sync": bool,
            "sensitive": bool,
            "parallel": int,
            "max_per_pass": int,
            "daily_budget_usd": (int, float),
        },
    )
    _check_model(section.get("model", AiConfig.model), "[ai] model")
    if section.get("effort", AiConfig.effort) not in EFFORTS:
        raise ConfigError(f"[ai] effort must be one of: {', '.join(EFFORTS)}")
    if not 1 <= section.get("parallel", AiConfig.parallel) <= 16:
        raise ConfigError("[ai] parallel must be between 1 and 16")
    if section.get("max_per_pass", AiConfig.max_per_pass) < 1:
        raise ConfigError("[ai] max_per_pass must be at least 1")
    if "daily_budget_usd" in section:
        if section["daily_budget_usd"] < 0:
            raise ConfigError("[ai] daily_budget_usd must be 0 (no limit) or more")
        section["daily_budget_usd"] = float(section["daily_budget_usd"])
    return AiConfig(**section)


def _sessions(raw: dict, base_dir: Path, data_dir: Path, state_dir: Path) -> SessionsConfig:
    section = _section(
        raw,
        "sessions",
        {
            "claude": str,
            "notes_dir": str,
            "sensitive_notes_dir": str,
            "checkouts_dir": str,
            "checkouts_by_repo": dict,
            "clone_url": str,
            "default_profile": str,
            "max_running": int,
            "post_reviews": bool,
            "terminal_theme": str,
            "models": list,
        },
    )
    notes_dir = _resolve(section["notes_dir"], base_dir) if section.get("notes_dir") else None
    sensitive_notes_dir = (
        _resolve(section["sensitive_notes_dir"], base_dir) if section.get("sensitive_notes_dir") else None
    )
    checkouts_dir = _resolve(section["checkouts_dir"], base_dir) if section.get("checkouts_dir") else None

    if notes_dir is not None and _is_within(notes_dir, data_dir):
        raise ConfigError("[sessions] notes_dir must not be inside data_dir: notes are meant to be shared")
    local_notes = sensitive_notes_dir or data_dir / "notes"
    for shared, name in ((notes_dir, "notes_dir"), (state_dir, "state_dir")):
        if shared is not None and (_is_within(local_notes, shared) or _is_within(shared, local_notes)):
            raise ConfigError(
                f"[sessions] sensitive_notes_dir must be apart from {name}: one stays on this machine and the other is shared"
            )
    if checkouts_dir is not None:
        for shared, name in ((notes_dir, "notes_dir"), (state_dir, "state_dir")):
            if shared is not None and _is_within(checkouts_dir, shared):
                raise ConfigError(f"[sessions] checkouts_dir must not be inside {name}")
    checkouts_by_repo = _checkouts_by_repo(section.get("checkouts_by_repo", {}), base_dir, notes_dir, state_dir)

    clone_url = section.get("clone_url", SessionsConfig.clone_url)
    if "{repo}" not in clone_url:
        raise ConfigError("[sessions] clone_url needs a {repo} placeholder, as in https://github.com/{repo}.git")
    if not section.get("claude", "claude").strip():
        raise ConfigError("[sessions] claude must name the Claude Code command")
    if section.get("max_running", 1) < 1:
        raise ConfigError("[sessions] max_running must be at least 1")
    if section.get("terminal_theme", "auto") not in ("auto", "dark", "light"):
        raise ConfigError("[sessions] terminal_theme must be 'auto', 'dark' or 'light'")
    models = tuple(section.get("models", SessionsConfig.models))
    for model in models:
        _check_model(model, "[sessions] models")

    profiles = _profiles(raw)
    default_profile = section.get("default_profile") or profiles[0].name
    if default_profile not in {profile.name for profile in profiles}:
        raise ConfigError(f"[sessions] default_profile names {default_profile!r}, which is not a profile")

    return SessionsConfig(
        claude=section.get("claude", "claude").strip(),
        notes_dir=notes_dir,
        sensitive_notes_dir=sensitive_notes_dir,
        checkouts_dir=checkouts_dir,
        checkouts_by_repo=checkouts_by_repo,
        clone_url=clone_url,
        default_profile=default_profile,
        max_running=section.get("max_running", SessionsConfig.max_running),
        post_reviews=section.get("post_reviews", SessionsConfig.post_reviews),
        terminal_theme=section.get("terminal_theme", SessionsConfig.terminal_theme),
        models=models,
        profiles=profiles,
        environments=_environments(raw, base_dir),
        prices=_prices(raw),
    )


def _checkouts_by_repo(
    table: dict, base_dir: Path, notes_dir: Path | None, state_dir: Path
) -> tuple[tuple[str, Path], ...]:
    """Read [sessions.checkouts_by_repo]: a folder for each repository whose pull requests are checked out apart."""
    where = "[sessions.checkouts_by_repo]"
    found: dict[str, Path] = {}
    for repo, value in table.items():
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ConfigError(f"{where} names repositories as 'owner/repo', not {repo!r}")
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where} gives {repo} a folder: a path, as a string")
        if repo.lower() in found:
            raise ConfigError(f"{where} names {repo} twice")
        folder = _resolve(value, base_dir)
        for shared, name in ((notes_dir, "notes_dir"), (state_dir, "state_dir")):
            if shared is not None and _is_within(folder, shared):
                raise ConfigError(f"{where} folder for {repo} must not be inside {name}")
        # Each pull request is pr-<number> in its folder, so two repositories in one folder would collide.
        other = next((name for name, taken in found.items() if taken == folder), None)
        if other is not None:
            raise ConfigError(f"{where} gives {other} and {repo} the same folder; each needs its own")
        found[repo.lower()] = folder
    return tuple(found.items())


def _profiles(raw: dict) -> tuple[Profile, ...]:
    tables = raw.get("profiles", {})
    if not isinstance(tables, dict):
        raise ConfigError("[profiles] must be a table of tables, as in [profiles.review]")
    if not tables:
        return SessionsConfig.profiles
    schema = {
        "label": str,
        "prompt": str,
        "model": str,
        "effort": str,
        "permission_mode": str,
        "skills": list,
        "allowed_tools": list,
        "max_budget_usd": (int, float),
    }
    profiles = []
    for name in tables:
        where = f"profiles.{name}"
        if not PROFILE_NAME.fullmatch(name):
            raise ConfigError(f"Profile names use lowercase letters, digits, '-' and '_', not {name!r}")
        values = _section(tables, name, schema, where=where)
        _check_model(values.get("model", Profile.model), f"[{where}] model")
        if values.get("effort", Profile.effort) not in EFFORTS:
            raise ConfigError(f"[{where}] effort must be one of: {', '.join(EFFORTS)}")
        if values.get("permission_mode", Profile.permission_mode) not in PERMISSION_MODES:
            raise ConfigError(f"[{where}] permission_mode must be one of: {', '.join(PERMISSION_MODES)}")
        budget = values.get("max_budget_usd")
        if budget is not None and budget <= 0:
            raise ConfigError(f"[{where}] max_budget_usd must be more than 0; leave it out for no limit")
        prompt = values.get("prompt", DEFAULT_PROMPT)
        if not prompt.strip():
            raise ConfigError(f"[{where}] prompt must not be empty")
        _check_prompt(prompt, where)
        profiles.append(
            Profile(
                name=name,
                label=values.get("label") or name.replace("-", " ").replace("_", " ").capitalize(),
                prompt=prompt,
                model=values.get("model", Profile.model),
                effort=values.get("effort", Profile.effort),
                permission_mode=values.get("permission_mode", Profile.permission_mode),
                skills=tuple(values.get("skills", ())),
                allowed_tools=tuple(values.get("allowed_tools", ())),
                max_budget_usd=float(budget) if budget is not None else None,
            )
        )
    return tuple(profiles)


def _environments(raw: dict, base_dir: Path) -> tuple[Environment, ...]:
    tables = raw.get("environments", {})
    if not isinstance(tables, dict):
        raise ConfigError("[environments] must be a table of tables, as in [environments.dev]")
    schema = {"label": str, "add_dirs": list, "allowed_tools": list, "prompt": str}
    environments = []
    for name in tables:
        where = f"environments.{name}"
        if not PROFILE_NAME.fullmatch(name):
            raise ConfigError(f"Environment names use lowercase letters, digits, '-' and '_', not {name!r}")
        values = _section(tables, name, schema, where=where)
        if any(not folder.strip() for folder in values.get("add_dirs", ())):
            raise ConfigError(f"[{where}] add_dirs must not name an empty path")
        prompt = values.get("prompt", "")
        _check_prompt(prompt, where)
        environments.append(
            Environment(
                name=name,
                label=values.get("label") or name.replace("-", " ").replace("_", " ").capitalize(),
                add_dirs=tuple(dict.fromkeys(_resolve(folder, base_dir) for folder in values.get("add_dirs", ()))),
                allowed_tools=tuple(dict.fromkeys(values.get("allowed_tools", ()))),
                prompt=prompt.strip(),
            )
        )
    return tuple(environments)


def _prices(raw: dict) -> tuple[tuple[str, Price], ...]:
    tables = raw.get("prices", {})
    if not isinstance(tables, dict):
        raise ConfigError("[prices] must be a table of tables, as in [prices.\"claude-opus-5-5\"]")
    number = (int, float)
    schema = {"input": number, "output": number, "cache_read": number, "cache_write_5m": number, "cache_write_1h": number}
    prices = []
    for model in tables:
        where = f'prices."{model}"'
        _check_model(model, f"[{where}]")
        values = _section(tables, model, schema, where=where)
        missing = [key for key in ("input", "output") if key not in values]
        if missing:
            raise ConfigError(f"[{where}] needs {' and '.join(missing)}, in dollars per million tokens")
        if any(value < 0 for value in values.values()):
            raise ConfigError(f"[{where}] prices cannot be negative")
        base = float(values["input"])
        prices.append(
            (
                model,
                Price(
                    input=base,
                    output=float(values["output"]),
                    cache_read=float(values.get("cache_read", base * 0.1)),
                    cache_write_5m=float(values.get("cache_write_5m", base * 1.25)),
                    cache_write_1h=float(values.get("cache_write_1h", base * 2)),
                ),
            )
        )
    return tuple(prices)


def _check_model(model: str, where: str) -> None:
    if not MODEL_NAME.fullmatch(model):
        raise ConfigError(f"{where}: {model!r} does not look like a model name")


def _check_prompt(prompt: str, where: str) -> None:
    """Reject a prompt whose placeholders the app cannot fill, before a review is started with it."""
    try:
        prompt.format(**{name: "" for name in PROMPT_FIELDS})
    except (KeyError, IndexError, ValueError) as error:
        known = ", ".join("{" + name + "}" for name in PROMPT_FIELDS)
        raise ConfigError(
            f"[{where}] prompt has a placeholder the app cannot fill ({error}). "
            f"The placeholders are {known}; write a literal brace as {{{{ or }}}}."
        ) from error


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _resolve(value: str, base_dir: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else base_dir / path


def _section(raw: dict, name: str, schema: dict, *, where: str | None = None) -> dict:
    where = where or name
    section = raw.get(name, {})
    if not isinstance(section, dict):
        raise ConfigError(f"[{where}] must be a table")
    for key, value in section.items():
        if key not in schema:
            raise ConfigError(f"Unknown setting {key!r} in [{where}]")
        wanted = schema[key]
        if not isinstance(value, wanted) or isinstance(value, bool) and wanted is not bool:
            kind = "number" if isinstance(wanted, tuple) else wanted.__name__
            raise ConfigError(f"[{where}] {key} must be a {kind}")
        if wanted is list and not all(isinstance(item, str) for item in value):
            raise ConfigError(f"[{where}] {key} must be a list of strings")
    return dict(section)


def _tuples(section: dict) -> dict:
    return {key: tuple(value) if isinstance(value, list) else value for key, value in section.items()}
