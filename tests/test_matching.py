"""Matching your Claude sessions on this machine to the tracked pull requests that have none: `review-docket match`."""

import json
from datetime import datetime, timezone
from pathlib import Path

from dataclasses import replace

from review_docket import cli, matching
from review_docket.claude import LocalSession
from review_docket.config import parse_config
from review_docket.matching import Match, Said, find, names_in, read_said
from review_docket.sessions import MATCHED, WORKED, PullRequest, SessionManager, describe
from review_docket.state import StateStore
from review_docket.views import Filters, build_board

from .fakes import pr_node
from .test_sessions import a_cache

CORE = "openedx/openedx-core"
ONE, TWO, THREE, FOUR, FIVE, SIX, SEVEN, EIGHT = (f"{n}{n}{n}{n}{n}{n}{n}{n}-0000-4000-8000-000000000000" for n in range(1, 9))


def line(entry: dict, *, compact: bool = True) -> str:
    """One entry of a transcript, as Claude Code writes it (compact), or as Python would (with spaces)."""
    return json.dumps(entry, separators=(",", ":") if compact else None) + "\n"


def test_a_pull_request_is_named_by_its_address_or_short_form_in_any_case():
    assert names_in("Review https://github.com/OpenEdX/OpenEdX-Core/pull/978/files please") == {(CORE, 978)}
    assert names_in("see openedx/openedx-core#978, and (openedx/other#5).") == {(CORE, 978), ("openedx/other", 5)}
    assert names_in("openedx/openedx-core#9780") == {(CORE, 9780)}
    assert names_in("src/parser.py#L10 and #978 alone and issues/978") == set()


def opening(tool_id: str, *, command: str = "gh pr create --draft --title 'Fix it'", name: str = "Bash",
            sidechain: bool = False) -> dict:
    entry = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id, "name": name, "input": {"command": command}}]}}
    return {**entry, "isSidechain": True} if sidechain else entry


def answer(tool_id: str, text: str, *, error: bool = False, sidechain: bool = False) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": text, **({"is_error": True} if error else {})}
    entry = {"type": "user", "message": {"content": [block]}}
    return {**entry, "isSidechain": True} if sidechain else entry


def test_a_transcript_says_what_you_typed_what_the_session_opened_and_where_it_worked(tmp_path):
    folder = "/home/me/src/openedx-core/.claude/worktrees/fix"
    entries = [
        ({"type": "user", "cwd": folder, "gitBranch": "fix-parser",
          "message": {"content": "Review https://github.com/openedx/openedx-core/pull/978 please"}}, True),
        ({"type": "user", "cwd": folder, "gitBranch": "fix-parser",
          "message": {"content": [{"type": "text", "text": "and look at openedx/openedx-core#977 too"}]}}, False),
        (answer("toolu_0", "openedx/openedx-core#12 is open"), True),
        ({"type": "assistant", "message": {"content": [{"type": "text", "text": "It looks like github.com/openedx/other/pull/5."}]}}, True),
        ({"type": "user", "isMeta": True, "message": {"content": "openedx/openedx-core#7"}}, True),
        ({"type": "user", "isCompactSummary": True, "message": {"content": "We reviewed openedx/openedx-core#8."}}, True),
        ({"type": "user", "isSidechain": True, "message": {"content": "openedx/openedx-core#9"}}, True),
        ({"type": "attachment", "attachment": {"type": "instructions", "content": "See openedx/openedx-core#100."}}, True),
        ({"type": "user", "cwd": "/home/me/src/other", "gitBranch": "main", "message": {"content": "hello"}}, True),
        # Opened: with the GitHub command-line tool, and with a GitHub tool. What came back says which.
        (opening("toolu_1"), True), (answer("toolu_1", "https://github.com/openedx/openedx-core/pull/990\n"), True),
        (opening("toolu_2", name="mcp__github__create_pull_request"), False),
        (answer("toolu_2", "Created openedx/other#6"), False),
        # Not opened: looked at, a create that failed, and a helper's.
        (opening("toolu_3", command="gh pr view 991"), True), (answer("toolu_3", "openedx/openedx-core#991"), True),
        (opening("toolu_4"), True), (answer("toolu_4", "openedx/openedx-core#992 already exists", error=True), True),
        (opening("toolu_5", sidechain=True), True),
        (answer("toolu_5", "https://github.com/openedx/openedx-core/pull/993", sidechain=True), True),
    ]
    path = tmp_path / "session.jsonl"
    path.write_text("".join(line(entry, compact=compact) for entry, compact in entries) + "{not json at all openedx/x#1\n")
    said = read_said(path)
    # What you typed: not what tools gave back, Claude's words, Claude Code's own notes, summary or helpers, nor
    # what it loaded into the session from elsewhere.
    assert said.typed == {(CORE, 978), (CORE, 977)}
    assert said.opened == {(CORE, 990), ("openedx/other", 6)}
    assert said.worked == {(folder, "fix-parser"), ("/home/me/src/other", "main")}
    assert read_said(tmp_path / "gone.jsonl") == Said()


