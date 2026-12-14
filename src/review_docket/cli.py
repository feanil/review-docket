"""Command-line entry point: sync from GitHub, list what is tracked, and serve the web app."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from . import ai, db, doctor, history, launcher, matching, synclog
from .config import Config, ConfigError, find_config_path, load_config, write_starter_config
from .github import GitHubClient, GitHubError, find_token
from .sessions import MATCHED, WORKED, SessionError, SessionManager, SessionStore, describe
from .state import StateStore
from .status import LANE_TITLES, LANES
from .sync import Syncer
from .views import GROUPINGS, ROLES, Board, Filters, PrView, build_board, build_detail, short_age

TITLE_WIDTH = 64
SERVER_LOCK = "server.lock"     # in data_dir: held by the one process that serves the app over it
LOCK_WAIT = 20.0                # how long to wait for a server asked to stop to let go of it


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="review-docket", description=__doc__)
    parser.add_argument(
        "--config",
        help="path to the configuration file (default: $REVIEW_DOCKET_CONFIG, else ~/.config/review-docket/config.toml)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="write a starter configuration file, with every setting explained")
    init.add_argument(
        "--owner", action="append", default=[], metavar="NAME",
        help="follow the pull requests you are involved in only under this GitHub owner (repeat for more)",
    )
    init.add_argument("--notes-dir", metavar="FOLDER", help="where review notes go; setting it turns Claude reviews on")

    commands.add_parser("doctor", help="check this machine's setup, and say how to fix what is missing")

    sync = commands.add_parser("sync", help="fetch tracked pull requests from GitHub")
    sync.add_argument("--full", action="store_true", help="refetch details even if unchanged")
    sync.add_argument("--no-read", action="store_true", help="do not have Claude read what changed afterwards")

    read = commands.add_parser("read", help="have Claude read the conversations that have changed")
    read.add_argument("ref", nargs="?", help="only this pull request (owner/repo#number), read afresh")
    read.add_argument("--all", action="store_true", help="read every conversation again, changed or not")
    read.add_argument("--dry-run", action="store_true", help="say what would be read, without asking Claude")
    read.add_argument("--print", action="store_true", dest="show_case", help="with a ref: print what Claude would be shown, and stop")

    serve = commands.add_parser("serve", help="run the web app on this machine")
    serve.add_argument("--port", type=int, help="port to listen on (default: from config)")
    serve.add_argument("--no-sync", action="store_true", help="do not sync with GitHub in the background")

    desktop = commands.add_parser("app", help="open Review Docket as a desktop window, with GitHub beside the list")
    desktop.add_argument("--port", type=int, help="port for the app's own server (default: from config)")
    desktop.add_argument("--no-sync", action="store_true", help="do not sync with GitHub in the background")
    desktop.add_argument("--check", metavar="PICTURE", help=argparse.SUPPRESS)    # see desktop.run

    launch = commands.add_parser(
        "launcher", help="add Review Docket to the desktop's list of applications (Linux), or to Applications (a Mac)"
    )
    launch.add_argument("--remove", action="store_true", help="take it out of the list again")

    listing = commands.add_parser("list", help="list tracked pull requests by lane")
    listing.add_argument("--group-by", choices=GROUPINGS, default="none", help="group within each lane")
    listing.add_argument("--lane", choices=LANES, help="only this lane")
    listing.add_argument("--role", choices=ROLES)
    listing.add_argument("--repo", help="only this repository (owner/name)")
    listing.add_argument("--label", help="only pull requests with this label")
    listing.add_argument("--author", help="only pull requests by this user")
    listing.add_argument("--show-sensitive", action="store_true", help="name sensitive pull requests instead of hiding them")
    listing.add_argument(
        "--json", action="store_true", dest="as_json",
        help="print the pull requests as JSON, one object each, for a script to read",
    )

    show = commands.add_parser("show", help="show one pull request in detail")
    show.add_argument("ref", help="owner/repo#number")
    show.add_argument("--events", type=int, default=15, help="how many recent timeline events to show")
    show.add_argument("--show-sensitive", action="store_true")

    sessions = commands.add_parser("sessions", help="list the Claude review sessions started from this machine")
    sessions.add_argument("--show-sensitive", action="store_true", help="name sensitive pull requests instead of hiding them")

    match = commands.add_parser(
        "match", help="connect your Claude sessions on this machine to the pull requests with none that they belong to"
    )
    match.add_argument("--dry-run", action="store_true", help="say what would be connected, and connect nothing")
    match.add_argument(
        "--show-sensitive", action="store_true", help="name sensitive pull requests, and their sessions, instead of hiding them"
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "launcher":
            return run_launcher(args.config, remove=args.remove)
        if args.command == "init":
            return run_init(args.config, owners=args.owner, notes_dir=args.notes_dir)
        if args.command == "doctor":
            return run_doctor(args.config)
        config = load_config(args.config)
        if args.command == "serve":
            return run_serve(config, port=args.port, background_sync=not args.no_sync)
        if args.command == "app":
            return run_app(
                config, port=args.port, background_sync=not args.no_sync, check=args.check, config_path=find_config_path(args.config)
            )
        if args.command == "sessions":
            return run_sessions(config, show_sensitive=args.show_sensitive)
        conn = db.connect(config.cache_db_path)
        if args.command == "match":
            return run_match(config, conn, dry_run=args.dry_run, show_sensitive=args.show_sensitive)
        if args.command == "sync":
            code = run_sync(config, conn, full=args.full)
            if code == 0 and config.ai.enabled and config.ai.after_sync and not args.no_read:
                return run_read(config, conn, ref=None, everything=False, dry_run=False, show_case=False)
            return code
        if args.command == "read":
            return run_read(config, conn, ref=args.ref, everything=args.all, dry_run=args.dry_run, show_case=args.show_case)
        store = StateStore(config.state_dir, config.local_state_dir)
        if args.command == "list":
            return run_list(conn, config, store, args, as_json=args.as_json)
        return run_show(conn, config, store, args)
    except (ConfigError, GitHubError, launcher.LauncherError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


def run_sync(config: Config, conn: sqlite3.Connection, *, full: bool) -> int:
    started, clock = db.utc_now(), time.monotonic()
    stats = error = None
    with GitHubClient(find_token()) as github:
        try:
            stats = Syncer(config, conn, github, log=print).run(full=full)
        except Exception as failure:
            error = str(failure) or failure.__class__.__name__
            conn.rollback()      # what it wrote of a sync cut short, which would hold the log's write below
            raise
        finally:
            # In the log the list's top bar opens, as a sync of the app's own is.
            synclog.record(config.cache_db_path, synclog.Attempt(
                "sync", "command", started, round(time.monotonic() - clock, 2), error=error, **synclog.traffic(github),
                tracked=stats.tracked if stats else None,
                updated=stats.fetched + stats.no_longer_tracked if stats else None,
            ))
    print(
        f"Tracking {stats.tracked} open pull requests: fetched details for {stats.fetched}, "
        f"{stats.unchanged} unchanged, {stats.no_longer_tracked} no longer tracked."
    )
    if stats.skipped_sensitive:
        print(f"Skipped {stats.skipped_sensitive} sensitive pull requests (sensitive.track is off).")
    print(f"GitHub: {stats.requests} requests, {stats.cost} rate-limit points, {stats.remaining} left this hour.")
    for warning in stats.warnings:
        print(f"warning: {warning}")
    return 0


def run_read(
    config: Config, conn: sqlite3.Connection, *, ref: str | None, everything: bool, dry_run: bool, show_case: bool
) -> int:
    """Have Claude read conversations, and say what it cost."""
    if not config.ai.enabled:
        print("Claude does not read conversations until `enabled = true` is set under [ai] in config.toml.")
        return 1
    only = None
    if ref:
        repo, _, number = ref.partition("#")
        found = number.isdigit() and conn.execute(
            "SELECT id, is_sensitive FROM pull_requests WHERE repo = ? COLLATE NOCASE AND number = ? AND tracked = 1",
            (repo, int(number)),
        ).fetchone()
        if not found:
            print(f"{ref} is not a tracked pull request in the cache.", file=sys.stderr)
            return 1
        if found["is_sensitive"] and not config.ai.sensitive:
            print("That pull request is sensitive, and `sensitive` under [ai] is off.", file=sys.stderr)
            return 1
        only = found["id"]
        if show_case:
            case = ai.build_case(conn, only, db.get_meta(conn, "viewer") or "", config.status.bots)
            print(case.prompt("(today's date)"))
            return 0

    reading = ai.ReadingPass(
        config, conn, note=partial(history.note_reading, config), spent=partial(history.spent_today, config),
    )
    cases, waiting = reading.due(only=only, force=everything or bool(only))
    if dry_run or not cases:
        print(f"{len(cases)} to read, {waiting.unchanged} unchanged since Claude last read them.")
        if waiting.skipped_sensitive:
            print(f"{waiting.skipped_sensitive} sensitive pull requests are not read ([ai] sensitive is off).")
        if config.ai.daily_budget_usd:
            spent_today = history.spent_today(config)
            print(f"Today's readings have cost ${spent_today:.2f} of the daily budget of ${config.ai.daily_budget_usd:.2f}.")
        return 0

    print(f"Claude ({config.ai.model}) is reading {len(cases)} conversation{'' if len(cases) == 1 else 's'}…")
    stats = reading.run(only=only, force=everything or bool(only), progress=lambda done, total: print(f"  {done} of {total}", end="\r"))
    print(" " * 20, end="\r")
    if stats.error:
        print(f"error: {stats.summary()}", file=sys.stderr)
        return 1
    spent = float(db.get_meta(conn, "ai_spent_usd") or 0)
    print(f"{stats.summary()} That cost ${stats.cost_usd:.2f}; ${spent:.2f} on reading so far.")
    if stats.skipped_sensitive:
        print(f"{stats.skipped_sensitive} sensitive pull requests were not read ([ai] sensitive is off).")
    return 0


def run_serve(config: Config, *, port: int | None, background_sync: bool, usage=None) -> int:
    """Serve the web app. `usage`, if given, is the UsageKeeper behind its Claude usage meter."""
    import uvicorn

    from .web import create_app

    port = port or config.server.port
    server = None
    try:
        lock = hold_data_lock(config, port)
    except DataInUse as held:
        print(f"error: {held}", file=sys.stderr)
        return 1

    def make_way() -> None:
        print("The desktop window is opening and runs a server of its own, so this one is stopping.", file=sys.stderr)
        server.should_exit = True

    print(f"Serving on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        # Loopback only: the cache can hold sensitive pull requests.
        app = create_app(config, background_sync=background_sync, on_quit=make_way, usage=usage)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=5))
        server.run()
    finally:
        lock.close()
    return 0


def run_sessions(config: Config, *, show_sensitive: bool) -> int:
    """List sessions as they were last recorded. The web app is what keeps the records current."""
    found = SessionStore(config.sessions_db_path).all()
    if not found:
        print("No Claude sessions have been started from this machine.")
        return 0
    now = datetime.now(timezone.utc)
    known = total = 0.0
    for session in found:
        view = describe(session, now)
        ref = "(sensitive)" if session.is_sensitive and not show_sensitive else f"{session.repo}#{session.number}"
        print(f"{view.label:<16}{ref}  {view.how}  {view.cost or 'no cost yet'}")
        print(f"    {view.sentence}  claude --resume {session.id}")
        spent = (session.run_cost_usd if session.run_cost_usd is not None else session.run_estimate_usd or 0.0)
        total += spent + (session.later_cost_usd or 0.0)
        known += session.run_cost_usd or 0.0
    print(f"\n{len(found)} sessions, about ${total:.2f} in all (${known:.2f} of it reported exactly by Claude Code).")
    return 0


def run_match(
    config: Config, conn: sqlite3.Connection, *, dry_run: bool, show_sensitive: bool, manager: SessionManager | None = None,
    read=None,
) -> int:
    """Connect your Claude sessions on this machine to the tracked pull requests with none, where what they say shows
    they belong to them. See matching.py for how that is judged. With `dry_run`, say what would be connected and
    connect nothing. Sensitive pull requests, and their sessions' titles, are hidden unless `show_sensitive`.

    Each is connected as a review of the pull request, or as work on it, which is no review in hand. One matched
    before, still matched, is made the kind it is now judged to be.
    """
    pulls = matching.tracked_pulls(conn)
    if not pulls:
        print("Nothing synced yet. Run `review-docket sync` first.")
        return 1
    manager = manager or SessionManager(config)
    viewer = db.get_meta(conn, "viewer") or ""
    by_pr = manager.store.by_pr()
    without = {pull.id for pull in pulls} - set(by_pr)
    # Each session matched to a pull request before, and how: to be judged again.
    earlier = {
        (session.id, pr_id): session.found_in
        for pr_id, sessions in by_pr.items() for session in sessions if session.found_in in (MATCHED, WORKED)
    }
    if not without and not earlier:
        print("Every tracked pull request has a Claude session already.")
        return 0
    forgotten = manager.store.forgotten()           # taken off the list in the app: they stay off
    yours = [session for session in manager.local_sessions(most=1_000_000) if session.id not in forgotten]
    again = f", and judging again the {len(earlier)} match{'' if len(earlier) == 1 else 'es'} made before" if earlier else ""
    print(f"Looking through {len(yours)} Claude sessions on this machine for {len(without)} pull requests that have none{again}.")
    judged = without | {pr_id for _, pr_id in earlier}
    found = matching.find(pulls, judged, yours, read or matching.transcript_reader())
    unlinked = manager.store.unlinked()             # taken off one pull request's list: they stay off that one
    found = [match for match in found if (match.session.id, match.pull.id) not in unlinked]
    connected: list[matching.Match] = []
    changed: list[matching.Match] = []
    for match in found:
        kind = WORKED if match.is_work(viewer) else MATCHED
        if match.pull.id not in without:
            # Matched before: only its kind can change. Another session is not added to a pull request that has one.
            if earlier.get((match.session.id, match.pull.id), kind) != kind:
                if not dry_run:
                    manager.store.relink(match.session.id, match.pull.id, kind)
                changed.append(match)
            continue
        if not dry_run:
            try:
                manager.connect(match.pull, match.session.id, found_in=kind)
            except SessionError as error:
                print(f"Could not connect {match.session.id[:8]} to {_ref_of(match.pull, show_sensitive)}: {error}")
                continue
        connected.append(match)

    now = datetime.now(timezone.utc)
    if changed:
        verb = "Would count" if dry_run else "Now counted"
        print(f"{verb} differently, of the matches made before:")
        _print_matches(changed, viewer, show_sensitive, now)
    if not connected:
        if without:
            print(("\n" if changed else "") + "No session matched any of the pull requests that have none.")
        return 0
    pulls_matched = {match.pull.id for match in connected}
    sessions_matched = {match.session.id for match in connected}
    verb = "Would connect" if dry_run else "Connected"
    print(f"{verb} {_count(len(sessions_matched), 'session')} to {_count(len(pulls_matched), 'pull request')}:")
    _print_matches(connected, viewer, show_sensitive, now)
    left = len(without - pulls_matched)
    print(f"\n{_count(left, 'pull request')} without a session still {'has' if left == 1 else 'have'} none.")
    if dry_run:
        print("Nothing was connected (--dry-run). Run it again without --dry-run to connect them.")
    else:
        print(
            "Each says in its Claude tab's \u22ef menu that it was matched. Take a wrong one off with"
            " \"Remove from this PR's list\" there; a session taken off is not matched again."
        )
    return 0


def _print_matches(matches: list, viewer: str, show_sensitive: bool, now: datetime) -> None:
    """Each pull request, and under it each session matched to it: why, and whether it is a review or work on it."""
    shown = None
    for match in matches:
        if match.pull.id != shown:
            shown = match.pull.id
            masked = match.pull.is_sensitive and not show_sensitive
            print(f"\n{_ref_of(match.pull, show_sensitive)}" + ("" if masked else f"  {_clip(match.pull.title, TITLE_WIDTH)}"))
        session = match.session
        said = " ".join(part for part in (session.cwd, session.branch, session.title) if part).casefold()
        hidden = not show_sensitive and (match.pull.is_sensitive or "ghsa" in said)
        title = "(its title is hidden while sensitive pull requests are masked)" if hidden else _clip(session.title or "(no title)", TITLE_WIDTH)
        kind = "work on it, not a review" if match.is_work(viewer) else "a review in hand"
        print(f"    {session.id[:8]}  {title}, last worked in {short_age(session.last_at, now)} ago: {match.why}. As {kind}.")


def _ref_of(pull, show_sensitive: bool) -> str:
    return "(sensitive)" if pull.is_sensitive and not show_sensitive else f"{pull.repo}#{pull.number}"


def _count(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def _clip(text: str, width: int) -> str:
    """Words on one line, cut short with an ellipsis to fit `width`."""
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def run_launcher(config: str | None, *, remove: bool) -> int:
    """Add the desktop window to the list of applications, or take it out."""
    if remove:
        gone = launcher.remove()
        where = "your Applications folder" if sys.platform == "darwin" else "the list of applications"
        print(f"Removed {gone}." if gone else f"Review Docket was not in {where}.")
        return 0
    written = launcher.install(find_config_path(config))
    if sys.platform == "darwin":
        print(f"Review Docket is now in your Applications folder ({written}).")
        print("Open it from Spotlight, Launchpad or the Finder, and keep it in the Dock if you like.")
    else:
        print(f"Review Docket is now in your list of applications ({written}).")
    print("It starts the desktop window from this folder with this configuration. If you move the folder, run this again.")
    return 0


def run_init(config: str | None, *, owners: list[str], notes_dir: str | None) -> int:
    """Write a starter configuration file where the app will look for it."""
    path = find_config_path(config)
    if notes_dir and not notes_dir.startswith("~"):
        # Said on the command line, a relative folder means one under where the command was run,
        # but in the file it would be read from the file's own folder; so it is written in full.
        notes_dir = str(Path(notes_dir).resolve())
    write_starter_config(path, owners=owners, notes_dir=notes_dir)
    print(f"Wrote {path}.")
    print("Edit it to choose what to track; every setting is explained in it.")
    print("Then run `review-docket doctor` to check the rest of this machine's setup.")
    if sys.platform == "darwin":
        print("And `review-docket launcher` puts Review Docket in your Applications folder, to open from Spotlight or the Dock.")
    return 0


def run_doctor(config: str | None) -> int:
    """Check this machine's setup and say how to fix what is missing. Fails if anything stops the app working."""
    findings = doctor.diagnose(config)
    print(doctor.report(findings))
    return 1 if any(finding.status == doctor.FAIL for finding in findings) else 0


