import json
import os
from pathlib import Path

import pytest

from review_docket import claude
from review_docket.claude import DESKTOP_APP, Follower, Reading, Usage, estimate_cost
from review_docket.config import Price


def assistant(message_id, blocks, *, at=None, model="claude-opus-5-5", stop=None, usage=None, **extra):
    entry = {
        "type": "assistant",
        "message": {"id": message_id, "model": model, "content": blocks, "stop_reason": stop, "usage": usage or {}},
        **extra,
    }
    if at:
        entry["timestamp"] = at
    return json.dumps(entry)


def user(blocks, *, at=None, **extra):
    entry = {"type": "user", "message": {"content": blocks}, **extra}
    if at:
        entry["timestamp"] = at
    return json.dumps(entry)


def text(words):
    return {"type": "text", "text": words}


def tool(name, **given):
    return {"type": "tool_use", "name": name, "input": given}


# ------------------------------------------------------------- reading


def test_reads_a_headless_run_to_its_result():
    reading = Reading()
    for line in [
        json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": "s"}),
        assistant("m1", [tool("Bash", command="git  diff\n--stat")], stop="tool_use", usage={"input_tokens": 10, "output_tokens": 5}),
        user([{"type": "tool_result", "content": "a.py | 2 +-"}]),
        assistant("m2", [text("All done.")], stop="end_turn", usage={"input_tokens": 20, "output_tokens": 7}),
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 1.25, "num_turns": 2}),
    ]:
        reading.feed(line, seen_at="2030-01-01T00:00:00Z")
    assert reading.model == "claude-opus-5-5"
    assert reading.result["total_cost_usd"] == 1.25
    assert reading.last_kind == "ended"
    assert [item.text for item in reading.activity] == ["$ git diff --stat", "All done."]
    assert reading.activity[0].at == "2030-01-01T00:00:00Z"
    assert reading.usage["claude-opus-5-5"].input == 30
    assert reading.usage["claude-opus-5-5"].output == 12


def test_counts_a_reply_once_however_many_entries_it_is_written_as():
    """A transcript writes one entry per piece of a reply, each repeating the reply's token counts."""
    reading = Reading()
    usage = {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 1000}
    reading.feed(assistant("m1", [text("Looking.")], usage=usage, at="2030-01-01T00:00:01.000Z"))
    reading.feed(assistant("m1", [tool("Read", file_path="/x/a.py")], usage=usage, stop="tool_use", at="2030-01-01T00:00:02.000Z"))
    reading.finish()
    counted = reading.usage["claude-opus-5-5"]
    assert (counted.input, counted.output, counted.cache_read) == (100, 40, 1000)
    assert reading.last_kind == "tool"
    assert [item.text for item in reading.activity] == ["Looking.", "Read /x/a.py"]


def test_ignores_everything_up_to_the_cutoff():
    reading = Reading(since="2030-01-01T10:00:00Z")
    reading.feed(assistant("m1", [text("First pass.")], stop="end_turn", usage={"output_tokens": 500}, at="2030-01-01T09:59:59.500Z"))
    # Written in the same second the first pass ended: still the first pass.
    reading.feed(assistant("m2", [text("Summary.")], stop="end_turn", usage={"output_tokens": 500}, at="2030-01-01T10:00:00.900Z"))
    reading.finish()
    assert reading.usage == {}
    assert reading.last_kind is None

    reading.feed(user([text("And the tests?")], at="2030-01-01T10:05:00.000Z"))
    assert reading.last_kind == "prompt"
    reading.feed(assistant("m3", [text("They pass.")], stop="end_turn", usage={"output_tokens": 30}, at="2030-01-01T10:05:09.000Z"))
    reading.finish()
    assert reading.last_kind == "ended"
    assert reading.last_at == "2030-01-01T10:05:09.000Z"
    assert reading.usage["claude-opus-5-5"].output == 30


def test_an_interrupted_turn_is_waiting_not_working():
    reading = Reading()
    reading.feed(assistant("m1", [tool("Bash", command="pytest")], stop="tool_use"))
    assert reading.last_kind == "tool"
    reading.feed(user([text("[Request interrupted by user for tool use]")]))
    assert reading.last_kind == "ended"