def pull(number: int, *, head: str = "", base: str = "master", repo: str = CORE, sensitive: bool = False) -> PullRequest:
    return PullRequest(
        id=f"PR{number}", repo=repo, number=number, title=f"Pull request {number}", url=f"https://github.com/{repo}/pull/{number}",
        author="alice", base_ref=base, head_ref=head or f"feature-{number}", is_sensitive=sensitive,
    )


def session(session_id: str, last_at: str = "2030-01-01T00:00:00Z") -> LocalSession:
    return LocalSession(session_id, "/work", "main", f"Session {session_id[:1]}", last_at)


def test_a_session_matches_by_what_you_typed_what_it_opened_or_its_branch_and_by_nothing_it_only_mentions():
    pulls = [pull(1, head="fix-one"), pull(2, head="main"), pull(3), pull(4), pull(5), pull(6, head="master", base="develop")]
    without = {"PR1", "PR2", "PR3", "PR5", "PR6"}                            # PR4 has a session already
    said = {
        ONE: Said(typed={(CORE, 1), ("openedx/untracked", 9)}),               # you named it, and nothing else tracked
        TWO: Said(worked={("/home/me/openedx-core", "fix-one"), ("/home/me/openedx-core", "main"), ("/x", "master")}),
        THREE: Said(opened={(CORE, 3)}),                                     # it opened it
        FOUR: Said(opened={(CORE, 3), (CORE, 5)}),                           # it opened a stack: each of them
        FIVE: Said(typed={(CORE, 2), (CORE, 4)}),                            # you named two, one of them with a session
        SIX: Said(worked={("/home/me/other-repo", "fix-one")}),               # its branch, but another repository's folder
        SEVEN: Said(typed={(CORE, 4)}, opened={(CORE, 4)}),                  # only one that has a session already
    }
    sessions = [session(ONE), session(TWO, "2030-01-02T00:00:00Z"), session(THREE), session(FOUR), session(FIVE),
                session(SIX), session(SEVEN), session(EIGHT)]
    found = find(pulls, without, sessions, said.get)                       # EIGHT is not on this machine: read says None
    assert [(match.pull.id, match.session.id, match.reasons) for match in found] == [
        ("PR1", TWO, ("branch",)),                                         # the one worked in most recently first
        ("PR1", ONE, ("typed",)),
        ("PR3", THREE, ("opened",)),
        ("PR3", FOUR, ("opened",)),
        ("PR5", FOUR, ("opened",)),
    ]
    assert found[0].why == "it worked on its branch, in its repository's folder"
    assert found[1].why == "you named it in a prompt" and found[2].why == "it opened this pull request"
    # Every sign that holds is given.
    both = find([pull(1, head="fix-one")], {"PR1"}, [session(ONE)],
                {ONE: Said(typed={(CORE, 1)}, opened={(CORE, 1)}, worked={("/src/openedx-core", "fix-one")})}.get)
    assert both[0].reasons == ("typed", "opened", "branch")


def test_a_match_is_work_when_the_session_opened_the_pull_request_or_the_pull_request_is_yours():
    theirs, mine = pull(1), replace(pull(2), author="Me")
    found = session(ONE)
    assert not Match(theirs, found, ("typed",)).is_work("me")                # a review of someone else's
    assert not Match(theirs, found, ("branch",)).is_work("me")               # a reviewer checks out the branch to try it
    assert Match(theirs, found, ("opened",)).is_work("me")                   # it opened it
    assert Match(mine, found, ("typed",)).is_work("me") and Match(mine, found, ("branch",)).is_work("me")    # any case
    assert not Match(mine, found, ("typed",)).is_work("")                    # with no viewer known, only opening it is


# --------------------------------------------------------------- the command


