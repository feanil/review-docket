"""Check that this machine has what Review Docket needs, and say how to fix what it lacks.

`review-docket doctor` runs these checks. They only look: nothing is installed or
written, nobody is signed in, and the one request sent anywhere goes to GitHub's
API, to learn whose token the app would use and what that token may do.

Claude Code's sign-in is the one thing not checked. The only way to know that it
works is to ask Claude something, which costs money.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import claude, launcher
from .config import Config, ConfigError, find_config_path, load_config
from .github import GitHubError, token_and_source

OK, NOTE, WARN, FAIL = "ok", "note", "warn", "FAIL"
USER_URL = "https://api.github.com/user"
GH_INSTALL = "Install the GitHub CLI (https://cli.github.com), then run: gh auth login"
# On Linux, handing a session to the Claude desktop app takes this Claude Code or later.
DESKTOP_HANDOFF = (2, 1, 335)
# What the desktop window is made of: Qt's web view, and the docking library.
DESKTOP_MODULES = ("PySide6.QtWebEngineWidgets", "PySide6QtAds")
REPOSITORY = "https://github.com/ormsbee/review-docket"
REPORT_WIDTH = 100


@dataclass(frozen=True)
class Finding:
    status: str              # OK, NOTE (nothing wrong, but worth knowing), WARN, or FAIL
    topic: str
    said: str
    fix: str | None = None   # a command to run, or a sentence saying what to do


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _from_checkout() -> bool:
    """Whether this is a clone being run with uv run, rather than an installed tool. The launcher tells them apart the same way."""
    return (Path(__file__).resolve().parents[2] / "pyproject.toml").is_file()


@dataclass
class Machine:
    """What the checks look at, gathered in one place so that tests can stand in for any of it."""

    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    which: Callable[[str], str | None] = shutil.which
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run
    transport: httpx.BaseTransport | None = None        # None: the real network
    has_module: Callable[[str], bool] = _has_module
    bundled_claudes: Callable[[], list[str]] = claude.bundled_claudes
    platform: str = sys.platform
    from_checkout: bool = field(default_factory=_from_checkout)


def diagnose(explicit: str | None = None, machine: Machine | None = None) -> list[Finding]:
    """Run every check, in the order someone setting up would fix what they find."""
    machine = machine or Machine()
    findings: list[Finding] = []
    config = _configuration(explicit, machine, findings)
    if config is not None:
        findings += _folders(config)
    findings += _git(config, machine)
    if config is not None:
        findings += _repo_checkouts(config, machine)
    findings += _github(config, machine)
    findings += _claude(config, machine)
    findings.append(_desktop(machine))
    if machine.platform == "darwin" and config is not None:
        findings.append(_mac_app(find_config_path(explicit, environ=machine.environ), machine))
    return findings


def report(findings: list[Finding]) -> str:
    """The findings as the doctor command prints them, one to a line, with a fix under each that has one."""
    width = max(len(finding.topic) for finding in findings)
    lines = []
    for finding in findings:
        lead = f"{finding.status:<4}  {finding.topic:<{width}}  "
        hang = " " * len(lead)
        # Never inside a word, so that a path such as ~/.config/review-docket stays whole to copy.
        lines.append(textwrap.fill(
            finding.said, REPORT_WIDTH, initial_indent=lead, subsequent_indent=hang,
            break_on_hyphens=False, break_long_words=False,
        ))
        if finding.fix:
            lines.append(f"{hang}Fix: {finding.fix}")
    failed = sum(finding.status == FAIL for finding in findings)
    warned = sum(finding.status == WARN for finding in findings)
    lines.append("")
    if failed:
        lines.append(f"{_count(failed, 'problem')} to fix before Review Docket can do all it is set up to do.")
    elif warned:
        lines.append(f"Nothing stops Review Docket from working, but {_count(warned, 'thing')} could be better.")
    else:
        lines.append("All set.")
    return "\n".join(lines)


# ----------------------------------------------------------- configuration


def _configuration(explicit: str | None, machine: Machine, findings: list[Finding]) -> Config | None:
    path = find_config_path(explicit, environ=machine.environ)
    if not path.is_file():
        init = "review-docket init" if explicit is None else f"review-docket --config {explicit} init"
        findings.append(Finding(FAIL, "Configuration", f"There is no configuration file at {_shown(path)}.", init))
        return None
    try:
        config = load_config(explicit, environ=machine.environ)
    except ConfigError as error:
        findings.append(Finding(FAIL, "Configuration", str(error), f"Edit {_shown(path)}."))
        return None
    findings.append(Finding(OK, "Configuration", _shown(path)))
    return config


def _folders(config: Config) -> list[Finding]:
    findings = [
        _folder("Data", config.data_dir, "data_dir under [paths]"),
        _folder("Shared state", config.state_dir, "state_dir under [paths]"),
    ]
    notes = config.sessions.notes_dir
    if notes is None:
        findings.append(Finding(NOTE, "Review notes", "Claude reviews are off until notes_dir is set under [sessions]."))
    elif not notes.is_dir():
        findings.append(
            Finding(WARN, "Review notes", f"{_shown(notes)} does not exist, and reviews start in it.", f"mkdir -p {_shown(notes)}")
        )
    else:
        findings.append(Finding(OK, "Review notes", _shown(notes)))
    return findings


def _folder(topic: str, path: Path, setting: str) -> Finding:
    """Whether the app can keep things in a folder: there and writable, or able to be made when first needed."""
    if path.exists():
        if not path.is_dir():
            return Finding(FAIL, topic, f"{_shown(path)} is a file, not a folder.", f"Set {setting} to a folder.")
        if not os.access(path, os.W_OK | os.X_OK):
            return Finding(FAIL, topic, f"{_shown(path)} cannot be written to.", f"Set {setting} to a folder you can write to.")
        return Finding(OK, topic, _shown(path))
    parent = next((folder for folder in path.parents if folder.exists()), None)
    if parent is None or not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        where = _shown(parent) if parent is not None else "any folder above it"
        return Finding(
            FAIL, topic, f"{_shown(path)} does not exist, and cannot be made in {where}.",
            f"Set {setting} to a folder you can write to.",
        )
    return Finding(OK, topic, f"{_shown(path)} (made when first needed)")


def _repo_checkouts(config: Config, machine: Machine) -> list[Finding]:
    """The folders that repositories' pull requests are checked out in apart from the rest.

    Such a folder is often inside a clone of yours, where a development environment can
    see it. Unless that clone ignores the folder, the pull requests' files show there as
    untracked, ready to be committed into your own branch by mistake.
    """
    findings = []
    git = machine.which("git")
    for repo, folder in config.sessions.checkouts_by_repo:
        setting = f'"{repo}" under [sessions.checkouts_by_repo]'
        found = _folder("Checkouts", folder, setting)
        if found.status != OK:
            findings.append(Finding(found.status, found.topic, f"{repo}: {found.said}", found.fix))
            continue
        clone = _clone_around(machine, git, folder) if git else None
        if clone is not None and not _ignores(machine, git, clone, folder / "pr-1"):
            inside = folder.relative_to(clone).as_posix()
            findings.append(Finding(
                WARN, "Checkouts",
                f"{repo}: {_shown(folder)} is inside your clone at {_shown(clone)}, which does not ignore it, so"
                " pull requests checked out there would show in that clone as files of your own to commit.",
                f"Add /{inside}/ to {_shown(clone / '.git' / 'info' / 'exclude')}.",
            ))
            continue
        findings.append(Finding(OK, "Checkouts", f"{repo}: {found.said}"))
    return findings


def _clone_around(machine: Machine, git: str, folder: Path) -> Path | None:
    """The top of the git working tree that `folder` is in, or would be in once made. None if it is in none."""
    there = next((path for path in (folder, *folder.parents) if path.is_dir()), None)
    if there is None:
        return None
    try:
        done = machine.run([git, "-C", str(there), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    top = (done.stdout or "").strip()
    if done.returncode != 0 or not top:
        return None
    # git names the top with symbolic links resolved; give it back as the configuration spells it.
    return next((path for path in (there, *there.parents) if path.resolve() == Path(top).resolve()), None)


def _ignores(machine: Machine, git: str, clone: Path, path: Path) -> bool:
    """Whether the clone ignores `path`. When git cannot say, it is taken to, so as not to warn for nothing."""
    try:
        done = machine.run([git, "-C", str(clone), "check-ignore", "--quiet", "--", str(path)],
                           capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 1


# ------------------------------------------------------------------ tools


def _git(config: Config | None, machine: Machine) -> list[Finding]:
    found = machine.which("git")
    if found is None:
        if config is not None and config.sessions.notes_dir is not None:
            return [Finding(FAIL, "git", "git is not on the PATH, and Claude reviews check pull requests out with it.",
                            "Install git with your system's package manager.")]
        return [Finding(NOTE, "git", "git is not on the PATH. Only Claude reviews need it, and they are off.")]
    return [Finding(OK, "git", _version(machine, [found, "--version"]) or found)]


def _github(config: Config | None, machine: Machine) -> list[Finding]:
    try:
        token, source = token_and_source(machine.environ, machine.which, machine.run)
    except (GitHubError, OSError, subprocess.SubprocessError):
        if machine.which("gh") is None:
            said, fix = "the GitHub CLI is not installed", GH_INSTALL
        else:
            said, fix = "the GitHub CLI is not signed in", "gh auth login"
        return [Finding(FAIL, "GitHub", f"No GitHub token: GH_TOKEN and GITHUB_TOKEN are not set, and {said}.", fix)]

    whose = "the GitHub CLI's sign-in" if source == "gh" else f"${source}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "review-docket"}
    try:
        with httpx.Client(transport=machine.transport, timeout=httpx.Timeout(20.0, connect=10.0)) as http:
            response = http.get(USER_URL, headers=headers)
    except httpx.HTTPError as error:
        return [Finding(FAIL, "GitHub", f"Could not reach GitHub to check the token from {whose}: {error}")]
    if response.status_code == 401:
        fix = "gh auth login" if source == "gh" else f"Put a working token in ${source}, or unset it to use the GitHub CLI's sign-in."
        return [Finding(FAIL, "GitHub", f"GitHub rejected the token from {whose}.", fix)]
    if response.status_code != 200:
        return [Finding(FAIL, "GitHub", f"GitHub answered {response.status_code} when asked whose the token from {whose} is.")]
    try:
        login = response.json().get("login") or "an unnamed account"
    except ValueError:
        login = "an account GitHub did not name"

    findings = [
        Finding(OK, "GitHub", f"Signed in as {login}, with the token from {whose}."),
        _scopes(response.headers.get("x-oauth-scopes"), config, source),
    ]
    clones_private = (
        config is not None and config.sessions.notes_dir is not None
        and config.sessions.clone_url.startswith("https://github.com/")
    )
    if source != "gh" and clones_private and machine.which("gh") is None:
        findings.append(Finding(
            WARN, "GitHub CLI",
            "The GitHub CLI is not installed. The app's clones sign in to GitHub through it,"
            " so private repositories will not clone for reviews.",
            GH_INSTALL,
        ))
    return findings


def _scopes(header: str | None, config: Config | None, source: str) -> Finding:
    """What the token may do, as GitHub lists it for a classic or OAuth token, and what is missing."""
    if header is None:
        return Finding(
            NOTE, "GitHub scopes",
            "The token does not list its scopes, as a fine-grained token does not, so they are not checked here."
            " It needs to read the repositories you follow and your organizations' teams, and to write pull"
            " request reviews.",
        )
    granted = {scope.strip() for scope in header.split(",") if scope.strip()}
    # Each scope the app wants, the broader scopes that include it, and what goes without it.
    wanted = [
        ("repo", (), WARN,
         "Without repo, private repositories are left out (security advisory forks among them),"
         " and pending reviews cannot be posted to them."),
        ("read:org", ("write:org", "admin:org"), WARN,
         "Without read:org, review requests sent to a team of yours may be missed."),
    ]
    if config is not None and config.github.projects:
        wanted.append(("read:project", ("project",), FAIL, "[github] projects is on, and reading Projects fields needs read:project."))
    missing = [
        (scope, status, why) for scope, broader, status, why in wanted
        if scope not in granted and not granted.intersection(broader)
    ]
    if not missing:
        return Finding(OK, "GitHub scopes", f"The token has {_and([scope for scope, *_ in wanted])}.")
    scopes = [scope for scope, _, _ in missing]
    if source == "gh":
        fix = "gh auth refresh " + " ".join(f"-s {scope}" for scope in scopes)
    else:
        fix = f"Make a token with {_and(scopes)}, and put it in ${source}."
    status = FAIL if any(status == FAIL for _, status, _ in missing) else WARN
    return Finding(status, "GitHub scopes", " ".join(why for _, _, why in missing), fix)


def _claude(config: Config | None, machine: Machine) -> list[Finding]:
    command = config.sessions.claude if config is not None else "claude"
    uses = []
    if config is not None and config.sessions.notes_dir is not None:
        uses.append("Claude reviews")
    if config is not None and config.ai.enabled:
        uses.append("Claude's readings")
    found = machine.which(command)
    if found is None:
        if uses:
            return [Finding(FAIL, "Claude Code", f"{command} is not on the PATH, and {_and(uses)} need it.",
                            "Install Claude Code, then run `claude` once to sign in.")]
        return [Finding(NOTE, "Claude Code", f"{command} is not on the PATH. Only Claude reviews and readings need it, and both are off.")]

    # Started the way the app starts it, so that a Claude session running this check does not change the answer.
    said = _version(machine, [found, "--version"], env=claude.child_env(dict(machine.environ)))
    findings = [Finding(OK, "Claude Code", f"{said or 'An unknown version'}, at {_shown(Path(found))}")]
    version = tuple(int(part) for part in said.split(".")) if said else None
    if machine.platform == "linux" and version is not None and version < DESKTOP_HANDOFF:
        if machine.bundled_claudes():
            findings.append(Finding(NOTE, "Desktop hand-off",
                                    f"Claude Code {said} cannot hand a session to the Claude desktop app, so the desktop app's own copy does that."))
        else:
            needed = ".".join(str(part) for part in DESKTOP_HANDOFF)
            findings.append(Finding(WARN, "Desktop hand-off",
                                    f"Opening a session in the Claude desktop app needs Claude Code {needed} or later, and this is {said}.",
                                    "claude update"))
    if uses:
        findings.append(Finding(
            NOTE, "Claude sign-in",
            "Not checked here, since that means asking Claude something. If `claude` asks you to sign in,"
            " run it once and use /login, or set ANTHROPIC_API_KEY.",
        ))
    return findings


def _desktop(machine: Machine) -> Finding:
    if all(machine.has_module(name) for name in DESKTOP_MODULES):
        return Finding(OK, "Desktop window", "Qt's web view and the docking library are installed.")
    return Finding(
        NOTE, "Desktop window",
        "Not installed. The web app and the command line work without it; the window needs Qt's web view, about 700 MB.",
        desktop_install_command(machine.from_checkout),
    )


def _mac_app(config_path: Path, machine: Machine) -> Finding:
    """On a Mac: whether Review Docket is in the Applications folder, and starts this install with this configuration.

    The app is the one `review-docket launcher` writes (see launcher.py). It records how to start the window from
    where Review Docket is now, with the configuration it was given, as the launcher would write it again: one that
    starts another, or none, is out of date. So is one that does not ask for Apple's chips (see launcher.ARCHITECTURES).
    Without the app, the window opens from a terminal only.
    """
    bundle = launcher.bundle_path(machine.environ)
    fix = "review-docket launcher"
    if not bundle.exists():
        return Finding(NOTE, "Mac app", "Not in your Applications folder: the window opens from a terminal only.", fix)
    if not launcher.ours(bundle):
        return Finding(
            NOTE, "Mac app", f"{_shown(bundle)} is not one that Review Docket wrote, so it is left alone.",
            f"Move it elsewhere, then run: {fix}",
        )
    wanted = "exec " + " ".join(shlex.quote(part) for part in launcher.start_command(config_path.resolve()))
    try:
        program = (bundle / "Contents" / "MacOS" / launcher.NAME).read_text(encoding="utf-8")
    except OSError:
        program = ""
    if wanted not in program.splitlines():
        return Finding(
            WARN, "Mac app",
            f"{_shown(bundle)} starts Review Docket from elsewhere, or with another configuration: it was written"
            " before Review Docket or its configuration moved.", fix,
        )
    if launcher.info_of(bundle).get("LSArchitecturePriority") != launcher.ARCHITECTURES:
        return Finding(
            WARN, "Mac app",
            f"{_shown(bundle)} was written by an older Review Docket. On a Mac with Apple's chips, its window opens"
            " with nothing in it, and never loads.", fix,
        )
    return Finding(OK, "Mac app", f"In your Applications folder, starting this Review Docket with {_shown(config_path)}.")


def desktop_install_command(from_checkout: bool | None = None) -> str:
    """The command that brings the desktop window's extra: into a clone's environment, or over the installed tool.

    Left to find out for itself, it says which this is as the launcher does.
    """
    if _from_checkout() if from_checkout is None else from_checkout:
        return "uv sync --extra desktop"
    # Installing again with the extra changes the tool that is there.
    return f'uv tool install "review-docket[desktop] @ git+{REPOSITORY}"'


# ---------------------------------------------------------------- helpers


def _version(machine: Machine, command: list[str], env: dict[str, str] | None = None) -> str | None:
    """The version a command reports, as in "2.1.346", or None if it would not say."""
    try:
        result = machine.run(command, capture_output=True, text=True, timeout=30, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"\d+(?:\.\d+)+", result.stdout or "")
    return found.group(0) if result.returncode == 0 and found else None


def _shown(path: Path) -> str:
    """A path as you would type it: under your home folder, from ~."""
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"