def run_app(
    config: Config, *, port: int | None, background_sync: bool, check: str | None = None, config_path: Path | None = None
) -> int:
    """Open the desktop window: the list on the left, GitHub on the right."""
    try:
        from . import desktop
    except ImportError:
        # A clone and an installed tool get the extra differently, and doctor knows which this is.
        print(
            "The desktop window needs Qt's web view, which is an optional extra (about 700 MB). Install it with:\n"
            f"    {doctor.desktop_install_command()}",
            file=sys.stderr,
        )
        return 1

    held = None if check else hold_window_lock(config)
    if held is False:
        print("Review Docket's window is already open.", file=sys.stderr)
        return 1

    port = port or config.server.port
    base = f"http://127.0.0.1:{port}"
    server = None
    already = who_is_serving(port)
    joined = already == "docket" and bool(check)
    if joined:
        # A self-check is a look at the window, and must never stop the app someone is using.
        print(f"Using the Review Docket that is already serving at {base}.")
    elif already == "docket":
        # The window's server is its own, and ends with it. One left serving on its port, by
        # `review-docket serve` say, makes way: two servers over the same data would each sync,
        # read and watch the reviews.
        problem = ask_to_quit(port)
        if problem:
            return _cannot_open(desktop, problem, check)
        print(f"The Review Docket that was serving at {base} has stopped. The window runs its own now.")
    elif already == "other":
        return _cannot_open(desktop, f"Something else is using port {port}. Stop it, or choose another port with --port.", check)
    lock = None
    if not joined:
        # One asked to stop just now lets go of the data folder as it ends, a moment after its port.
        lock, problem = claim_data_for_window(config, port, check=bool(check), wait=LOCK_WAIT if already else 0.0)
        if problem:
            return _cannot_open(desktop, problem, check)
        server = serve_in_background(config, port, background_sync)
    try:
        return desktop.run(
            base, config.data_dir, keep_open=config.desktop.keep_open,
            terminal_theme=config.sessions.terminal_theme, check=Path(check) if check else None, config_path=config_path,
        )
    finally:
        if server is not None:
            server.stop()
        if lock is not None:
            lock.close()