def test_compacting_a_session_is_no_new_turn():
    """Claude Code compacts a session that sits idle, and writes the summary as a message of yours. Nothing answers it."""
    reading = Reading()
    reading.feed(assistant("m1", [text("Done.")], stop="end_turn", at="2030-01-01T10:00:00.000Z"))
    reading.feed(json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                             "timestamp": "2030-01-01T10:55:00.000Z"}))
    reading.feed(user("This session is being continued from a previous conversation...", at="2030-01-01T10:55:00.000Z",
                      isCompactSummary=True, isVisibleInTranscriptOnly=True))
    assert (reading.last_kind, reading.last_at) == ("ended", "2030-01-01T10:00:00.000Z")


def test_compacting_a_session_leaves_a_question_unanswered():
    reading = Reading()
    reading.feed(assistant("m1", [{**tool("AskUserQuestion"), "id": "toolu_1"}], stop="tool_use"))
    reading.feed(user("This session is being continued from a previous conversation...", isCompactSummary=True))
    assert reading.asking and reading.last_kind == "tool"


def asked(message_id, name="AskUserQuestion", tool_id="toolu_1", **given):
    return assistant(message_id, [{**tool(name, **given), "id": tool_id}], stop="tool_use")


def answered(tool_id="toolu_1"):
    return user([{"type": "tool_result", "tool_use_id": tool_id, "content": "The first one."}])


@pytest.mark.parametrize("name", ["AskUserQuestion", "ExitPlanMode"])
def test_claude_is_asking_until_its_question_is_answered(name):
    reading = Reading()
    reading.feed(asked("m1", name))
    assert reading.asking and reading.last_kind == "tool"
    reading.feed(answered())
    assert not reading.asking and reading.last_kind == "prompt"


def test_a_question_asked_beside_another_tool_waits_for_its_own_answer():
    reading = Reading()
    reading.feed(assistant("m1", [{**tool("Bash", command="ls"), "id": "toolu_1"}, {**tool("AskUserQuestion"), "id": "toolu_2"}], stop="tool_use"))
    reading.feed(answered("toolu_1"))                       # the other tool's result comes back first
    assert reading.asking
    reading.feed(answered("toolu_2"))
    assert not reading.asking


def test_a_question_set_aside_is_not_waiting():
    reading = Reading()
    reading.feed(asked("m1"))
    reading.feed(user([text("[Request interrupted by user for tool use]")]))
    assert not reading.asking and reading.last_kind == "ended"


def test_a_reading_knows_where_the_latest_message_was_written():
    """A turn taken in the Claude desktop app is marked as such, and the watcher of sessions counts it as seen."""
    reading = Reading()
    reading.feed(user([text("Look at this.")], entrypoint="cli"))
    assert reading.last_from == "cli"
    reading.feed(user([text("And this.")], entrypoint=DESKTOP_APP))
    reading.feed(assistant("m1", [text("Done.")], stop="end_turn", entrypoint=DESKTOP_APP))
    assert reading.last_from == DESKTOP_APP
    reading.feed(assistant("h1", [text("A helper.")], stop="end_turn", entrypoint="cli", isSidechain=True))
    assert reading.last_from == DESKTOP_APP          # a helper's word is not where you are
    reading.feed(assistant("m2", [text("No mark.")], stop="end_turn"))
    assert reading.last_from == DESKTOP_APP          # a message with no mark leaves it as it was


def test_a_helper_asking_something_is_not_claude_asking_you():
    reading = Reading()
    reading.feed(assistant("h1", [{**tool("AskUserQuestion"), "id": "toolu_1"}], stop="tool_use", isSidechain=True))
    assert not reading.asking


def test_a_turn_the_desktop_app_ends_waiting_on_you_is_asking_until_you_reply():
    reading = Reading()
    reading.feed(assistant("m1", [{**tool(claude.WRAP_UP_TOOL, ask="Which fix first?", blocked=True), "id": "toolu_1"}], stop="tool_use"))
    assert not reading.asking                               # not until its turn is over
    reading.feed(answered())
    reading.feed(assistant("m2", [text("There are two ways to fix it.")], stop="end_turn"))
    assert reading.asking
    reading.feed(user([text("The first.")]))
    assert not reading.asking and reading.last_kind == "prompt"
    reading.feed(assistant("m3", [text("Done.")], stop="end_turn"))
    assert not reading.asking                               # the next turn asked nothing