def a_claude_home(tmp_path, monkeypatch, sessions: dict[str, list[dict]]) -> Path:
    """Claude Code's folder, with a transcript for each session, each in a project folder of its own."""
    home = tmp_path / "claude"
    for index, (session_id, entries) in enumerate(sessions.items()):
        folder = home / "projects" / f"-work-{index}"
        folder.mkdir(parents=True)
        (folder / f"{session_id}.jsonl").write_text("".join(line(entry) for entry in entries))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def told(text: str, *, cwd: str = "/work/core", branch: str = "main", kind: str = "user") -> dict:
    content = text if kind == "user" else [{"type": "text", "text": text}]
    return {"type": kind, "cwd": cwd, "gitBranch": branch, "timestamp": "2029-12-30T09:00:00.000Z",
            "message": {"content": content} if kind == "user" else {"id": "m1", "model": "claude-opus-5-5", "content": content}}


def a_setup(tmp_path, monkeypatch):
    """Four tracked pull requests, one of them sensitive and one of them mine, and five sessions of mine: three that
    belong to one each, one in which Claude names two of them, and one in which Claude names one of them alone. Neither
    of those belongs to any."""
    conn = a_cache(
        (pr_node("PR2", CORE, 2, title="Add a cache", headRefName="add-cache"), "review-requested:@me"),
        (pr_node("PR3", CORE, 3, title="Fix the parser"), "review-requested:@me"),
        (pr_node("PR4", "openedx/openedx-core-ghsa-1234-abcd", 1, title="Secret fix", private=True), "review-requested:@me"),
        (pr_node("PR5", CORE, 5, title="My own fix", author={"__typename": "User", "login": "me"}), "author:@me"),
    )
    a_claude_home(tmp_path, monkeypatch, {
        ONE: [told("Review https://github.com/openedx/openedx-core/pull/3 for me"), told("Done.", kind="assistant")],
        TWO: [told("Open a pull request for this fix.", cwd="/home/me/openedx-core-ghsa-1234-abcd"),
              {**opening("toolu_1"), "cwd": "/home/me/openedx-core-ghsa-1234-abcd", "timestamp": "2029-12-30T09:01:00.000Z"},
              {**answer("toolu_1", "https://github.com/openedx/openedx-core-ghsa-1234-abcd/pull/1"),
               "cwd": "/home/me/openedx-core-ghsa-1234-abcd", "timestamp": "2029-12-30T09:02:00.000Z"}],
        THREE: [told("Which of mine are still open?"),
                told("openedx/openedx-core#2 and openedx/openedx-core#3 are open.", kind="assistant")],
        FOUR: [told("What is the cache work waiting on?"), told("openedx/openedx-core#2 waits on a review.", kind="assistant")],
        FIVE: [told("Carry on with openedx/openedx-core#5: the tests still fail."), told("Fixed.", kind="assistant")],
    })
    config = parse_config({"paths": {"data_dir": str(tmp_path / "var")}}, base_dir=tmp_path)
    return config, conn


def test_the_command_connects_the_sessions_that_match_and_says_why(tmp_path, monkeypatch, capsys):
    config, conn = a_setup(tmp_path, monkeypatch)
    manager = SessionManager(config)

    # Asked first only to say: nothing is connected.
    assert cli.run_match(config, conn, dry_run=True, show_sensitive=False, manager=manager) == 0
    said = capsys.readouterr().out
    assert "Looking through 5 Claude sessions on this machine for 4 pull requests that have none." in said
    assert "Would connect 3 sessions to 3 pull requests:" in said and "Nothing was connected (--dry-run)." in said
    assert f"openedx/openedx-core#3  Fix the parser\n    {ONE[:8]}  Review https://github.com/openedx/openedx-core/pull/3 for me" in said
    assert ": you named it in a prompt. As a review in hand." in said
    # Work on a pull request is said to be so: one the session opened, and one of mine.
    assert f"openedx/openedx-core#5  My own fix\n    {FIVE[:8]}" in said and said.count("As work on it, not a review.") == 2
    # A sensitive one is neither named nor described, and nor is its session.
    assert f"(sensitive)\n    {TWO[:8]}  (its title is hidden while sensitive pull requests are masked)" in said
    assert "ghsa" not in said.lower() and "Secret fix" not in said and "Open a pull request" not in said
    assert ": it opened this pull request" in said
    assert "1 pull request without a session still has none." in said          # PR2: only Claude mentioned it
    assert manager.store.all() == []

    # Then for real: each is connected, and says in its details that it was matched.
    assert cli.run_match(config, conn, dry_run=False, show_sensitive=True, manager=manager) == 0
    said = capsys.readouterr().out
    assert "Connected 3 sessions to 3 pull requests:" in said and "openedx/openedx-core-ghsa-1234-abcd#1  Secret fix" in said
    assert "Each says in its Claude tab's \u22ef menu that it was matched." in said
    assert 'Take a wrong one off with "Remove from this PR\'s list" there' in said
    by_pr = manager.store.by_pr()
    assert {pr_id: [found.id for found in found_for] for pr_id, found_for in by_pr.items()} == {"PR3": [ONE], "PR4": [TWO], "PR5": [FIVE]}
    assert [by_pr[pr_id][0].found_in for pr_id in ("PR3", "PR4", "PR5")] == [MATCHED, WORKED, WORKED]
    assert by_pr["PR3"][0].cwd == "/work/core"
    when = datetime(2030, 1, 1, tzinfo=timezone.utc)
    review, work = describe(by_pr["PR3"][0], when), describe(by_pr["PR5"][0], when)
    assert review.label == work.label == "Your session" and review.reviews and not work.reviews
    assert review.sentence.startswith("Matched to this pull request from what the session says.")
    assert work.sentence.startswith("Matched to this pull request from what the session says, as work on it, not a review of it.")

    # One matched before, judged a review then and work now, is made work, and the other way about.
    manager.store.relink(ONE, "PR3", WORKED)
    manager.store.relink(FIVE, "PR5", MATCHED)
    assert cli.run_match(config, conn, dry_run=False, show_sensitive=False, manager=manager) == 0
    said = capsys.readouterr().out
    assert "and judging again the 3 matches made before." in said and "Now counted differently, of the matches made before:" in said
    assert said.count(f"    {ONE[:8]}") == said.count(f"    {FIVE[:8]}") == 1 and TWO[:8] not in said
    assert "No session matched any of the pull requests that have none." in said             # PR2 still has none
    assert [manager.store.by_pr()[pr_id][0].found_in for pr_id in ("PR3", "PR5")] == [MATCHED, WORKED]
    # A session you took off the list is not matched again.
    manager.remove(ONE)
    assert cli.run_match(config, conn, dry_run=False, show_sensitive=False, manager=manager) == 0
    assert "Looking through 4 Claude sessions" in capsys.readouterr().out and "PR3" not in manager.store.by_pr()