def _cannot_open(desktop, problem: str, check: str | None) -> int:
    """Say why the window cannot open: on the terminal, and in a dialog for whoever opened it from their desktop."""
    print(f"error: {problem}", file=sys.stderr)
    if not check:                   # a self-check has nobody to close a dialog
        desktop.complain(problem)
    return 1


def ask_to_quit(port: int, wait: float = 20.0) -> str | None:
    """Ask the Review Docket serving on a local port to stop, and wait until it has. Returns what went wrong, if anything."""
    request = urllib.request.Request(f"http://127.0.0.1:{port}/quit", method="POST", data=b"")
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            answer.read()
    except urllib.error.HTTPError as error:
        if error.code == 409:
            return f"Review Docket's window is already open, serving at http://127.0.0.1:{port}."
        return (
            f"A Review Docket from before this version is serving at http://127.0.0.1:{port}, and cannot be asked "
            "to stop. It may be a review-docket serve left running in a terminal. Stop it, then open the window again."
        )
    except OSError as error:
        return f"Could not ask the Review Docket at http://127.0.0.1:{port} to stop: {error}"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if who_is_serving(port) is None:
            return None
        time.sleep(0.2)
    return f"The Review Docket at http://127.0.0.1:{port} was asked to stop, but has not."


def hold_window_lock(config: Config):
    """Claim the desktop window for this process. Returns the lock to keep hold of, or False if another has it.

    Two windows would share one browser profile, sign-in and all, and browsers do not
    take kindly to that. The lock lasts as long as the returned file stays open.
    """
    import fcntl

    path = config.data_dir / "desktop" / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    return handle