def test_an_offer_or_a_question_at_the_end_of_a_turn_is_not_asking():
    reading = Reading()
    reading.feed(assistant("m1", [{**tool(claude.WRAP_UP_TOOL, ask="Commit this?"), "id": "toolu_1"}], stop="tool_use"))
    reading.feed(answered())
    reading.feed(assistant("m2", [text("It is fixed.")], stop="end_turn"))
    assert not reading.asking
    reading.feed(user([text("Thanks.")]))
    reading.feed(assistant("m3", [text("Shall I write the tests too?")], stop="end_turn"))
    assert not reading.asking and reading.last_kind == "ended"


def test_helpers_add_to_the_cost_but_not_to_the_state():
    reading = Reading()
    reading.feed(assistant("m1", [text("Done.")], stop="end_turn", usage={"output_tokens": 10}))
    reading.feed(assistant("h1", [tool("Grep", pattern="TODO")], stop="tool_use", usage={"output_tokens": 99},
                           model="claude-haiku-5-5", isSidechain=True))
    reading.finish()
    assert reading.last_kind == "ended"
    assert [item.text for item in reading.activity] == ["Done."]
    assert reading.usage["claude-haiku-5-5"].output == 99


def test_skips_lines_it_cannot_use():
    reading = Reading()
    for line in ["not json", '{"type": "api-request-blob", "message": "assistant"}', '["assistant"]', user([text("hi")], isMeta=True)]:
        reading.feed(line)
    assert reading.last_kind is None and reading.usage == {} and not reading.activity


def test_follower_reads_only_what_is_new_and_waits_for_whole_lines(tmp_path):
    path = tmp_path / "log.jsonl"
    reading = Reading()
    follower = Follower(reading)
    assert follower.read(path) is False                      # not there yet

    first = assistant("m1", [text("One.")], stop="end_turn")
    second = assistant("m2", [text("Two.")], stop="end_turn")
    path.write_text(first + "\n" + second[:25])
    assert follower.read(path) is True
    assert [item.text for item in reading.activity] == ["One."]
    assert follower.read(path) is False                      # nothing new

    with path.open("a") as handle:
        handle.write(second[25:] + "\n")
    assert follower.read(path) is True
    assert [item.text for item in reading.activity] == ["One.", "Two."]


# ------------------------------------------------ showing a first pass


def result(tool_id, output, *, error=False, **extra):
    return user([{"type": "tool_result", "tool_use_id": tool_id, "content": output, "is_error": error}], **extra)


def test_a_first_pass_is_shown_as_claude_code_shows_it():
    checkout = "/data/checkouts/acme/widgets/pr-7"
    lines = [
        '{"type": "system", "subtype": "init", "model": "claude-opus-5-5"}',
        assistant("m1", [{"type": "thinking", "thinking": "Hmm."}, text("I'll look at the diff.")]),
        assistant("m2", [{**tool("Bash", command="git diff\n  --stat"), "id": "t1"},
                         {**tool("Read", file_path=f"{checkout}/src/cache.py"), "id": "t2"}]),
        result("t1", "a.py | 2 +-\nb.py | 4 ++--\nc.py | 1 +\nd.py | 9 +++++++++\n\n"),
        user([{"type": "tool_result", "tool_use_id": "t2", "content": "1\timport os\n2\t"}],
             tool_use_result={"type": "text", "file": {"numLines": 120}}),
        result("t3", "", error=True),
        result("t4", [{"type": "text", "text": "fetched"}, {"type": "image"}]),
        assistant("m3", [text("Helper's own step.")], parent_tool_use_id="t9"),
        user([text("The skill's own words.")], isSynthetic=True),
        '{"type": "result", "subtype": "success", "result": "Done."}',
        "not json",
    ]
    told = [entry for line in lines for entry in claude.shown(line, checkout)]
    assert told == [
        {"kind": "said", "text": "I'll look at the diff."},
        {"kind": "tool", "id": "t1", "name": "Bash", "detail": "git diff --stat"},
        {"kind": "tool", "id": "t2", "name": "Read", "detail": "src/cache.py"},
        {"kind": "result", "id": "t1", "error": False, "lines": ["a.py | 2 +-", "b.py | 4 ++--", "c.py | 1 +"], "more": 1},
        {"kind": "result", "id": "t2", "error": False, "lines": ["Read 120 lines"], "more": 0},
        {"kind": "result", "id": "t3", "error": True, "lines": ["(No output)"], "more": 0},
        {"kind": "result", "id": "t4", "error": False, "lines": ["fetched", "[image]"], "more": 0},
    ]


