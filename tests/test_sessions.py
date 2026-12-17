import json
import os
import signal
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from review_docket.checkout import Checkout, CheckoutError
from review_docket.claude import WRAP_UP_TOOL, Opened
from review_docket.config import parse_config
from review_docket.github import GitHubError
from review_docket.pending import Comment, Draft, Outcome
from review_docket.sessions import (
    BLANK,
    PullRequest,
    SessionError,
    SessionManager,
    SessionStore,
    describe,
    draft_of,
    for_tab,
    foremost,
    render_prompt,
    review_file,
)

PR = PullRequest(
    id="PR1", repo="acme/widgets", number=7, title="Fix the parser", url="https://github.com/acme/widgets/pull/7",
    author="alice", base_ref="main", head_ref="alice/fix", is_sensitive=False,
)
SECRET = PullRequest(
    id="PR9", repo="acme/widgets-ghsa-1234", number=2, title="SQL injection in search", url="https://github.com/acme/widgets-ghsa-1234/pull/2",
    author="bob", base_ref="main", head_ref="fix", is_sensitive=True,
)


class FakeRun:
    """Stands in for the Claude Code process: running until a test says how it exited."""

    def __init__(self, pid):
        self.pid = pid
        self.code = None

    def poll(self):
        return self.code


class World:
    """A session manager with everything outside this app replaced by something a test can steer."""

    def __init__(self, tmp_path, **settings):
        raw = {
            "sessions": {"notes_dir": "notes", **settings.pop("sessions", {})},
            "profiles": settings.pop("profiles", {
                "review": {"label": "Full review", "model": "opus", "effort": "high", "skills": ["me:my-style"]},
                "quick": {"model": "haiku", "effort": "low", "prompt": "Look at {url} in {checkout}. Notes: {notes_dir}/{repo_name}"},
            }),
            **settings,
        }
        self.config = parse_config(raw, base_dir=tmp_path)
        self.now = "2030-01-01T12:00:00Z"
        self.launched = []
        self.runs = {}
        self.signals = []
        self.checkout_error = None
        self.checkout_note = ""
        self.launch_error = None
        self.prepared_in = []        # the checkout_dir each checkout was asked for
        self.known_to_desktop = set()
        self.handed_over = []
        self.focused = []
        self.hand_over_result = Opened(True)
        self.transcripts = {}
        self.local = []              # the sessions of yours on this machine that Claude Code lists, newest first
        self.posted = []
        self.post_outcome = Outcome(True, "Posted to GitHub as a pending review.")
        self.manager = SessionManager(
            self.config,
            prepare=self.prepare,
            launcher=self.launch,
            hand_over=self.hand_over,
            focus=self.focus,
            desktop_knows=lambda session_id: session_id in self.known_to_desktop,
            find_transcript=lambda session_id: self.transcripts.get(session_id),
            recent_sessions=lambda most=30: self.local[:most],
            is_running=lambda pid, session_id: False,
            kill=lambda pid, signum: self.signals.append((pid, signum)),
            spawn=lambda work, *args: work(*args),
            clock=lambda: self.now,
            post_review=self.post_review,
        )

    def post_review(self, pr_id, draft, commit):
        self.posted.append((pr_id, draft, commit))
        if isinstance(self.post_outcome, Exception):
            raise self.post_outcome
        return self.post_outcome

    def draft(self, session_id, review=None, *, written=None):
        """Write the review a first pass would leave for the app to post. `written` dates the file."""
        session = self.get(session_id)
        path = review_file(self.config.notes_dir_for(sensitive=session.is_sensitive), session.repo, session.number)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(review or {"body": "Looks right.", "comments": [{"path": "a.py", "line": 3, "body": "Hm."}]}))
        at = datetime.fromisoformat(written or self.now).timestamp()
        os.utime(path, (at, at))
        return path

    def prepare(self, *, repos_dir, checkouts_dir, clone_url, repo, number, base_ref, checkout_dir=None):
        self.prepared_in.append(checkout_dir)
        if self.checkout_error:
            raise CheckoutError(self.checkout_error)
        return Checkout((checkout_dir or checkouts_dir / repo) / f"pr-{number}", "abc123", self.checkout_note)

    def launch(self, command, *, cwd, prompt_path, log_path, error_path):
        if self.launch_error:
            raise self.launch_error
        run = FakeRun(pid=5000 + len(self.launched))
        self.launched.append({"command": command, "cwd": cwd, "prompt": prompt_path.read_text(), "log": log_path, "errors": error_path})
        log_path.write_text("")
        error_path.write_text("")
        self.runs[command[command.index("--session-id") + 1]] = run
        return run

    def hand_over(self, claude, session_id, cwd):
        self.handed_over.append((claude, session_id, cwd))
        return self.hand_over_result

    def focus(self, session_id):
        self.focused.append(session_id)
        return Opened(True)

    def write(self, session_id, *lines):
        with (self.config.session_logs_dir / f"{session_id}.jsonl").open("a") as log:
            for line in lines:
                log.write(json.dumps(line) + "\n")

    def finish(self, session_id, *, cost=1.5, code=0, **result):
        self.write(session_id, {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": cost,
                                "num_turns": 3, "result": "Draft is ready.", **result})
        self.runs[session_id].code = code
        # The first pass ends when its log was last written. Pin that to the test's clock.
        ended = datetime.fromisoformat(self.now.replace("Z", "+00:00")).timestamp()
        os.utime(self.config.session_logs_dir / f"{session_id}.jsonl", (ended, ended))
        self.manager.tick()

    def get(self, session_id):
        return self.manager.store.get(session_id)

    def view(self, session_id, now=None):
        return describe(self.get(session_id), datetime.fromisoformat((now or self.now).replace("Z", "+00:00")))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def said(model="claude-opus-5-5", **usage):
    return {"type": "assistant", "message": {"id": f"m{len(usage)}{sum(usage.values())}", "model": model, "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "git diff"}}], "usage": usage}}


# ---------------------------------------------------------------- starting


def test_start_checks_out_the_code_and_runs_claude_beside_the_notes(world):
    session = world.manager.start(PR)
    assert world.get(session.id).state == "running"
    launched = world.launched[0]
    command = launched["command"]
    assert launched["cwd"] == world.config.sessions.notes_dir          # the trusted folder, not the checkout
    # The checkout's files to work on, and nothing else of it: see claude.working_in.
    assert "--add-dir" not in command
    assert json.loads(command[command.index("--settings") + 1]) == {
        "permissions": {"additionalDirectories": [str(world.config.checkouts_dir / "acme/widgets/pr-7")]}
    }
    assert command[command.index("--model") + 1] == "opus"
    assert command[command.index("--effort") + 1] == "high"
    assert command[command.index("--name") + 1] == "Review widgets#7: Fix the parser"
    assert "https://github.com/acme/widgets/pull/7" in launched["prompt"]
    assert "Use the me:my-style skill for this." in launched["prompt"]
    assert (world.config.sessions.notes_dir / "widgets").is_dir()
    recorded = world.get(session.id)
    assert (recorded.head_sha, recorded.pid, recorded.profile_label) == ("abc123", 5000, "Full review")


def test_a_repository_with_a_folder_of_its_own_is_checked_out_there(tmp_path):
    mounted = tmp_path / "my-clone" / ".claude" / "review-docket"
    world = World(tmp_path, sessions={"checkouts_by_repo": {"acme/widgets": str(mounted)}})
    session = world.manager.start(PR)
    assert world.prepared_in == [mounted]
    assert world.get(session.id).checkout == str(mounted / "pr-7")
    world.manager.start_blank(SECRET)                    # another repository: the usual place
    assert world.prepared_in[-1] is None


def _folders(command):
    return json.loads(command[command.index("--settings") + 1])["permissions"]["additionalDirectories"]


def _tools(command):
    return command[command.index("--allowedTools") + 1:] if "--allowedTools" in command else []


ENVIRONMENTS = {
    "box": {
        "label": "Dev box",
        "allowed_tools": ["Bash(docker exec *)", "Bash(git *)"],
        "prompt": "The code is at /mnt/pr-{number} in the box. Change nothing in {repo_name} but that.",
    },
    "clones": {"label": "my clones"},
}


def test_an_environment_gives_a_review_more_to_work_with_on_top_of_its_profile(tmp_path):
    mine = tmp_path / "Projects"
    mine.mkdir()
    world = World(
        tmp_path,
        profiles={"review": {"label": "Full review", "allowed_tools": ["Bash(git *)"]}, "plain": {}},
        environments={"box": {**ENVIRONMENTS["box"], "add_dirs": [str(mine)]}, "clones": {"add_dirs": [str(mine)]}},
    )
    session = world.manager.start(PR, environments=["box", "clones", "box"])
    command = world.launched[0]["command"]
    checkout = str(world.config.checkouts_dir / "acme/widgets/pr-7")
    # Its folders are given as files, as the checkout is, never with --add-dir, which would load what is in them.
    # A folder two environments name is given once, and so is a tool both the profile and an environment allow.
    assert "--add-dir" not in command
    assert _folders(command) == [checkout, str(mine)]
    assert _tools(command) == ["Bash(git *)", "Bash(docker exec *)"]
    # What it says comes after the profile's prompt, its placeholders filled.
    prompt = world.launched[0]["prompt"]
    assert prompt.endswith("\n\nThe code is at /mnt/pr-7 in the box. Change nothing in widgets but that.\n")
    assert prompt.startswith("Review pull request https://github.com/acme/widgets/pull/7.")
    # The session remembers it was given them, and says so.
    assert world.get(session.id).environments == (("box", "Dev box"), ("clones", "Clones"))
    assert world.view(session.id).how == "Full review using Dev box and Clones, with fable at high effort"

    # The terminal that carries it on has them too, as they are set up now and while their folders are there.
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    Path(checkout).mkdir(parents=True)
    command, _ = world.manager.terminal_command(session.id)
    assert _folders(command) == [checkout, str(mine)]
    assert _tools(command) == ["Bash(git *)", "Bash(docker exec *)"]
    assert "--append-system-prompt" not in command          # what they say was in its prompt, and is in its transcript
    mine.rmdir()
    command, _ = world.manager.terminal_command(session.id)
    assert _folders(command) == [checkout]

    # A review given none has only its profile's.
    other = world.manager.start(SECRET, profile="plain")
    command = world.launched[1]["command"]
    assert len(_folders(command)) == 1 and _tools(command) == []
    assert "/mnt/" not in world.launched[1]["prompt"]
    assert world.get(other.id).environments == () and world.view(other.id).how == "Plain, with fable at high effort"


def test_a_terminal_leaves_out_an_environment_taken_out_of_the_config(tmp_path):
    world = World(tmp_path, environments={"box": ENVIRONMENTS["box"]})
    session = world.manager.start(PR, environments=["box"])
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    world.manager.config = replace(world.config, sessions=replace(world.config.sessions, environments=()))
    command, _ = world.manager.terminal_command(session.id)
    assert _tools(command) == []
    assert "Dev box" in world.view(session.id).how                  # what it was given is still said


def test_an_environment_that_is_not_there_starts_nothing(tmp_path):
    world = World(tmp_path, environments={"box": {"label": "Dev box", "add_dirs": ["no-such-folder"]}})
    with pytest.raises(SessionError, match="There is no environment called 'tutor'"):
        world.manager.start(PR, environments=["tutor"])
    with pytest.raises(SessionError, match=r"Dev box environment's add_dirs names .*no-such-folder, which is not a folder"):
        world.manager.start(PR, environments=["box"])
    assert world.manager.store.all() == [] and world.prepared_in == []
    world.manager.start(PR)                    # chosen only when asked for: a review without it starts
    assert len(world.launched) == 1


def test_model_and_effort_can_be_chosen_for_one_review(world):
    session = world.manager.start(PR, profile="quick", model="sonnet", effort="xhigh")
    command = world.launched[0]["command"]
    assert command[command.index("--model") + 1] == "sonnet"
    assert command[command.index("--effort") + 1] == "xhigh"
    assert world.get(session.id).profile == "quick"
    assert world.launched[0]["prompt"].startswith("Look at https://github.com/acme/widgets/pull/7 in ")


def test_another_model_and_effort_are_the_default_profiles_review_with_both_chosen(world):
    session = world.manager.start(PR, model="sonnet", effort="low")
    command = world.launched[0]["command"]
    assert command[command.index("--model") + 1] == "sonnet"
    assert command[command.index("--effort") + 1] == "low"
    recorded = world.get(session.id)
    assert (recorded.profile, recorded.profile_label) == ("review", "Full review")


@pytest.mark.parametrize("choice, message", [
    ({"profile": "nope"}, "no review profile"),
    ({"model": "opus; rm -rf /", "effort": "high"}, "model name"),
    ({"model": "opus", "effort": "extreme"}, "Effort must be"),
    # Another model and effort are chosen together: one without the other is not a choice.
    ({"model": "sonnet"}, "Choose both a model and an effort"),
    ({"effort": "low"}, "Choose both a model and an effort"),
])
def test_refuses_choices_it_does_not_understand(world, choice, message):
    with pytest.raises(SessionError, match=message):
        world.manager.start(PR, **choice)
    assert world.launched == [] and world.manager.store.all() == []


def test_a_sensitive_review_keeps_its_notes_and_title_on_this_machine(world):
    world.manager.start(SECRET)
    launched = world.launched[0]
    assert launched["cwd"] == world.config.data_dir / "notes"
    assert str(world.config.sessions.notes_dir) not in launched["prompt"]
    name = launched["command"][launched["command"].index("--name") + 1]
    assert "SQL injection" not in name
    assert not (world.config.sessions.notes_dir / "widgets-ghsa-1234").exists()


def test_starting_is_off_until_a_notes_folder_is_configured(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    manager = SessionManager(config)
    assert not manager.enabled
    with pytest.raises(SessionError, match="notes_dir"):
        manager.start(PR)


def test_one_review_per_pull_request_and_a_limit_overall(tmp_path):
    world = World(tmp_path, sessions={"max_running": 2})
    world.manager.start(PR)
    with pytest.raises(SessionError, match="already running"):
        world.manager.start(PR)
    world.manager.start(SECRET)
    third = PullRequest(**{**vars(PR), "id": "PR3", "number": 8})
    with pytest.raises(SessionError, match="limit"):
        world.manager.start(third)


def test_a_failed_checkout_is_reported_on_the_session(world):
    world.checkout_error = "`git fetch` failed: repository not found"
    session = world.manager.start(PR)
    recorded = world.get(session.id)
    assert recorded.state == "failed"
    assert "repository not found" in recorded.error
    assert world.launched == []
    assert world.view(session.id).can_open is False
    assert not world.view(session.id).can_open             # it never began: its Claude tab can only say why


def test_a_missing_claude_command_is_explained(world):
    world.launch_error = FileNotFoundError("claude")
    session = world.manager.start(PR)
    assert "Install Claude Code" in world.get(session.id).error


def test_the_prompt_mentions_a_checkout_that_could_not_be_updated(world):
    world.checkout_note = "The checkout has uncommitted changes, so it was left at the commit it was on."
    session = world.manager.start(PR)
    assert "uncommitted changes" in world.launched[0]["prompt"]
    assert "uncommitted changes" in world.get(session.id).note


# ---------------------------------------------------------------- watching


def test_a_running_review_shows_what_claude_is_doing_and_an_estimate(world):
    session = world.manager.start(PR)
    world.write(session.id, {"type": "system", "subtype": "init", "model": "claude-opus-5-5"},
                said(input_tokens=1_000_000, output_tokens=100_000))
    world.manager.tick()
    view = world.view(session.id)
    assert (view.kind, view.label) == ("running", "Reviewing")
    assert view.model == "claude-opus-5-5"
    assert view.activity[-1][1] == "$ git diff"
    assert view.cost == "~$6.00"                 # 1M input at $4, 100K output at $20
    assert view.can_stop and not view.can_open and view.live
    assert view.cost_usd == 6.0 and view.cost_estimated


def test_a_running_review_hands_its_usage_figures_to_the_meter_once(world):
    given = []
    world.manager.on_usage = lambda info, **known: given.append((info, known))
    session = world.manager.start(PR)
    figures = {"unifiedWindows": {"five_hour": {"utilization": 0.4, "resetsAt": 1, "status": "allowed"}}}
    world.write(session.id, {"type": "system", "subtype": "init", "model": "claude-fable-5-2"},
                {"type": "rate_limit_event", "rate_limit_info": figures, "written_at": "2026-12-17T04:42:02.676Z"})
    world.manager.tick()
    world.manager.tick()
    assert given == [(figures, {"model": "claude-fable-5-2", "at": "2026-12-17T04:42:02.676Z"})]


def test_a_finished_review_records_the_exact_cost(world):
    session = world.manager.start(PR)
    world.write(session.id, said(input_tokens=10))
    world.finish(session.id, cost=3.21)
    recorded = world.get(session.id)
    assert (recorded.state, recorded.run_cost_usd, recorded.run_turns, recorded.pid) == ("finished", 3.21, 3, None)
    view = world.view(session.id)
    assert (view.kind, view.label, view.cost) == ("ready", "Review ready", "$3.21")
    assert "as Claude Code reported it" in view.cost_detail
    assert recorded.run_summary == "Draft is ready."           # kept, though no page shows it
    assert view.can_open and view.can_remove and view.needs_you and not view.live


@pytest.mark.parametrize("result, expected", [
    ({"subtype": "error_max_budget_usd", "is_error": True}, "spending limit"),
    ({"subtype": "error_during_execution", "is_error": True, "result": "The model is overloaded."}, "overloaded"),
])
def test_a_review_that_ends_badly_says_why(world, result, expected):
    session = world.manager.start(PR)
    world.finish(session.id, **result)
    recorded = world.get(session.id)
    assert recorded.state == "failed"
    assert expected in recorded.error
    assert recorded.run_cost_usd == 1.5               # it still cost what it cost


def test_a_review_that_dies_without_a_word_reports_what_it_printed(world):
    session = world.manager.start(PR)
    world.launched[0]["errors"].write_text("Error: Invalid API key\n")
    world.runs[session.id].code = 1
    world.manager.tick()
    recorded = world.get(session.id)
    assert (recorded.state, recorded.error) == ("failed", "Error: Invalid API key")


def test_a_review_started_before_a_restart_is_picked_up_again(world):
    session = world.manager.start(PR)
    world.write(session.id, said(input_tokens=10))
    # A new app process: nothing in memory, only the record and the log on disk.
    alive = {"yes": True}
    again = SessionManager(world.config, is_running=lambda pid, session_id: alive["yes"], clock=lambda: world.now)
    again.tick()
    assert again.store.get(session.id).state == "running"
    world.write(session.id, {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 2.0})
    alive["yes"] = False
    again.tick()
    assert again.store.get(session.id).state == "finished"
    assert again.store.get(session.id).run_cost_usd == 2.0


def test_a_review_caught_mid_checkout_by_a_restart_is_marked_failed(world):
    world.manager._spawn = lambda work, *args: None       # the thread that would prepare it died with the old process
    session = world.manager.start(PR)
    world.manager._preparing.clear()
    world.manager.tick()
    assert world.get(session.id).state == "preparing"     # too soon to tell
    world.now = "2030-01-01T12:01:00Z"
    world.manager.tick()
    recorded = world.get(session.id)
    assert recorded.state == "failed" and "restarted" in recorded.error


# ---------------------------------------------------------------- stopping


def test_stop_ends_the_run_and_everything_it_started(world):
    session = world.manager.start(PR)
    world.write(session.id, said(input_tokens=1_000_000))
    world.manager.stop(session.id)
    assert world.signals == [(5000, signal.SIGTERM)]
    assert world.view(session.id).label == "Stopping"

    world.now = "2030-01-01T12:00:30Z"                    # it ignored the polite request
    world.manager.tick()
    assert world.signals[-1] == (5000, signal.SIGKILL)

    world.runs[session.id].code = -9
    world.manager.tick()
    recorded = world.get(session.id)
    assert recorded.state == "stopped"
    assert world.view(session.id).cost == "~$4.00"   # no exact figure, so the estimate stands
    assert world.view(session.id).can_open                # what it did so far can still be picked up in Claude


def test_remove_forgets_the_session_and_its_log_but_not_a_running_one(world):
    session = world.manager.start(PR)
    with pytest.raises(SessionError, match="Stop the review"):
        world.manager.remove(session.id)
    world.finish(session.id)
    world.manager.remove(session.id)
    assert world.get(session.id) is None
    assert list(world.config.session_logs_dir.iterdir()) == []
    with pytest.raises(SessionError, match="not in the list"):
        world.manager.remove(session.id)


# ------------------------------------------------------------- blank sessions


def test_a_blank_session_gets_a_checkout_and_begins_in_a_terminal_with_nothing_asked(world):
    started = world.manager.start_blank(PR)
    session = world.get(started.id)
    assert (session.state, session.profile, session.profile_label, session.name) == ("finished", BLANK, "Blank session", "Work on widgets#7")
    # The default profile's model and effort, and Claude Code's own permissions: it asks you.
    assert (session.model, session.effort, session.permission_mode) == ("opus", "high", "")
    notes = world.config.notes_dir_for(sensitive=False)
    assert session.cwd == str(notes) and session.checkout.endswith("acme/widgets/pr-7") and session.head_sha == "abc123"
    assert world.launched == []                            # no first pass
    view = world.view(session.id)
    assert (view.kind, view.label) == ("open", "Idle") and view.can_open and not view.can_post
    assert view.sentence == "You started it here under a minute ago, as work on the pull request, not a review of it."
    assert not view.reviews                                # work, not a review in hand
    assert view.how == "Blank session, with opus at high effort"

    # Its terminal begins it, under its own ID and name, with the checkout's files to work on.
    Path(session.checkout).mkdir(parents=True)
    command, cwd = world.manager.terminal_command(session.id)
    assert command[:9] == ["claude", "--session-id", session.id, "--name", "Work on widgets#7", "--model", "opus", "--effort", "high"]
    assert "--resume" not in command and "--permission-mode" not in command and "-p" not in command
    assert command[9] == "--settings" and session.checkout in command[10] and cwd == notes
    # Until Claude Code has a record of it, the desktop app cannot take it.
    with pytest.raises(SessionError, match="until you ask it something"):
        world.manager.open(session.id)
    # Once it has, it is carried on like any other.
    world.transcripts[session.id] = notes / "transcript.jsonl"
    command, _ = world.manager.terminal_command(session.id)
    assert command[:3] == ["claude", "--resume", session.id] and "--permission-mode" not in command


def test_a_blank_session_takes_a_name_a_model_and_an_effort(world):
    named = world.manager.start_blank(PR, name="  Draft\tthe fix\n ", model="sonnet", effort="low")
    session = world.get(named.id)
    assert (session.name, session.model, session.effort) == ("Draft the fix", "sonnet", "low")
    with pytest.raises(SessionError, match="does not look like a model name"):
        world.manager.start_blank(PR, model="opus; rm -rf /")
    with pytest.raises(SessionError, match="Effort must be one of"):
        world.manager.start_blank(PR, effort="lots")


def test_a_blank_session_is_given_environments_as_a_review_is_with_what_they_say_on_its_system_prompt(tmp_path):
    mine = tmp_path / "Projects"
    mine.mkdir()
    world = World(
        tmp_path, environments={"box": {**ENVIRONMENTS["box"], "add_dirs": [str(mine)]}, "clones": {"add_dirs": [str(mine)]}},
    )
    started = world.manager.start_blank(PR, environments=["box", "clones", "box"])
    session = world.get(started.id)
    assert session.environments == (("box", "Dev box"), ("clones", "Clones"))
    assert world.view(session.id).how == "Blank session using Dev box and Clones, with opus at high effort"

    # Its terminal begins it with their folders and tools, and with what they say, filled in as a review's prompt is,
    # on the end of the system prompt: a blank session has no prompt of its own.
    checkout = session.checkout
    Path(checkout).mkdir(parents=True)
    told = "The code is at /mnt/pr-7 in the box. Change nothing in widgets but that."
    command, _ = world.manager.terminal_command(session.id)
    assert command[:9] == ["claude", "--session-id", session.id, "--name", "Work on widgets#7", "--model", "opus", "--effort", "high"]
    assert command[command.index("--append-system-prompt") + 1] == told
    assert _folders(command) == [checkout, str(mine)] and _tools(command) == ["Bash(docker exec *)", "Bash(git *)"]
    # Carried on, it is told again, for Claude Code keeps what it was first told only until it compacts.
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    command, _ = world.manager.terminal_command(session.id)
    assert command[:3] == ["claude", "--resume", session.id]
    assert command[command.index("--append-system-prompt") + 1] == told
    assert _folders(command) == [checkout, str(mine)] and _tools(command) == ["Bash(docker exec *)", "Bash(git *)"]

    # One given none, or none that says anything, is told nothing.
    for given in ([], ["clones"]):
        plain = world.manager.start_blank(PR, environments=given)
        command, _ = world.manager.terminal_command(plain.id)
        assert "--append-system-prompt" not in command and "--allowedTools" not in command
    # As for a review, an environment there is no such thing as, or whose folder is gone, starts nothing.
    with pytest.raises(SessionError, match="no environment called 'nope'"):
        world.manager.start_blank(PR, environments=["nope"])
    mine.rmdir()
    with pytest.raises(SessionError, match="which is not a folder"):
        world.manager.start_blank(PR, environments=["box"])


def test_a_blank_session_waits_for_a_first_pass_that_would_share_its_checkout(world):
    review = world.manager.start(PR)
    with pytest.raises(SessionError, match="once its first pass is over"):
        world.manager.start_blank(PR)
    world.finish(review.id)
    assert world.get(world.manager.start_blank(PR).id).state == "finished"


def test_a_blank_session_whose_checkout_fails_says_so(world):
    world.checkout_error = "No such branch."
    failed = world.get(world.manager.start_blank(PR).id)
    assert (failed.state, failed.error) == ("failed", "No such branch.")
    view = world.view(failed.id)
    assert (view.kind, view.label, view.sentence) == ("failed", "Failed", "The session could not be got ready.")
    assert not view.can_open


def test_blank_sessions_need_a_notes_folder(tmp_path):
    world = World(tmp_path, sessions={"notes_dir": ""})
    with pytest.raises(SessionError, match="notes_dir"):
        world.manager.start_blank(PR)


# ----------------------------------------------------------------- opening


def test_open_hands_the_session_to_the_desktop_app_once_then_only_focuses_it(world):
    session = world.manager.start(PR)
    with pytest.raises(SessionError, match="still running"):
        world.manager.open(session.id)
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")

    world.manager.open(session.id)
    assert world.handed_over == [("claude", session.id, world.config.sessions.notes_dir)]
    assert world.get(session.id).opened_at == world.now
    assert world.get(session.id).seen_at == world.now           # it is in front of you there: that is looking at it
    assert world.view(session.id).kind == "open"

    world.known_to_desktop.add(session.id)
    world.manager.open(session.id)
    assert world.focused == [session.id] and len(world.handed_over) == 1


def test_a_terminal_carries_the_session_on_where_and_how_its_first_pass_ran(world):
    session = world.manager.start(PR, profile="quick", model="sonnet", effort="medium")
    with pytest.raises(SessionError, match="still running"):
        world.manager.terminal_command(session.id)
    world.finish(session.id)
    with pytest.raises(SessionError, match="no record of this session"):
        world.manager.terminal_command(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")

    # The checkout is named only while it is still there to work on. Claude Code's theme follows the terminal's light
    # or dark, as the terminal follows the desktop, for this session alone.
    command, cwd = world.manager.terminal_command(session.id)
    assert cwd == world.config.sessions.notes_dir
    assert command == [
        "claude", "--resume", session.id, "--model", "sonnet", "--effort", "medium", "--permission-mode", "auto",
        "--settings", '{"theme": "auto"}',
    ]
    checkout = world.config.checkouts_dir / "acme/widgets" / "pr-7"
    checkout.mkdir(parents=True)
    command, _ = world.manager.terminal_command(session.id)
    assert command[-2] == "--settings" and "--add-dir" not in command and command.count("--settings") == 1
    assert json.loads(command[-1]) == {"permissions": {"additionalDirectories": [str(checkout)]}, "theme": "auto"}

    with pytest.raises(SessionError, match="not in the list"):
        world.manager.terminal_command("no-such-session")


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_a_terminal_kept_dark_or_light_leaves_claude_codes_theme_as_yours(tmp_path, theme):
    world = World(tmp_path, sessions={"terminal_theme": theme})
    session = world.manager.start(PR)
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    command, _ = world.manager.terminal_command(session.id)
    assert "--settings" not in command                    # nothing of the theme, and no checkout to name
    checkout = world.config.checkouts_dir / "acme/widgets" / "pr-7"
    checkout.mkdir(parents=True)
    command, _ = world.manager.terminal_command(session.id)
    assert "theme" not in json.loads(command[command.index("--settings") + 1])


def test_a_terminal_keeps_the_tools_its_profile_allows(tmp_path):
    world = World(tmp_path, profiles={"review": {"allowed_tools": ["Bash(git *)", "Read"]}})
    session = world.manager.start(PR)
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    command, _ = world.manager.terminal_command(session.id)
    assert command[command.index("--allowedTools") + 1:] == ["Bash(git *)", "Read"]


def test_a_terminal_cannot_start_in_a_folder_that_has_gone(world):
    session = world.manager.start(PR)
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    world.manager.store.update(session.id, cwd=str(world.config.sessions.notes_dir / "gone"))
    with pytest.raises(SessionError, match="no longer there"):
        world.manager.terminal_command(session.id)


def test_opening_a_first_pass_in_a_terminal_is_not_looking_at_it(world):
    """A Claude panel on show opens the terminal by itself when the first pass ends, whether or not you are there."""
    session = world.manager.start(PR)
    world.finish(session.id)
    assert world.view(session.id).kind == "ready" and not world.view(session.id).in_terminal

    world.manager.note_opened(session.id)
    first = world.get(session.id).opened_at
    assert first == world.now
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("ready", "Review ready", True)
    assert view.sentence.endswith("You have not looked at it yet.")
    world.now = "2030-01-01T13:00:00Z"
    world.manager.note_opened(session.id)                    # only the first time is recorded
    assert world.get(session.id).opened_at == first
    world.manager.note_opened("no-such-session")             # and a session that has gone is no error

    before = world.manager.store.version()
    world.manager.note_seen(session.id)                      # its terminal took the keyboard
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("open", "Idle", False)
    assert view.sentence.endswith("and you have looked at it.")
    assert world.manager.store.version() != before           # the row says something new: the pages are told
    seen = world.manager.store.version()
    world.now = "2030-01-01T13:05:00Z"
    world.manager.note_seen(session.id)                      # looked at again, with nothing new to see
    assert world.get(session.id).seen_at == world.now and world.manager.store.version() == seen
    world.manager.note_seen("no-such-session")

    at = datetime(2030, 1, 1, 13, tzinfo=timezone.utc)
    running = describe(world.get(session.id), at, in_terminal=True)
    # The page marks a session in a terminal on its own. Its sentence does not say so again.
    assert running.in_terminal and running.sentence == describe(world.get(session.id), at).sentence
    assert running.label == "Idle"                           # the label is its standing, as before

    assert world.manager.also_in_desktop(session.id) is False
    world.known_to_desktop.add(session.id)
    assert world.manager.also_in_desktop(session.id) is True


def test_open_passes_on_why_the_desktop_app_refused(world):
    session = world.manager.start(PR)
    world.finish(session.id)
    with pytest.raises(SessionError, match="no record of this session"):
        world.manager.open(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    world.hand_over_result = Opened(False, "--desktop isn't available on this platform")
    with pytest.raises(SessionError, match="isn't available"):
        world.manager.open(session.id)
    assert world.get(session.id).opened_at is None


# ---------------------------------------------- carrying on in the desktop app


def transcript_line(kind, at, *, stop=None, tool=False, usage=None, words="ok", entrypoint=None):
    """One message in a session's transcript. `entrypoint` is where it was written: "cli" for a terminal, "claude-desktop"
    for the Claude desktop app."""
    content = [{"type": "tool_use", "name": "Bash", "input": {"command": "pytest"}}] if tool else [{"type": "text", "text": words}]
    message = {"content": content}
    if kind == "assistant":
        message.update(id=at, model="claude-opus-5-5", stop_reason=stop, usage=usage or {})
    line = {"type": kind, "timestamp": at, "message": message}
    if entrypoint:
        line["entrypoint"] = entrypoint
    return json.dumps(line) + "\n"


def test_later_turns_show_who_has_the_next_move_and_what_they_cost(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id, cost=2.0)
    finished = world.get(session.id).finished_at
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    # The first pass itself is in the transcript too, and must not be counted twice.
    transcript.write_text(transcript_line("assistant", "2000-01-01T00:00:00.000Z", stop="end_turn", usage={"output_tokens": 1_000_000}))
    world.manager.tick(transcripts=True)
    assert world.get(session.id).later_state is None
    assert world.view(session.id).cost == "$2.00"

    assert finished == "2030-01-01T12:00:00Z"
    later = "2030-01-01T13:00:00.000Z"
    with transcript.open("a") as handle:
        handle.write(transcript_line("user", later, words="What about the tests?"))
        handle.write(transcript_line("assistant", later.replace("00.000", "05.000"), stop="tool_use", tool=True, usage={"output_tokens": 50_000}))
    world.now = later.replace("00.000Z", "10Z")
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    assert (view.kind, view.label, view.live) == ("working", "Working", True)
    assert view.activity[-1][1] == "$ pytest"
    assert view.cost == "~$3.00"                     # $2.00 exactly, plus 50K output tokens at $20 a million
    assert "$2.00 for the first pass" in view.cost_detail and "about $1.00 since" in view.cost_detail

    with transcript.open("a") as handle:
        handle.write(transcript_line("assistant", later.replace("00.000", "40.000"), stop="end_turn", usage={"output_tokens": 50_000}))
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    # A turn that ends asks nothing of you, but nobody has looked at what it did.
    assert (view.kind, view.label, view.needs_you) == ("done", "Finished", True)
    assert view.sentence == "Claude finished its turn under a minute ago. You have not looked at it since."
    assert view.cost == "~$4.00"


def a_turn_ended_at(world, tmp_path, at="2030-01-01T13:00:40.000Z"):
    """A finished review that was carried on, with Claude's latest turn ended at `at`. Returns the session and its transcript."""
    session = world.manager.start(PR)
    world.finish(session.id)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    transcript.write_text(
        transcript_line("user", "2030-01-01T13:00:00.000Z", words="What about the tests?")
        + transcript_line("assistant", at, stop="end_turn")
    )
    world.now = "2030-01-01T13:00:45Z"
    world.manager.tick(transcripts=True)
    return session, transcript


def tool_line(at, tool_id, name="AskUserQuestion", **given):
    """Claude calling a tool: by default, asking you a question."""
    content = [{"type": "tool_use", "id": tool_id, "name": name, "input": given}]
    message = {"id": at, "model": "claude-opus-5-5", "stop_reason": "tool_use", "usage": {}, "content": content}
    return json.dumps({"type": "assistant", "timestamp": at, "message": message}) + "\n"


def result_line(at, tool_id):
    """What came back from a tool call: for a question, your answer."""
    content = [{"type": "tool_result", "tool_use_id": tool_id, "content": "The first one."}]
    return json.dumps({"type": "user", "timestamp": at, "message": {"content": content}}) + "\n"


def test_input_is_needed_only_while_claude_waits_for_your_answer(world, tmp_path):
    """It used to say so after every turn Claude finished that you had not looked at, asked or not."""
    session, transcript = a_turn_ended_at(world, tmp_path)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("done", "Finished", True)

    with transcript.open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T13:06:00.000Z", words="Go on."))
        handle.write(tool_line("2030-01-01T13:06:20.000Z", "toolu_1"))
    world.now = "2030-01-01T13:06:22Z"
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("asking", "Input needed", True)
    assert view.sentence.startswith("Claude asked you something")

    # However long it waits, it is waiting on your answer, not silent mid-task.
    world.now = "2030-01-01T14:00:00Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Input needed"

    # You answer, and Claude carries on, then finishes.
    with transcript.open("a") as handle:
        handle.write(result_line("2030-01-01T14:00:05.000Z", "toolu_1"))
    world.now = "2030-01-01T14:00:06Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Working"
    with transcript.open("a") as handle:
        handle.write(transcript_line("assistant", "2030-01-01T14:01:00.000Z", stop="end_turn"))
    world.now = "2030-01-01T14:01:02Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Finished"


def test_a_turn_the_desktop_app_ends_waiting_on_your_answer_needs_input(world, tmp_path):
    session, transcript = a_turn_ended_at(world, tmp_path)
    with transcript.open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T13:06:00.000Z", words="Fix it."))
        handle.write(tool_line("2030-01-01T13:06:20.000Z", "toolu_1", name=WRAP_UP_TOOL, ask="Which fix first?", blocked=True))
        handle.write(result_line("2030-01-01T13:06:21.000Z", "toolu_1"))
        handle.write(transcript_line("assistant", "2030-01-01T13:06:30.000Z", stop="end_turn", words="There are two ways."))
    world.now = "2030-01-01T13:06:32Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Input needed"

    with transcript.open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T13:08:00.000Z", words="The first."))
    world.now = "2030-01-01T13:08:02Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Working"


def test_a_question_asked_and_answered_between_two_looks_leaves_the_row_as_it_was(world, tmp_path):
    session, transcript = a_turn_ended_at(world, tmp_path)
    with transcript.open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T13:06:00.000Z", words="Go on."))
        handle.write(tool_line("2030-01-01T13:06:02.000Z", "toolu_1", name="ExitPlanMode"))
        handle.write(result_line("2030-01-01T13:06:30.000Z", "toolu_1"))
        handle.write(transcript_line("assistant", "2030-01-01T13:07:00.000Z", stop="end_turn"))
    world.now = "2030-01-01T13:07:02Z"
    before = world.manager.store.version()
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Finished"
    assert world.manager.store.version() == before          # nothing the row shows has changed: the pages are not told


def a_turn(transcript, asked, ended, *, entrypoint="cli"):
    """Add a turn to a transcript: you ask at `asked`, and Claude ends its turn at `ended`."""
    with transcript.open("a") as handle:
        handle.write(transcript_line("user", asked, words="And now?", entrypoint=entrypoint))
        handle.write(transcript_line("assistant", ended, stop="end_turn", entrypoint=entrypoint))


def test_a_turn_that_ends_while_you_are_in_its_terminal_is_one_you_saw(world, tmp_path):
    session, transcript = a_turn_ended_at(world, tmp_path)
    world.manager.note_seen(session.id)
    assert world.view(session.id).label == "Idle"
    world.manager.has_keyboard = lambda session_id: session_id == session.id
    a_turn(transcript, "2030-01-01T13:06:00.000Z", "2030-01-01T13:07:00.000Z")
    world.now = "2030-01-01T13:07:02Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Idle" and world.get(session.id).seen_at == world.now

    # You go elsewhere, and Claude finishes the next turn while you are away.
    world.manager.has_keyboard = lambda session_id: False
    a_turn(transcript, "2030-01-01T13:08:00.000Z", "2030-01-01T13:09:00.000Z")
    world.now = "2030-01-01T13:09:02Z"
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("done", "Finished", True)


def test_a_turn_taken_in_the_desktop_app_is_never_news_here(world, tmp_path):
    """The desktop app marks what you have not read there itself."""
    session, transcript = a_turn_ended_at(world, tmp_path)
    world.manager.note_seen(session.id)
    a_turn(transcript, "2030-01-01T13:06:00.000Z", "2030-01-01T13:07:00.000Z", entrypoint="claude-desktop")
    world.now = "2030-01-01T13:07:02Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Idle"
    # The same turn taken in a terminal, here or anywhere else, is news until you look at it.
    a_turn(transcript, "2030-01-01T13:08:00.000Z", "2030-01-01T13:09:00.000Z", entrypoint="cli")
    world.now = "2030-01-01T13:09:02Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Finished"


def test_a_turn_that_begins_and_ends_between_two_looks_is_news_all_the_same(world, tmp_path):
    session, transcript = a_turn_ended_at(world, tmp_path)
    world.now = "2030-01-01T13:05:00Z"
    world.manager.note_seen(session.id)
    assert world.view(session.id).label == "Idle"
    before = world.manager.store.version()
    a_turn(transcript, "2030-01-01T13:06:00.000Z", "2030-01-01T13:07:00.000Z")
    world.now = "2030-01-01T13:07:02Z"
    world.manager.tick(transcripts=True)
    assert world.get(session.id).later_state == "waiting"           # as it was at the last look
    assert world.view(session.id).label == "Finished"
    assert world.manager.store.version() != before                  # and the pages are told


def test_a_row_shows_a_session_you_have_not_looked_at_before_a_newer_idle_one(world, tmp_path):
    first, _ = a_turn_ended_at(world, tmp_path)
    world.now = "2030-01-01T14:00:00Z"
    second = world.manager.start_blank(PR)
    views = [world.view(session.id) for session in world.manager.store.for_pr("PR1")]
    assert [view.kind for view in views] == ["open", "done"]          # newest first
    assert foremost(views).id == first.id and second.id != first.id


def test_a_session_file_from_before_these_columns_gains_them(tmp_path):
    import sqlite3

    from review_docket import sessions as module

    path = tmp_path / "sessions.db"
    old = module.SCHEMA
    for column, _ in module.ADDED_COLUMNS:
        line = next(line for line in old.splitlines() if line.strip().startswith(column + " "))
        old = old.replace(line + "\n", "")
    old = old.replace("revision          INTEGER NOT NULL DEFAULT 0,", "revision          INTEGER NOT NULL DEFAULT 0")
    conn = sqlite3.connect(path)
    conn.executescript(old)
    conn.execute(
        "INSERT INTO sessions (id, pr_id, repo, number, name, profile, profile_label, model, effort, permission_mode, state, created_at) "
        "VALUES ('s1', 'PR1', 'acme/widgets', 7, 'Review', 'review', 'Review', 'opus', 'high', 'auto', 'finished', '2030-01-01T00:00:00Z')"
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    store = SessionStore(path)
    kept = store.get("s1")
    assert (kept.state, kept.posted_at, kept.post_note, kept.environments) == ("finished", None, None, ())
    store.update("s1", post_note="Posted.")
    assert SessionStore(path).get("s1").post_note == "Posted."       # and a second opening changes nothing


def test_a_session_file_from_before_the_app_kept_track_of_what_you_looked_at_counts_it_all_looked_at(tmp_path, monkeypatch):
    """Except a first pass nobody has opened, which was news then and still is.

    A file from when the app last kept track of what you had seen has the column already, with values of its own.
    """
    import sqlite3

    from review_docket import sessions as module

    path = tmp_path / "sessions.db"
    conn = sqlite3.connect(path)
    conn.executescript(module.SCHEMA)
    insert = (
        "INSERT INTO sessions (id, pr_id, repo, number, name, profile, profile_label, model, effort, permission_mode, "
        "state, created_at, finished_at, opened_at, later_state, later_at, seen_at) "
        "VALUES (?, 'PR1', 'acme/widgets', 7, 'Review', ?, 'Review', 'opus', 'high', 'auto', ?, "
        "'2030-01-01T00:00:00Z', ?, ?, ?, ?, ?)"
    )
    conn.execute(insert, ("unopened", "review", "finished", "2030-01-01T01:00:00Z", None, None, None, None))
    conn.execute(insert, ("turn", "review", "finished", "2030-01-01T01:00:00Z", "2030-01-01T02:00:00Z", "waiting",
                          "2030-01-01T03:00:00.000Z", "2030-01-01T02:30:00Z"))
    conn.execute(insert, ("opened", "review", "finished", "2030-01-01T01:00:00Z", "2030-01-01T02:00:00Z", None, None, None))
    conn.execute(insert, ("running", "review", "running", None, None, None, None, None))
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    conn.close()

    monkeypatch.setattr(module, "now_utc", lambda: "2031-01-01T00:00:00Z")
    store = SessionStore(path)
    assert store.get("unopened").unread and store.get("unopened").seen_at is None
    for session_id in ("turn", "opened", "running"):
        assert store.get(session_id).seen_at == "2031-01-01T00:00:00Z" and not store.get(session_id).unread
    store.update("opened", seen_at=None)
    assert SessionStore(path).get("opened").seen_at is None       # a second opening changes nothing


def test_a_session_file_from_before_sessions_could_come_off_one_list_gains_what_that_needs(tmp_path):
    import sqlite3

    from review_docket import sessions as module

    path = tmp_path / "sessions.db"
    conn = sqlite3.connect(path)
    conn.executescript(module.SCHEMA.split("-- Sessions you took off one pull request's list")[0])
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    store = SessionStore(path)
    assert store.used() == {} and store.unlinked() == set()
    assert store.use("PR1", "s1", "2030-01-01T00:00:00Z") is True and store.used() == {"PR1": "s1"}


def test_a_session_that_goes_silent_mid_task_asks_to_be_checked(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    transcript.write_text(transcript_line("assistant", "2030-01-01T13:00:00.000Z", stop="tool_use", tool=True))
    world.now = "2030-01-01T13:00:30Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).kind == "working"
    world.now = "2030-01-01T13:10:00Z"
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("quiet", "Stuck?", True)
    assert "approval" in view.sentence


def test_a_stuck_session_can_be_set_back_to_idle_until_claude_writes_again(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    transcript.write_text(transcript_line("assistant", "2030-01-01T13:00:00.000Z", stop="tool_use", tool=True))
    world.now = "2030-01-01T13:10:00Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Stuck?"

    world.manager.clear_stuck(session.id)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("open", "Idle", False)
    assert view.sentence == "Claude was mid-task when it last wrote, 10m ago. You set it back to idle."
    # It stays so while nothing is written, here or in a reading begun afresh, as when the app starts again.
    world.now = "2030-01-01T14:00:00Z"
    world.manager.tick(transcripts=True)
    world.manager._later.clear()
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Idle"

    with transcript.open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T14:00:01.000Z", words="Go on."))
    world.manager.tick(transcripts=True)
    assert world.view(session.id).kind == "working"
    world.now = "2030-01-01T14:10:00Z"
    world.manager.tick(transcripts=True)
    assert world.view(session.id).label == "Stuck?"


def test_only_a_stuck_session_is_set_back_to_idle(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    transcript.write_text(transcript_line("assistant", "2030-01-01T13:00:00.000Z", stop="tool_use", tool=True))
    world.now = "2030-01-01T13:00:30Z"
    world.manager.tick(transcripts=True)
    world.manager.clear_stuck(session.id)          # Claude is at work: there is nothing to clear
    assert world.view(session.id).kind == "working"
    with pytest.raises(SessionError):
        world.manager.clear_stuck("00000000-0000-0000-0000-000000000000")


def test_a_session_compacted_after_its_turn_is_idle_not_stuck(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    transcript.write_text(transcript_line("assistant", "2030-01-01T13:00:00.000Z", stop="end_turn"))
    world.now = "2030-01-01T13:00:30Z"
    world.manager.tick(transcripts=True)
    world.manager.note_seen(session.id)
    assert world.view(session.id).label == "Idle"
    summary = json.loads(transcript_line("user", "2030-01-01T14:00:00.000Z", words="This session is being continued..."))
    with transcript.open("a") as handle:
        handle.write(json.dumps({**summary, "isCompactSummary": True, "isVisibleInTranscriptOnly": True}) + "\n")
    world.now = "2030-01-01T14:10:00Z"
    world.manager.tick(transcripts=True)
    view = world.view(session.id)
    assert (view.kind, view.label, view.needs_you) == ("open", "Idle", False)


def test_unpriced_models_are_counted_in_tokens_not_guessed(world, tmp_path):
    session = world.manager.start(PR)
    world.finish(session.id, cost=1.0)
    transcript = tmp_path / "transcript.jsonl"
    world.transcripts[session.id] = transcript
    line = json.loads(transcript_line("assistant", "2030-01-01T13:00:00.000Z", stop="end_turn", usage={"output_tokens": 1234}))
    line["message"]["model"] = "claude-next-9"
    transcript.write_text(json.dumps(line) + "\n")
    world.manager.tick(transcripts=True)
    detail = world.view(session.id).cost_detail
    assert "1,234 tokens used on claude-next-9, which has no listed price" in detail


# ------------------------------------------------------------------ wording


def test_the_board_changes_version_only_when_what_it_shows_changes(world):
    before, moving = world.manager.store.version()
    assert moving is False
    session = world.manager.start(PR)
    started, moving = world.manager.store.version()
    assert started != before and moving is True
    world.write(session.id, said(input_tokens=5))
    world.manager.tick()
    assert world.manager.store.version()[0] == started    # activity alone does not redraw the board
    world.finish(session.id)
    finished, moving = world.manager.store.version()
    assert finished != started and moving is False


def test_a_row_shows_the_session_that_matters_most(world):
    first = world.manager.start(PR)
    world.finish(first.id)
    world.now = "2030-01-01T12:30:00Z"
    second = world.manager.start(PR)
    views = [world.view(session.id) for session in world.manager.store.for_pr("PR1")]
    assert [view.kind for view in views] == ["running", "ready"]       # newest first
    assert foremost(views).id == second.id
    world.manager.stop(second.id)
    world.runs[second.id].code = -15
    world.manager.tick()
    views = [world.view(session.id) for session in world.manager.store.for_pr("PR1")]
    assert foremost(views).id == first.id                               # a ready review outranks a stopped one
    assert foremost([]) is None


def test_prompt_placeholders_are_filled_and_stray_braces_survive(tmp_path):
    config = parse_config({"profiles": {"x": {"prompt": "PR {number} of {owner}/{repo_name} by {author} onto {base}: {{keep}} {head_sha}"}}}, tmp_path)
    prompt = render_prompt(config.sessions.profiles[0], PR, checkout=tmp_path, notes_dir=tmp_path, head_sha="abc")
    assert prompt.startswith("PR 7 of acme/widgets by alice onto main: {keep} abc\n\n")


def test_every_prompt_says_your_notes_are_yours_to_keep(world, tmp_path):
    config = parse_config({"profiles": {"x": {"prompt": "Look at {url}. Mine are at {notes_file}."}}}, tmp_path)
    prompt = render_prompt(config.sessions.profiles[0], PR, checkout=tmp_path, notes_dir=Path("/notes"), head_sha="abc")
    assert prompt.startswith("Look at https://github.com/acme/widgets/pull/7. Mine are at /notes/widgets/pr-7-my-notes.md.\n\n")
    assert prompt.endswith(
        "I keep my own notes on this pull request in /notes/widgets/pr-7-my-notes.md, if I have written any.\n"
        "Read them when they help, but never change that file: it is mine.\n"
    )

    world.manager.start(PR)                       # where the Notes tab keeps them: beside Claude's own notes
    assert f"notes on this pull request in {world.config.sessions.notes_dir / 'widgets' / 'pr-7-my-notes.md'}," in world.launched[0]["prompt"]


# ------------------------------------------------------ the pending review


def test_a_first_pass_that_wrote_a_review_has_it_posted_as_a_pending_review(world):
    session = world.manager.start(PR)
    path = world.draft(session.id)
    assert path == world.config.sessions.notes_dir / "widgets" / "pr-7-review.json"
    assert world.posted == []                                # not while the first pass is still writing it
    world.finish(session.id)

    (sent,) = world.posted
    assert sent == ("PR1", Draft("Looks right.", (Comment("a.py", "Hm.", line=3),)), "abc123")
    kept = world.get(session.id)
    assert kept.posted_at == world.now and kept.post_note == "Posted to GitHub as a pending review."
    view = world.view(session.id)
    assert view.posted and view.can_post and view.post_note == "Posted to GitHub as a pending review."
    assert view.sentence.endswith("You have not looked at it yet. Its review is on GitHub as a pending review.")


def test_the_prompt_says_where_the_review_goes_and_asks_for_nothing_to_be_posted(world):
    session = world.manager.start(PR, profile="quick")
    assert "{review_file}" not in world.launched[0]["prompt"]
    world.finish(session.id)
    assert world.posted == [] and world.get(session.id).post_note is None      # that profile asks for no review: nothing to say

    from review_docket.config import DEFAULT_PROMPT, Profile

    prompt = render_prompt(Profile("review", "Review"), PR, checkout=Path("/co"), notes_dir=Path("/notes"), head_sha="abc")
    assert "write it to /notes/widgets/pr-7-review.json as JSON" in prompt
    assert '{"body": "The review\'s summary, in Markdown.",' in prompt           # the braces come out single
    assert "do not push or post anything to GitHub yourself" in prompt and "pending review" in prompt
    assert "{review_file}" in DEFAULT_PROMPT


def test_a_review_left_by_an_earlier_session_is_not_this_ones_to_post(world):
    session = world.manager.start(PR)
    world.draft(session.id, written="2029-12-31T00:00:00Z")      # from the last round, before this first pass began
    world.finish(session.id)
    assert world.posted == [] and draft_of(world.get(session.id)) is None
    assert not world.view(session.id).can_post
    with pytest.raises(SessionError, match="has not written a review to post"):
        world.manager.post_draft(session.id)


def test_a_draft_that_cannot_be_posted_is_noted_and_can_be_posted_by_hand_later(world):
    session = world.manager.start(PR)
    world.draft(session.id, {"body": "", "comments": []})
    world.finish(session.id)                                   # unasked: the reason is written down, nothing raised
    assert world.get(session.id).state == "finished" and world.posted == []
    view = world.view(session.id)
    assert not view.posted and view.can_post
    assert view.post_note == "The draft in pr-7-review.json was not posted: it has neither a summary nor any comments."

    # You ask Claude to put it right, in the terminal, and then post it yourself.
    world.now = "2030-01-01T12:30:00Z"
    world.draft(session.id)
    world.post_outcome = Outcome(False, "You already have a pending review on this pull request, so the draft was not posted.")
    with pytest.raises(SessionError, match="already have a pending review"):
        world.manager.post_draft(session.id)
    assert world.get(session.id).posted_at is None and "already have a pending review" in world.get(session.id).post_note

    world.post_outcome = GitHubError("Could not reach GitHub: timed out")
    with pytest.raises(SessionError, match="GitHub did not take the pending review: Could not reach GitHub"):
        world.manager.post_draft(session.id)

    world.post_outcome = Outcome(True, "Posted to GitHub as a pending review, with 1 comment on the lines.")
    world.manager.post_draft(session.id)
    assert world.get(session.id).posted_at == world.now and world.view(session.id).posted


def test_posting_is_only_for_a_first_pass_that_is_over_and_can_be_turned_off(tmp_path):
    world = World(tmp_path, sessions={"post_reviews": False})
    session = world.manager.start(PR)
    world.draft(session.id)
    with pytest.raises(SessionError, match="still running"):
        world.manager.post_draft(session.id)
    world.finish(session.id)
    assert world.posted == [] and world.get(session.id).post_note is None      # turned off: the draft stays a file
    assert world.view(session.id).can_post                                      # with the button to post it yourself
    world.manager.post_draft(session.id)
    assert len(world.posted) == 1 and world.get(session.id).posted_at
    with pytest.raises(SessionError, match="not in the list"):
        world.manager.post_draft("no-such-session")


def test_a_failed_first_pass_posts_nothing(world):
    session = world.manager.start(PR)
    world.draft(session.id)
    world.finish(session.id, code=1, is_error=True, subtype="error_during_execution")
    assert world.get(session.id).state == "failed" and world.posted == []


# ------------------------------------------------------------ sessions GitHub names

MINE = "11111111-1111-4111-8111-111111111111"
REVIEWED = "22222222-2222-4222-8222-222222222222"
THEIRS = "33333333-3333-4333-8333-333333333333"
COPIED = "44444444-4444-4444-8444-444444444444"
ELSEWHERE = "55555555-5555-4555-8555-555555555555"


def usage_block(session_id, newline="\n"):
    """The end of a description or review as Claude writes it, naming the session that did the work."""
    return newline.join([
        "Fixes the parser.", "", "---", "", "<details>", "<summary>Claude usage details</summary>", "",
        "Claude wrote the code and ran these on abc1234:", "", "- pytest: 12 passed.", "",
        "Model: Claude Opus 5.5 (`claude-opus-5-5`)", "", f"Session: `{session_id}`", "", "</details>",
    ])


def a_transcript(world, tmp_path, session_id, *, ended="2029-12-30T10:00:00.000Z"):
    """A session of mine on this machine: it began in a folder of its own, and ended a turn having written 100K tokens."""
    cwd = tmp_path / "work" / session_id[:4]
    cwd.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "transcripts" / f"{session_id}.jsonl"
    path.parent.mkdir(exist_ok=True)
    lines = [
        {"type": "user", "cwd": str(cwd), "timestamp": "2029-12-30T09:00:00.500Z", "message": {"content": "Open a pull request for it."}},
        {"type": "assistant", "cwd": str(cwd), "timestamp": ended,
         "message": {"id": "m1", "model": "claude-opus-5-5", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "Opened it."}], "usage": {"output_tokens": 100_000}}},
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    world.transcripts[session_id] = path
    return cwd


def a_cache(*prs):
    """The GitHub cache after a sync, with me as the viewer. Each PR is (node, how it was found)."""
    from review_docket import db
    from review_docket.sync import Syncer

    from .fakes import FakeGitHub

    github = FakeGitHub()
    for node, found_by in prs:
        github.add_pr(node, found_by)
    conn = db.connect_memory()
    Syncer(parse_config({}, base_dir=Path("/nonexistent")), conn, github).run()
    return conn


def naming_world(world, tmp_path):
    """My own pull request names the session that opened it. Alice's names one in my review, one in Bob's, and one in her description."""
    from .fakes import pr_node
    from .test_ai import review

    for session_id in (MINE, REVIEWED, THEIRS, COPIED):
        a_transcript(world, tmp_path, session_id)
    return a_cache(
        (pr_node("PR11", "acme/widgets", 11, author={"login": "me"}, viewerDidAuthor=True, body=usage_block(MINE, "\r\n")), "author:@me"),
        (pr_node(
            "PR12", "acme/widgets", 12, body=usage_block(COPIED),
            timelineItems={"totalCount": 3, "nodes": [
                review("E1", "me", "2029-12-30T10:00:00Z", "COMMENTED", usage_block(REVIEWED)),
                review("E2", "bob", "2029-12-30T11:00:00Z", "COMMENTED", usage_block(THEIRS)),
                review("E3", "me", "2029-12-30T12:00:00Z", "COMMENTED", usage_block(ELSEWHERE)),
            ]},
        ), "reviewed-by:@me"),
    )


def test_a_session_that_your_pull_request_or_your_review_names_joins_its_list(world, tmp_path):
    conn = naming_world(world, tmp_path)
    # Only my own description and my own reviews count, and only for a session on this machine.
    assert world.manager.find_named(conn) == [MINE, REVIEWED]
    assert {pr_id: [s.id for s in found] for pr_id, found in world.manager.store.by_pr().items()} == {"PR11": [MINE], "PR12": [REVIEWED]}

    session = world.get(MINE)
    assert (session.repo, session.number, session.found_in, session.state) == ("acme/widgets", 11, "description", "finished")
    assert (session.created_at, session.finished_at) == ("2029-12-30T09:00:00Z", "2029-12-30T10:00:00Z")
    view = world.view(MINE)
    assert (view.kind, view.label, view.needs_you, view.found_in) == ("open", "Idle", False, "description")
    assert view.sentence == "Named in this pull request's description. Claude last worked in it 2d ago."
    assert view.how == "A session of yours, with claude-opus-5-5"
    assert view.cost == "~$2.00"                    # 100K output tokens at $20 a million
    assert view.can_open and not view.can_post
    assert world.view(REVIEWED).sentence.startswith("Named in a review of yours.")

    # It carries on where it ran, with the model it used, and nothing a profile of this app would add.
    command, cwd = world.manager.terminal_command(MINE)
    assert command == ["claude", "--resume", MINE, "--model", "claude-opus-5-5", "--settings", '{"theme": "auto"}']
    assert cwd == Path(session.cwd) and cwd.name == MINE[:4]

    # Looking again finds nothing new.
    assert world.manager.find_named(conn) == []


def test_a_found_session_follows_what_happens_in_it_after(world, tmp_path):
    conn = naming_world(world, tmp_path)
    world.manager.find_named(conn)
    with world.transcripts[MINE].open("a") as handle:
        handle.write(transcript_line("user", "2030-01-01T11:00:00.000Z", words="Now address the review."))
        handle.write(transcript_line("assistant", "2030-01-01T11:59:00.000Z", stop="tool_use", tool=True, usage={"output_tokens": 50_000}))
    world.manager.tick(transcripts=True, named=False)
    view = world.view(MINE)
    assert (view.kind, view.label) == ("working", "Working")
    assert view.cost == "~$3.00"                    # and the new turn's tokens are counted on top


def test_a_stack_written_by_one_session_lists_it_under_each_pull_request(world, tmp_path):
    from .fakes import pr_node
    from .test_ai import review

    a_transcript(world, tmp_path, MINE)
    started = world.manager.start(PR)                    # a review started here, for PR1
    conn = a_cache(
        (pr_node("PR11", "acme/widgets", 11, author={"login": "me"}, viewerDidAuthor=True, body=usage_block(MINE)), "author:@me"),
        (pr_node("PR13", "acme/widgets", 13, author={"login": "me"}, viewerDidAuthor=True, body=usage_block(MINE)), "author:@me"),
        (pr_node("PR14", "acme/widgets", 14, timelineItems={"totalCount": 1, "nodes": [
            review("E1", "me", "2029-12-30T10:00:00Z", "COMMENTED", usage_block(started.id)),
        ]}), "reviewed-by:@me"),
    )
    assert world.manager.find_named(conn) == [MINE]
    by_pr = world.manager.store.by_pr()
    assert [(s.id, s.found_in) for s in by_pr["PR11"]] == [(MINE, "description")]
    assert [(s.id, s.found_in) for s in by_pr["PR13"]] == [(MINE, "description")]
    # A review started here and named in a review of another pull request is listed under that one too.
    assert [(s.id, s.found_in) for s in by_pr["PR14"]] == [(started.id, "review")]
    assert [(s.id, s.found_in) for s in by_pr["PR1"]] == [(started.id, None)]


def test_a_session_you_took_off_the_list_is_not_brought_back(world, tmp_path):
    conn = naming_world(world, tmp_path)
    world.manager.find_named(conn)
    world.manager.remove(MINE)
    assert world.get(MINE) is None
    assert world.manager.find_named(conn) == []
    assert world.get(MINE) is None and "PR11" not in world.manager.store.by_pr()


def test_the_watcher_looks_on_github_now_and_then_and_only_with_a_cache(world, tmp_path):
    conn = naming_world(world, tmp_path)
    looked = []
    world.manager.find_named = lambda: looked.append(world.manager._ticks)
    for _ in range(61):
        world.manager.tick()
    assert looked == [1, 31, 61]
    # With no cache yet, there is nothing to look in, and nothing is made.
    del world.manager.find_named
    assert world.manager.find_named() == [] and not world.config.cache_db_path.exists()
    conn.close()


def test_a_review_you_have_not_submitted_can_name_its_session_too(world, tmp_path):
    """A review a session drafted and left pending on GitHub is the plainest review in hand there is."""
    from .fakes import pr_node

    a_transcript(world, tmp_path, REVIEWED)
    pending = {"nodes": [{"createdAt": "2029-12-31T09:00:00Z", "body": usage_block(REVIEWED)}]}
    conn = a_cache((pr_node("PR15", "acme/widgets", 15, pendingReviews=pending), "review-requested:@me"))
    assert world.manager.find_named(conn) == [REVIEWED]
    assert [(s.id, s.found_in) for s in world.manager.store.by_pr()["PR15"]] == [(REVIEWED, "review")]
    assert world.manager.terminal_command(REVIEWED)[0][:3] == ["claude", "--resume", REVIEWED]


# ------------------------------------------------- sessions you connect


def test_a_session_of_yours_on_this_machine_can_be_connected_to_a_pull_request(world, tmp_path):
    a_transcript(world, tmp_path, MINE)
    session = world.manager.connect(PR, MINE)
    assert (session.id, session.pr_id, session.repo, session.number, session.found_in) == (MINE, "PR1", "acme/widgets", 7, "connected")
    assert [found.id for found in world.manager.store.for_pr("PR1")] == [MINE]
    view = world.view(MINE)
    assert (view.kind, view.label) == ("open", "Idle")
    assert view.sentence == "You connected it here. Claude last worked in it 2d ago."
    assert view.can_open
    command, cwd = world.manager.terminal_command(MINE)
    assert command[:3] == ["claude", "--resume", MINE] and cwd == Path(session.cwd)

    # Connected again, nothing changes. Connected to another pull request as well, it is that one's too.
    world.manager.connect(PR, MINE)
    world.manager.connect(SECRET, MINE)
    assert [found.id for found in world.manager.store.for_pr("PR1")] == [MINE]
    assert [(found.id, found.found_in) for found in world.manager.store.for_pr("PR9")] == [(MINE, "connected")]


def test_a_session_taken_off_the_list_comes_back_when_you_connect_it(world, tmp_path):
    a_transcript(world, tmp_path, MINE)
    world.manager.connect(PR, MINE)
    world.manager.remove(MINE)
    assert world.get(MINE) is None and MINE in world.manager.store.forgotten()
    world.manager.connect(PR, MINE)
    assert world.get(MINE) is not None and MINE not in world.manager.store.forgotten()


def test_only_a_session_on_this_machine_can_be_connected(world):
    with pytest.raises(SessionError, match="not on this machine"):
        world.manager.connect(PR, ELSEWHERE)
    with pytest.raises(SessionError, match="not a Claude Code session"):
        world.manager.connect(PR, "../../etc/passwd")
    assert world.manager.store.all() == []
    # A session that was not here, but is now, can be connected: being missing once is not remembered.
    world.transcripts[ELSEWHERE] = a_transcript_file = world.config.data_dir / "elsewhere.jsonl"
    a_transcript_file.parent.mkdir(parents=True, exist_ok=True)
    a_transcript_file.write_text(json.dumps({"type": "user", "cwd": "/tmp", "timestamp": "2029-12-31T09:00:00Z"}) + "\n")
    assert world.manager.connect(PR, ELSEWHERE).found_in == "connected"


def test_a_session_on_several_pull_requests_comes_off_one_list_and_stays_on_the_others(world, tmp_path):
    a_transcript(world, tmp_path, MINE)
    world.manager.connect(PR, MINE)
    world.manager.connect(SECRET, MINE)
    # Off the list of the one it was connected to first: the other keeps it, and so does the record.
    assert world.manager.remove(MINE, "PR1") is False
    by_pr = world.manager.store.by_pr()
    assert "PR1" not in by_pr and [s.id for s in by_pr["PR9"]] == [MINE]
    assert world.get(MINE) is not None and MINE not in world.manager.store.forgotten()
    assert world.manager.store.unlinked() == {(MINE, "PR1")}
    # Nothing that finds sessions puts it back there: not GitHub naming it, and not a match.
    assert world.manager.store.link(MINE, "PR1", "description") is False
    with pytest.raises(SessionError, match="took it off"):
        world.manager.connect(PR, MINE, found_in="matched")
    assert "PR1" not in world.manager.store.by_pr()
    # You connecting it there by hand does.
    world.manager.connect(PR, MINE)
    assert [s.id for s in world.manager.store.for_pr("PR1")] == [MINE] and world.manager.store.unlinked() == set()

    # Off the last list it is on, it is forgotten, as before.
    assert world.manager.remove(MINE, "PR1") is False
    assert world.manager.remove(MINE, "PR9") is True
    assert world.get(MINE) is None and MINE in world.manager.store.forgotten()
    assert world.manager.store.unlinked() == set() and world.manager.store.by_pr() == {}


def test_a_review_started_here_can_come_off_its_own_pull_requests_list_and_stay_on_another(world, tmp_path):
    started = world.manager.start(PR)
    world.finish(started.id)
    world.manager.store.link(started.id, "PR14", "review")
    assert world.manager.remove(started.id, "PR1") is False
    assert [pr_id for pr_id, listed in world.manager.store.by_pr().items() if listed] == ["PR14"]
    # Its log is kept while a list has it: it is the same session.
    assert (world.config.session_logs_dir / f"{started.id}.jsonl").exists()


def test_a_pull_requests_claude_tab_remembers_the_session_you_had_in_front_of_you(world, tmp_path):
    first = world.manager.start(PR)
    world.finish(first.id)
    world.now = "2030-01-01T12:30:00Z"
    second = world.manager.start(PR)
    world.finish(second.id)

    def views():
        return [world.view(session.id) for session in world.manager.store.for_pr("PR1")]

    # With none remembered, the tab shows what the row shows.
    assert for_tab(views(), None).id == foremost(views()).id == second.id
    assert world.manager.use("PR1", first.id) is True
    assert world.manager.use("PR1", first.id) is False           # the same again is no news
    assert world.manager.store.used() == {"PR1": first.id}
    assert for_tab(views(), first.id).id == first.id
    # Only one of its own sessions can be remembered for a pull request.
    a_transcript(world, tmp_path, MINE)
    world.manager.connect(SECRET, MINE)
    with pytest.raises(SessionError, match="not one of this pull request's"):
        world.manager.use("PR1", MINE)
    # Taken off its list, it is forgotten there too, and the tab goes back to what the row shows.
    world.manager.remove(first.id, "PR1")
    assert world.manager.store.used() == {}
    assert for_tab(views(), first.id).id == second.id


def test_a_tab_shows_a_review_that_never_started_to_say_why(world):
    session = world.manager.start(PR)
    world.manager.store.update(session.id, state="failed", started_at=None, error="No checkout.")
    view = world.view(session.id)
    assert not view.can_open
    assert for_tab([view], session.id) is view and for_tab([view], None) is view and for_tab([], None) is None


def test_a_rows_cost_is_all_its_sessions_together(world):
    from review_docket.sessions import total_cost

    first = world.manager.start(PR)
    world.finish(first.id, cost=1.5)
    world.now = "2030-01-01T12:30:00Z"
    second = world.manager.start(PR)

    def views():
        return [world.view(session.id) for session in world.manager.store.for_pr("PR1")]

    # One exact, one an estimate so far: the sum is an estimate.
    world.manager.store.update(second.id, run_estimate_usd=0.25)
    assert total_cost(views()) == ("~$1.75", "In all, across 2 sessions: about $1.75. Some of it is estimated from token counts.")
    # Both exact: the sum is exact.
    world.finish(second.id, cost=0.5)
    assert total_cost(views()) == ("$2.00", "In all, across 2 sessions: $2.00, as Claude Code reported it.")
    # A single session's cost is its own, said its own way.
    assert total_cost(views()[:1]) == (views()[0].cost, views()[0].cost_detail)
    assert total_cost([]) == (None, None)


def test_the_sessions_you_could_connect_are_claude_codes_own_list(world):
    from review_docket.claude import LocalSession

    world.local = [LocalSession(MINE, "/work", "main", "Fix it", "2030-01-01T11:00:00Z")]
    assert world.manager.local_sessions() == world.local
    assert world.manager.local_sessions(most=0) == []