class DataInUse(Exception):
    """Another process serves the app over this data folder. `port` is where it said it serves, if it said."""

    def __init__(self, data_dir: Path, port: int | None) -> None:
        self.port = port
        where = f", serving at http://127.0.0.1:{port}" if port else ""
        super().__init__(
            f"Another Review Docket is already using {data_dir}{where}. Two would each sync with GitHub and have "
            "Claude read the same pull requests, and one a version apart takes the other's readings for out of date "
            "and reads them all again. Stop that one first, or give this one a data folder of its own with --config."
        )


def hold_data_lock(config: Config, port: int, wait: float = 0.0):
    """Claim the data folder for this process's server, and write down the port it serves on, for the desktop window
    to find. Returns the lock to keep hold of, which lasts as long as the file stays open. Raises DataInUse if another
    process has it after `wait` seconds.

    Two servers over the same data would each sync, have Claude read and watch the reviews. A preview server left
    running from before a change to Claude's prompt once read every pull request again on every sync, all afternoon,
    because the window's server, with the new prompt, wrote readings that the preview took for stale, and back.
    """
    import fcntl

    path = config.data_dir / SERVER_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")       # not "w": that would wipe the port the holder wrote down
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                handle.seek(0)
                said = handle.read()
                handle.close()
                raise DataInUse(config.data_dir, _port_in(said)) from None
            time.sleep(0.1)
    handle.seek(0)
    handle.truncate()
    handle.write(json.dumps({"port": port, "pid": os.getpid()}))
    handle.flush()
    return handle