def test_what_is_shown_of_a_first_pass_is_kept_to_a_readable_size():
    long_line = "x" * 1000
    (said,) = claude.shown(assistant("m", [text("y" * 100_000)]))
    assert len(said["text"]) == claude.SAID_LENGTH and said["text"].endswith("…")
    (used,) = claude.shown(assistant("m", [tool("Bash", command=long_line)]))
    assert len(used["detail"]) == claude.DETAIL_WIDTH
    (output,) = claude.shown(result("t", long_line))
    assert len(output["lines"][0]) == claude.OUTPUT_WIDTH
    # A tool with no way of its own to be shown says what it was given.
    (other,) = claude.shown(assistant("m", [tool("TodoWrite", todos=[])]))
    assert other["detail"] == '{"todos": []}'


def test_a_first_pass_is_read_a_whole_line_at_a_time_from_where_the_last_look_ended(tmp_path):
    path = tmp_path / "run.jsonl"
    assert claude.read_lines(path, 0) == ([], 0, False)                  # not there yet
    path.write_bytes(b"one\ntwo\nthr")
    lines, at, more = claude.read_lines(path, 0)
    assert (lines, at, more) == ([b"one", b"two"], 8, False)            # the line still being written waits
    assert claude.read_lines(path, at) == ([], 8, False)
    with path.open("ab") as handle:
        handle.write(b"ee\nfour\n")
    assert claude.read_lines(path, at) == ([b"three", b"four"], 19, False)
    # A little at a time, saying each time whether more is waiting. A line longer than that is still read whole.
    assert claude.read_lines(path, 0, most=5) == ([b"one"], 4, True)
    assert claude.read_lines(path, 8, most=3) == ([b"three"], 14, True)
    assert claude.read_lines(path, 14, most=5) == ([b"four"], 19, False)


# ---------------------------------------------------------------- cost


def test_estimate_matches_what_claude_code_charged_for_a_real_run():
    """Token counts and cost from a real Haiku 5.5 run on 2026-12-11."""
    usage = Usage()
    usage.add("claude-haiku-5-5", {
        "input_tokens": 2, "output_tokens": 6, "cache_read_input_tokens": 12328, "cache_creation_input_tokens": 23457,
        "cache_creation": {"ephemeral_1h_input_tokens": 23457, "ephemeral_5m_input_tokens": 0},
    })
    estimate = estimate_cost({"claude-haiku-5-5": usage})
    assert estimate.usd == pytest.approx(0.00481788)
    assert estimate.tokens == 2 + 6 + 12328 + 23457
    assert estimate.unpriced == ()


def test_estimate_names_models_it_has_no_price_for():
    known, unknown = Usage(), Usage()
    known.add("claude-opus-5-5", {"input_tokens": 1_000_000})
    unknown.add("claude-next-9", {"output_tokens": 500})
    estimate = estimate_cost({"claude-opus-5-5": known, "claude-next-9": unknown})
    assert estimate.usd == pytest.approx(4.0)
    assert estimate.unpriced == ("claude-next-9",)
    assert estimate.tokens == 1_000_500


def test_configured_prices_override_and_extend_the_built_in_ones():
    usage = Usage()
    usage.add("claude-next-9", {"input_tokens": 1_000_000, "output_tokens": 1_000_000})
    prices = (("claude-next-9", Price(input=3, output=15, cache_read=0.3, cache_write_5m=3.75, cache_write_1h=6)),)
    assert estimate_cost({"claude-next-9": usage}, prices).usd == pytest.approx(18.0)