def test_a_session_matched_as_work_does_not_move_a_pull_request_into_your_turn(tmp_path, monkeypatch, capsys):
    """A review in hand is your turn. Work on a pull request, such as the session that opened it, is no review."""
    config, conn = a_setup(tmp_path, monkeypatch)
    manager = SessionManager(config)
    manager.connect(matching.tracked_pulls(conn)[0], THREE, found_in=WORKED)        # PR2, which nobody has begun to review
    state = StateStore(config.state_dir, config.local_state_dir)

    def lane_of(pr_id: str) -> str:
        board = build_board(conn, config, state, Filters(), sessions=manager.store.by_pr())
        return next(lane.key for lane in board.lanes for group in lane.groups + lane.folded for row in group.rows if row.id == pr_id)

    manager.store.update(THREE, finished_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))     # worked in just now
    assert lane_of("PR2") == "not_started"
    manager.store.relink(THREE, "PR2", MATCHED)
    assert lane_of("PR2") == "your_turn"


def test_the_command_says_so_when_there_is_nothing_to_match(tmp_path, monkeypatch, capsys):
    config, conn = a_setup(tmp_path, monkeypatch)
    empty = a_cache()
    assert cli.run_match(config, empty, dry_run=False, show_sensitive=False) == 1
    assert "Nothing synced yet." in capsys.readouterr().out
    manager = SessionManager(config)
    for pr_id, (repo, number) in {"PR2": (CORE, 2), "PR3": (CORE, 3), "PR4": ("openedx/openedx-core-ghsa-1234-abcd", 1), "PR5": (CORE, 5)}.items():
        manager.store.add(id=f"{number}0000000-0000-4000-8000-00000000000{number}", pr_id=pr_id, repo=repo, number=number, is_sensitive=0,
                          name="x", profile="review", profile_label="Full review", model="opus", effort="high", permission_mode="auto",
                          state="finished", cwd="/work", created_at="2030-01-01T00:00:00Z")
    assert cli.run_match(config, conn, dry_run=False, show_sensitive=False, manager=manager) == 0
    assert "Every tracked pull request has a Claude session already." in capsys.readouterr().out


def test_the_command_is_on_the_command_line(tmp_path, monkeypatch, capsys):
    config, conn = a_setup(tmp_path, monkeypatch)
    conn.close()
    seen = {}
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    monkeypatch.setattr(cli.db, "connect", lambda path: a_cache())
    monkeypatch.setattr(cli, "run_match", lambda config, conn, **options: seen.update(options) or 0)
    assert cli.main(["match", "--dry-run", "--show-sensitive"]) == 0
    assert seen == {"dry_run": True, "show_sensitive": True}
    assert set(matching.REASONS) == {"typed", "opened", "branch"}