def _port_in(text: str) -> int | None:
    try:
        port = json.loads(text).get("port")
    except (ValueError, AttributeError):
        return None
    return port if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536 else None


def claim_data_for_window(config: Config, port: int, *, check: bool, wait: float = 0.0):
    """Claim the data folder for the window's own server. Returns the lock and None, or None and why it cannot be had.

    A `review-docket serve` that has it is asked to make way, on whatever port it serves, as one on the window's own
    port is. A self-check asks nothing of anyone: it must never stop the app someone is using.
    """
    try:
        return hold_data_lock(config, port, wait), None
    except DataInUse as held:
        if check or held.port is None or held.port == port or who_is_serving(held.port) != "docket":
            return None, str(held)
        problem = ask_to_quit(held.port)
        if problem:
            return None, problem
        print(f"The Review Docket that was serving at http://127.0.0.1:{held.port} has stopped. The window runs its own now.")
    try:
        return hold_data_lock(config, port, LOCK_WAIT), None
    except DataInUse as held:
        return None, str(held)


def who_is_serving(port: int) -> str | None:
    """Say what answers on a local port: 'docket' for this app, 'other' for anything else, None for nothing."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            pass
    except OSError:
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sync/status", timeout=3) as answer:
            said = json.load(answer)
    except (OSError, ValueError):
        return "other"
    return "docket" if isinstance(said, dict) and "generation" in said else "other"


class BackgroundServer:
    """The web app, served from a thread of this process for as long as the process wants it."""

    def __init__(self, server, thread: threading.Thread) -> None:
        self.server = server
        self.thread = thread

    def stop(self, wait: float = 20.0) -> None:
        """Stop serving, and wait while the app winds down: it lets go of its terminals, and any reading ends.

        Without the wait the process would exit around a server still shutting down,
        and what the app does on its way out would be cut off.
        """
        self.server.should_exit = True
        self.thread.join(wait)


def serve_in_background(config: Config, port: int, background_sync: bool) -> BackgroundServer:
    """Run the web app on a thread of this process, and return once it is answering."""
    import uvicorn

    from .web import create_app

    # Loopback only, as with `serve`: the cache can hold sensitive pull requests.
    server = uvicorn.Server(uvicorn.Config(
        create_app(config, background_sync=background_sync), host="127.0.0.1", port=port, log_level="warning",
        timeout_graceful_shutdown=5,
    ))
    thread = threading.Thread(target=server.run, daemon=True, name="review-docket-server")
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        raise ConfigError(f"The app's own server did not start on port {port}.")
    return BackgroundServer(server, thread)


def run_list(
    conn: sqlite3.Connection, config: Config, store: StateStore, args: argparse.Namespace, *,
    as_json: bool = False, now: datetime | None = None,
) -> int:
    """Print the lanes, or with `as_json` the same pull requests as JSON for a script."""
    filters = Filters(
        group_by="none" if as_json else args.group_by,    # the JSON is one flat list, in the lanes' own order
        role=args.role,
        repo=args.repo,
        label=args.label,
        author=args.author.lstrip("@") if args.author else None,
    )
    # The sessions as they were last recorded, so that a review in hand puts a row where the app has it.
    sessions = SessionStore(config.sessions_db_path).by_pr()
    board = build_board(conn, config, store, filters, show_sensitive=args.show_sensitive, sessions=sessions, now=now)
    if not board.last_sync:
        # Kept off standard output for a script, which is expecting JSON there.
        print("Nothing synced yet. Run `review-docket sync` first.", file=sys.stderr if as_json else sys.stdout)
        return 1
    if as_json:
        print(json.dumps(board_json(board, lane=args.lane), indent=2))
        return 0

    print(f"{board.shown} of {board.total} pull requests, synced {synclog.ago(board.last_sync, datetime.now(timezone.utc))}.")
    for lane in board.lanes:
        if args.lane and lane.key != args.lane:
            continue
        if not lane.groups:
            continue
        print(f"\n{lane.title} ({lane.count})  {lane.hint}")
        for group in lane.groups:
            indent = "  "
            if group.title:
                print(f"  {group.title} ({len(group.rows)})")
                if group.note:
                    print(f"      {group.note}")
                indent = "    "
            for row in group.rows:
                print(_row_text(row, indent))
    return 0


def _row_text(row: PrView, indent: str) -> str:
    title = row.title if len(row.title) <= TITLE_WIDTH else row.title[: TITLE_WIDTH - 1] + "…"
    flags = [*(["pinned"] if row.pinned else []), *row.status.notes]
    if row.status.confidence == "low":
        flags.append("unsure")
    if row.status.read:
        flags.append("Claude's reading")
    tail = f"  [{', '.join(flags)}]" if flags else ""
    waiting = f", waiting {row.waiting}" if row.waiting else ""
    return (
        f"{indent}{row.ref}  {title}  @{row.author or '?'}  {row.updated} ago{waiting}{tail}\n"
        f"{indent}    {row.status.reason}"
    )


def board_json(board: Board, *, lane: str | None = None) -> dict:
    """The board for a script: each pull request once, in the order of the lanes, with where it stands.

    A flat list, where the board itself is lanes of groups and shows a row under every group it
    belongs to. Rows you snoozed, folded away at the foot of their lane, are here like any other. Times are as GitHub gave
    them, for the script to work ages out from. A masked pull request has no repository, number,
    address or title, as in the lanes the command prints.
    """
    rows: dict[str, PrView] = {}
    for each in board.lanes:
        if lane and each.key != lane:
            continue
        for group in (*each.groups, *each.snoozed):
            for row in group.rows:
                rows.setdefault(row.id, row)
    return {
        "viewer": board.viewer,
        "last_sync": board.last_sync,
        "total": board.total,
        "masked": board.hidden_count,
        "pull_requests": [_row_json(row) for row in rows.values()],
    }


def _row_json(row: PrView) -> dict:
    status, session = row.status, row.session
    return {
        "id": row.id,
        "repo": None if row.hidden else row.repo,
        "number": None if row.hidden else int(row.ref.rpartition("#")[2]),
        "url": None if row.hidden else row.url,
        "title": None if row.hidden else row.title,
        "masked": row.hidden,
        "author": row.author,
        "draft": row.is_draft,
        "labels": list(row.labels),
        "ci": row.ci,
        "pinned": row.pinned,
        "snoozed": row.snoozed,
        "role": status.role,
        "lane": status.lane,
        "reason": status.reason,
        "confidence": status.confidence,
        "waiting_on": list(status.waiting_on),
        "blockers": list(row.blockers),
        "notes": list(status.notes),
        # What put it in its lane: a move of yours, Claude's reading ('moved', 'settled' or 'noted'),
        # and the lane it would otherwise be in, when something took it out of one.
        "moved_by_you": status.overridden,
        "reading": status.read,
        "was": status.was,
        "since": status.since,
        "last_activity_at": row.updated_at,
        "sessions": row.session_count,
        # The session the row shows, of however many it has.
        "session": session and {
            "id": session.id,
            "state": session.kind,
            "needs_you": session.needs_you,
            "is_review": session.reviews,
            "touched_at": session.touched_at,
        },
    }


def run_show(conn: sqlite3.Connection, config: Config, store: StateStore, args: argparse.Namespace) -> int:
    repo, _, number = args.ref.partition("#")
    if not number.isdigit():
        print("error: expected owner/repo#number", file=sys.stderr)
        return 1
    found = conn.execute(
        "SELECT id FROM pull_requests WHERE repo = ? COLLATE NOCASE AND number = ?", (repo, int(number))
    ).fetchone()
    detail = found and build_detail(
        conn, config, store, found["id"], show_sensitive=args.show_sensitive, event_limit=args.events
    )
    if not detail:
        print(f"{args.ref} is not a tracked, open pull request in the cache. Has `review-docket sync` run?")
        return 1

    view, status = detail.view, detail.view.status
    print(f"{view.ref}  {view.title}")
    if view.url:
        print(view.url)
    print(f"\n{LANE_TITLES[view.lane]}{' (moved by you)' if status.overridden else ''}: {status.reason}")
    for item in status.evidence:
        print(f"  - {item.text}" + (f"  {item.url}" if item.url and not view.hidden else ""))
    if status.notes:
        print(f"  notes: {', '.join(status.notes)}")
    reading = detail.reading
    if reading and reading.state == "read":
        print(f"\nClaude's reading ({reading.confidence} confidence, {reading.read} ago): {reading.move}")
        if reading.reason:
            print(f"  {reading.reason}")
        for who, when, text, _, spoken in reading.quotes:
            print(f"  - @{who}, {when} ago: {text[:120]}" if spoken else f"  - @{who} {text[:120]} {when} ago")
        if not reading.current:
            print("  Out of date: the pull request has changed since.")
        elif reading.rules_reason:
            print(f"  The rules alone say: {reading.rules_reason}")

    print()
    facts = [
        ("author", f"@{view.author}" if view.author else ""),
        ("branch", detail.branch),
        ("size", detail.size),
        ("checks", view.ci or "none reported"),
        ("reviews", "; ".join(f"@{login} {what} {when} ago" for login, what, when in detail.reviews)),
        ("asked to review", ", ".join(detail.requested)),
        ("labels", ", ".join(view.labels)),
        ("threads", f"{detail.threads['open']} of {detail.threads['total']} open"),
        ("tracked because", ", ".join(detail.tracked_because).replace("_", " ")),
    ]
    for inferred, path in detail.epic_paths:
        facts.append(("epic (inferred)" if inferred else "epic", " > ".join(path)))
    for name, value in facts:
        if value:
            print(f"{name + ':':<17}{value}")

    if detail.stack:
        print(f"\n{'Stack, bottom first' if detail.stack_kind == 'stack' else 'Related set'}:")
        for member in detail.stack:
            where = LANE_TITLES[member.lane].lower() if member.lane else "not tracked"
            print(f"  {member.marker:>3} {'*' if member.current else ' '} {member.ref}  {member.title[:TITLE_WIDTH]}  ({where})")

    if detail.events:
        print("\nRecent activity, newest first:")
    for event in detail.events:
        who = f"@{event.who}" if event.who else "someone"
        print(f"  {event.when:>4}  {who} {event.what}" + (f": {event.text[:100]}" if event.text else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