def test_model_names_with_a_suffix_still_find_their_price():
    usage = Usage()
    usage.add("claude-opus-5-5[1m]", {"output_tokens": 1_000_000})
    assert estimate_cost({"claude-opus-5-5[1m]": usage}).usd == pytest.approx(20.0)


def test_long_prompts_cost_more_on_models_that_step_up():
    short, long = Usage(), Usage()
    short.add("claude-haiku-5-5", {"input_tokens": 100_000, "output_tokens": 1000})
    long.add("claude-haiku-5-5", {"input_tokens": 100_001, "output_tokens": 1000})
    assert estimate_cost({"claude-haiku-5-5": short}).usd == pytest.approx(0.0105)
    assert estimate_cost({"claude-haiku-5-5": long}).usd == pytest.approx(0.0525005)


def test_cache_writes_without_a_breakdown_are_priced_as_the_cheaper_kind():
    usage = Usage()
    usage.add("claude-opus-5-5", {"cache_creation_input_tokens": 1_000_000})
    assert estimate_cost({"claude-opus-5-5": usage}).usd == pytest.approx(5.0)


# ------------------------------------------------------- command line


FILES_OF = '{"permissions": {"additionalDirectories": ["%s"]}}'


def test_a_checkout_is_given_as_files_and_never_as_a_folder_to_trust():
    """`--add-dir` also loads the skills, commands and agents a folder holds, and a pull request's author fills this one.

    In a terminal Claude Code asks before it does, every time. Unattended, it loads them unasked.
    Named in the settings, the folder is files and nothing else, and there is nothing to ask.
    """
    assert claude.working_in(()) == []
    given = claude.working_in((Path("/work/pr-7"), Path("/work/with space")))
    assert given[0] == "--settings" and len(given) == 2            # one value, so anything may follow it
    assert json.loads(given[1]) == {"permissions": {"additionalDirectories": ["/work/pr-7", "/work/with space"]}}
    for command in (
        claude.start_command("claude", session_id="1", name="n", model="opus", effort="high", permission_mode="auto", work_dirs=(Path("/work/pr-7"),)),
        claude.resume_command("claude", session_id="1", model="opus", effort="high", permission_mode="auto", work_dirs=(Path("/work/pr-7"),)),
    ):
        assert "--add-dir" not in command
        assert command[command.index("--settings") + 1] == FILES_OF % "/work/pr-7"


def test_start_command_keeps_the_prompt_off_the_command_line():
    command = claude.start_command(
        "claude", session_id="1111", name="Review x#1", model="opus", effort="high", permission_mode="auto",
        work_dirs=("/code/pr-1",), allowed_tools=("Bash(git *)", "Edit"), max_budget_usd=7.5,
    )
    assert command[:2] == ["claude", "-p"]
    assert command[command.index("--session-id") + 1] == "1111"
    assert command[command.index("--max-budget-usd") + 1] == "7.5"
    assert command[command.index("--settings") + 1] == FILES_OF % "/code/pr-1"
    # --allowedTools takes any number of values, so nothing may follow it.
    assert command[-3:] == ["--allowedTools", "Bash(git *)", "Edit"]
    assert "--dangerously-skip-permissions" not in command


def test_resume_command_carries_the_first_pass_settings_into_a_terminal():
    command = claude.resume_command(
        "claude", session_id="abc", model="opus", effort="high", permission_mode="auto",
        work_dirs=(Path("/work/pr-7"),), allowed_tools=("Bash(git *)", "Read"),
    )
    assert command[:3] == ["claude", "--resume", "abc"]
    assert command[command.index("--model") + 1] == "opus" and command[command.index("--effort") + 1] == "high"
    assert command[command.index("--permission-mode") + 1] == "auto"
    assert "-p" not in command and "--session-id" not in command and "--desktop" not in command
    # The checkout's files, and then the tools, which take any number of values and so go last.
    assert command[-5:] == ["--settings", FILES_OF % "/work/pr-7", "--allowedTools", "Bash(git *)", "Read"]
    assert claude.resume_command("claude", session_id="abc", model="opus", effort="high", permission_mode="auto")[-2:] == [
        "--permission-mode", "auto",
    ]


def test_session_names_leave_out_the_title_of_a_sensitive_pull_request():
    assert claude.session_name("openedx/core", 12, "Fix\tthe\nparser ", sensitive=False) == "Review core#12: Fix the parser"
    assert claude.session_name("openedx/core-ghsa-1", 3, "SQL injection in search", sensitive=True) == "Review core-ghsa-1#3"
    assert len(claude.session_name("o/r", 1, "x" * 500, sensitive=False)) == 110


def test_child_environment_drops_a_parent_claude_session():
    inside = {"PATH": "/bin", "HOME": "/h", "CLAUDECODE": "1", "CLAUDE_CODE_SIMPLE": "1", "ANTHROPIC_BASE_URL": "x",
              "MCP_TIMEOUT": "1", "AI_AGENT": "claude"}
    assert claude.child_env(inside) == {"PATH": "/bin", "HOME": "/h"}
    # Started from a plain terminal, the user's own settings are passed through untouched.
    plain = {"PATH": "/bin", "ANTHROPIC_API_KEY": "k", "CLAUDE_CONFIG_DIR": "/elsewhere"}
    assert claude.child_env(plain) == plain


def test_finds_transcripts_and_desktop_records_by_session_id(tmp_path):
    session = "0a0a0a0a-1111-2222-3333-444444444444"
    transcript = tmp_path / "claude" / "projects" / "-home-me-reviews" / f"{session}.jsonl"
    helper = transcript.parent / session / "subagents" / "agent-1.jsonl"
    helper.parent.mkdir(parents=True)
    transcript.write_text("")
    helper.write_text("")
    assert claude.find_transcript(session, tmp_path / "claude") == transcript
    assert claude.find_transcript("ffffffff-1111-2222-3333-444444444444", tmp_path / "claude") is None
    assert claude.helper_transcripts(transcript) == [helper]

    record = tmp_path / "desktop" / "claude-code-sessions" / "acct" / "org" / f"local_{session}.json"
    record.parent.mkdir(parents=True)
    record.write_text("{}")
    assert claude.desktop_knows(session, tmp_path / "desktop") is True
    assert claude.desktop_knows("ffffffff-1111-2222-3333-444444444444", tmp_path / "desktop") is False
    assert claude.desktop_link(session) == f"claude://claude.ai/epitaxy/local_{session}"


def test_handing_over_falls_back_to_a_newer_claude(tmp_path):
    """The command on the PATH may be too old to hand a session over; the desktop app ships a newer one."""
    old = tmp_path / "old-claude"
    old.write_text("#!/bin/sh\necho \"--desktop isn't available on this platform\"\nexit 1\n")
    new = tmp_path / "new-claude"
    new.write_text(f"#!/bin/sh\necho \"$@\" > {tmp_path}/args\necho Opening session\nexit 0\n")
    old.chmod(0o755)
    new.chmod(0o755)

    opened = claude.hand_to_desktop(str(old), "abc", tmp_path, fallbacks=[str(new)])
    assert opened.ok
    assert (tmp_path / "args").read_text().strip() == "--desktop --resume abc"

    refused = claude.hand_to_desktop(str(old), "abc", tmp_path, fallbacks=[])
    assert not refused.ok
    assert "isn't available on this platform" in refused.message

    missing = claude.hand_to_desktop(str(tmp_path / "nope"), "abc", tmp_path, fallbacks=[])
    assert not missing.ok and "not installed" in missing.message


def test_bundled_copies_are_listed_newest_first(tmp_path):
    for version in ("2.1.99", "2.1.335", "2.1.400"):
        binary = tmp_path / "claude-code" / version / "abc123" / "claude"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
    found = claude.bundled_claudes(tmp_path)
    assert [path.split("/")[-3] for path in found] == ["2.1.400", "2.1.335", "2.1.99"]


# ------------------------------------------------------------ sessions named on GitHub

ONE = "6db8e408-6e67-4b78-b1f3-04d3adb48dc6"
TWO = "11111111-2222-4333-8444-555555555555"


def test_a_session_is_named_on_a_line_of_its_own_in_a_usage_block():
    body = "\r\n".join([
        "Fixes the parser.", "", "---", "", "<details>", "<summary>Claude usage details</summary>", "",
        "Claude wrote the code and ran these on abc1234:", "", "- pytest: 12 passed.", "",
        "Model: Claude Opus 5.5 (`claude-opus-5-5`)", "", f"Session: `{ONE}`", "", "</details>",
    ])
    assert claude.sessions_named_in(body) == [ONE]


@pytest.mark.parametrize(
    "line",
    [f"Session: {ONE}", f"session: `{ONE.upper()}`", f"Claude session: `{ONE}`", f"Session ID: `{ONE}`  ", f"> Session: `{ONE}`"],
)
def test_the_session_line_is_read_however_it_is_dressed(line):
    assert claude.sessions_named_in(f"Before.\n{line}\nAfter.") == [ONE]


def test_only_a_session_line_names_a_session():
    text = (
        f"This follows on from `{TWO}`, and the session {TWO} is mentioned in passing.\n"
        f"Session: `{ONE}` and something else on the same line\n"
        f"Session: `{ONE}`\nSession: `{TWO}`\nSession: `{ONE}`\n"
    )
    # Each once, in the order they come, and nothing from a sentence that only mentions one.
    assert claude.sessions_named_in(text) == [ONE, TWO]
    assert claude.sessions_named_in(None) == [] and claude.sessions_named_in("Session: `not-an-id`") == []


def test_a_transcript_says_where_and_when_its_session_began_and_what_it_used(tmp_path):
    path = tmp_path / f"{ONE}.jsonl"
    lines = [
        {"type": "summary", "summary": "Parser fix"},
        {"type": "user", "cwd": "/work/widgets", "timestamp": "2030-01-01T09:00:00.250Z", "message": {"content": "Fix it."}},
        {"type": "assistant", "cwd": "/work/widgets", "timestamp": "2030-01-01T09:05:00.000Z",
         "message": {"id": "m1", "model": "claude-opus-5-5", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "Done."}], "usage": {"output_tokens": 50_000}}},
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    helper = tmp_path / ONE / "subagents" / "agent-1.jsonl"
    helper.parent.mkdir(parents=True)
    helper.write_text(json.dumps({"type": "assistant", "isSidechain": True, "timestamp": "2030-01-01T09:02:00.000Z",
                                  "message": {"id": "h1", "model": "claude-haiku-5-5", "content": [], "usage": {"output_tokens": 1000}}}) + "\n")

    transcript = claude.read_transcript(path)
    assert (transcript.cwd, transcript.began_at) == ("/work/widgets", "2030-01-01T09:00:00.250Z")
    reading = transcript.reading
    assert (reading.model, reading.last_at, reading.last_kind) == ("claude-opus-5-5", "2030-01-01T09:05:00.000Z", "ended")
    # Its helpers' tokens count toward what it cost.
    assert set(reading.usage) == {"claude-opus-5-5", "claude-haiku-5-5"}
    assert claude.read_transcript(tmp_path / "gone.jsonl").cwd is None


# ------------------------------------------------- your sessions on this machine

FIRST = "aaaaaaaa-1111-4111-8111-111111111111"
SECOND = "bbbbbbbb-2222-4222-8222-222222222222"
THIRD = "cccccccc-3333-4333-8333-333333333333"


def a_session_file(home: Path, folder: str, name: str, entries: list, *, written: int) -> Path:
    path = home / "projects" / folder / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    os.utime(path, (written, written))
    return path


def test_your_sessions_on_this_machine_are_listed_newest_first_with_what_each_is(tmp_path):
    a_session_file(tmp_path, "-work", FIRST, [
        {"type": "user", "isMeta": True, "cwd": "/work", "gitBranch": "main", "message": {"content": "Caveat: the messages below..."}},
        {"type": "user", "cwd": "/work", "gitBranch": "main", "message": {"content": "<command-name>/model</command-name>"}},
        {"type": "user", "cwd": "/work", "gitBranch": "main", "message": {"content": [{"type": "text", "text": "Fix   the\nparser, please"}]}},
        {"type": "assistant", "cwd": "/work/parser", "gitBranch": "fix-parser", "message": {"content": []}},
        "not an entry", {"type": "user", "cwd": 7},
    ], written=1_000)
    a_session_file(tmp_path, "-other", SECOND, [
        {"type": "summary", "summary": "Rewriting the parser"},
        {"type": "user", "cwd": "/other", "message": {"content": "hello"}},
    ], written=3_000)
    a_session_file(tmp_path, "-other", THIRD, [
        {"type": "user", "cwd": "/other", "message": {"content": "x" * 400}},
        {"type": "custom-title", "customTitle": "My name for it"},
    ], written=2_000)
    # Not sessions: a helper's transcript, a folder deeper, and a file named for nothing of Claude's.
    a_session_file(tmp_path, f"-other/{SECOND}/subagents", "agent-1", [{"type": "user", "message": {"content": "help"}}], written=9_000)
    a_session_file(tmp_path, "-other", "notes", [{"type": "user", "message": {"content": "mine"}}], written=9_000)
    (tmp_path / "projects" / "-empty").mkdir()

    found = claude.recent_sessions(tmp_path)
    assert [session.id for session in found] == [SECOND, THIRD, FIRST]
    second, third, first = found
    assert (second.title, second.cwd, second.branch, second.last_at) == ("Rewriting the parser", "/other", None, "1970-01-01T00:50:00Z")
    assert third.title == "My name for it"                      # the name you gave it, over what you first asked
    # What you first asked, not a command's echo or a note about one; and where it works now, not where it began.
    assert (first.title, first.cwd, first.branch) == ("Fix the parser, please", "/work/parser", "fix-parser")
    assert claude.recent_sessions(tmp_path, most=1) == [second]
    assert claude.recent_sessions(tmp_path / "nowhere") == []


def test_a_long_title_is_cut_short_and_a_changed_transcript_is_read_again(tmp_path):
    path = a_session_file(tmp_path, "-w", FIRST, [{"type": "user", "cwd": "/w", "message": {"content": "word " * 100}}], written=1_000)
    (first,) = claude.recent_sessions(tmp_path)
    assert len(first.title) == claude.TITLE_WIDTH and first.title.endswith("…")
    a_session_file(tmp_path, "-w", FIRST, [{"type": "user", "cwd": "/w", "message": {"content": "Something else"}},
                                           {"type": "user", "cwd": "/w2", "gitBranch": "b"}], written=2_000)
    assert claude.recent_sessions(tmp_path)[0].title == "Something else" and claude.recent_sessions(tmp_path)[0].cwd == "/w2"
    assert path.exists()


def test_a_long_transcript_is_read_at_its_start_and_its_end(tmp_path):
    middle = [{"type": "assistant", "cwd": "/start", "message": {"content": [{"type": "text", "text": "y" * 2_000}]}}] * 400
    a_session_file(tmp_path, "-w", FIRST, [
        {"type": "user", "cwd": "/start", "gitBranch": "one", "message": {"content": "Begin here"}},
        *middle,
        {"type": "user", "cwd": "/end", "gitBranch": "two", "message": {"content": "Later"}},
    ], written=1_000)
    (session,) = claude.recent_sessions(tmp_path)
    assert (session.title, session.cwd, session.branch) == ("Begin here", "/end", "two")


def test_what_began_a_session_is_looked_for_further_in_when_it_is_not_at_the_very_start(tmp_path):
    """Most transcripts say what began them in their first few lines. One that opens with a lot else is read further."""
    filler = [{"type": "system", "cwd": "/w", "content": "z" * 1_000}] * 60
    a_session_file(tmp_path, "-w", FIRST, [*filler, {"type": "user", "cwd": "/w", "message": {"content": "At last"}},
                                           *filler], written=1_000)
    assert claude.recent_sessions(tmp_path)[0].title == "At last"


def test_a_reading_keeps_the_latest_usage_figures_a_stream_carries():
    reading = Reading()
    first = {"unifiedWindows": {"five_hour": {"utilization": 0.1}}}
    last = {"unifiedWindows": {"five_hour": {"utilization": 0.2}}}
    reading.feed(json.dumps({"type": "rate_limit_event", "rate_limit_info": first}), "2026-12-17T10:00:00Z")
    reading.feed(json.dumps({"type": "rate_limit_event", "rate_limit_info": last, "written_at": "2026-12-17T10:05:00.000Z"}))
    assert (reading.rate_limit, reading.rate_limit_at) == (last, "2026-12-17T10:05:00.000Z")
