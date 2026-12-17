"""The Claude usage meter: reading Claude Code's figures, checking for fresh ones, and saying them."""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from review_docket.config import parse_config
from review_docket.usage import (
    CHECK_ARGUMENTS,
    COOLDOWN,
    STALE,
    UsageError,
    UsageKeeper,
    build_view,
    model_family,
    parse_report,
    read_stream,
)

NOW = datetime(2026, 12, 17, 12, 58, tzinfo=timezone.utc)       # a Thursday
HOUR = 3600


def figures(five=0.38, week=0.48, fable=0.81, *, claimed=False, at=NOW, extra="allowed", using=False, rejected=False):
    """A rate_limit_info as Claude Code 2.1.351 gives it, with resets an hour and twelve minutes and four days on."""
    start = at.timestamp()
    scope = {"utilization": fable, "resets_at": start + 4 * 86400, "at_limit": fable >= 1}
    return {
        "status": "rejected" if rejected else "allowed",
        "unifiedWindows": {
            "five_hour": {"utilization": five, "resetsAt": start + 72 * 60, "status": "rejected" if rejected else "allowed"},
            "seven_day": {"utilization": week, "resetsAt": start + 4 * 86400, "status": "allowed"},
        },
        "usageScopes": {"claimed": {"usage_scope": "264d05e766ec", **scope}, "others": {}} if claimed
        else {"others": {"264d05e766ec": scope}},
        "overageStatus": extra,
        "isUsingOverage": using,
    }


def stream(info=None, *, model="claude-haiku-5-5", error=None):
    lines = [{"type": "system", "subtype": "init", "model": model}, {"type": "assistant", "message": {"content": []}}]
    if info is not None:
        lines.append({"type": "rate_limit_event", "rate_limit_info": info})
    lines.append({"type": "result", "subtype": "success", "is_error": bool(error), "result": error or "OK"})
    return "\n".join(json.dumps(line) for line in lines)


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now

    def later(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def config(tmp_path):
    return parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, "ai": {"enabled": True}}, base_dir=tmp_path)


def keeper_with(config, *answers, clock=None, on=True):
    """A keeper whose checks print each answer in turn, or raise it if it is an exception. It notes what it was asked."""
    asked = []

    def run(arguments, prompt):
        asked.append((arguments, prompt))
        answer = answers[len(asked) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    keeper = UsageKeeper(config, on=on, run=run, clock=clock or Clock())
    keeper.asked = asked
    return keeper


# ---------------------------------------------------------------- reading


def test_a_report_has_both_windows_and_each_models_own_limit_and_says_which_the_run_claimed():
    report, claimed = parse_report(figures(claimed=True), NOW.timestamp())
    assert claimed == "264d05e766ec"
    assert [(limit.key, limit.utilization) for limit in report.limits] == [
        ("five_hour", 0.38), ("seven_day", 0.48), ("scope:264d05e766ec", 0.81),
    ]
    assert report.extra == "allowed" and not report.using_extra
    assert parse_report(figures(), NOW.timestamp())[1] is None       # a run on a model with no limit of its own


def test_what_is_not_figures_is_passed_over():
    assert parse_report("nonsense", 0) is None
    assert parse_report({"unifiedWindows": {"five_hour": {"utilization": "most"}}}, 0) is None
    odd = {"unifiedWindows": {"five_hour": {"utilization": True}, "seven_day": {"utilization": 0.5, "resetsAt": "soon"}},
           "usageScopes": {"others": {"../evil": {"utilization": 0.9}}}}
    report, _ = parse_report(odd, 0)
    assert [(limit.key, limit.resets_at) for limit in report.limits] == [("seven_day", None)]


def test_an_older_event_that_names_one_window_still_counts():
    report, _ = parse_report({"status": "allowed_warning", "rateLimitType": "seven_day", "utilization": 0.8, "resetsAt": 5}, 0)
    assert [(limit.key, limit.utilization, limit.resets_at) for limit in report.limits] == [("seven_day", 0.8, 5.0)]


def test_a_rejected_window_is_at_its_limit_whatever_its_figure():
    report, _ = parse_report(figures(five=0.97, rejected=True), 0)
    assert report.limits[0].at_limit and not report.limits[1].at_limit


def test_the_stream_gives_its_last_figures_its_model_and_its_error():
    first, last = figures(five=0.1), figures(five=0.2)
    text = stream(first) + "\n" + json.dumps({"type": "rate_limit_event", "rate_limit_info": last}) + "\nnot json"
    assert read_stream(text) == (last, "claude-haiku-5-5", None)
    assert read_stream(stream(error="Not logged in. Please run /login")) == (None, "claude-haiku-5-5", "Not logged in. Please run /login")


@pytest.mark.parametrize("model, name", [
    ("claude-fable-5-2", "Fable"), ("fable", "Fable"), ("claude-opus-5-5", "Opus"), ("claude-3-5-sonnet", None), (None, None),
])
def test_a_models_limit_goes_by_its_familys_name(model, name):
    assert model_family(model) == name


# --------------------------------------------------------------- keeping


def test_a_run_that_claims_a_limit_names_it_for_the_runs_that_do_not(config):
    keeper = keeper_with(config)
    keeper.note(figures(), model="claude-haiku-5-5", at=NOW.timestamp())
    assert [limit.label for limit in build_view(keeper, zone=timezone.utc).limits][2] == "Week, one model"
    keeper.note(figures(claimed=True), model="claude-fable-5-2", at=NOW.timestamp() + 1)
    keeper.note(figures(), model="claude-haiku-5-5", at=NOW.timestamp() + 2)
    assert [limit.label for limit in build_view(keeper, zone=timezone.utc).limits] == ["5-hour", "Week, all models", "Week, Fable"]


def test_older_figures_never_replace_newer_ones(config):
    keeper = keeper_with(config)
    assert keeper.note(figures(five=0.5), at="2026-12-17T12:00:00.000Z")
    assert not keeper.note(figures(five=0.1), at="2026-12-17T11:00:00Z")
    assert keeper.report.limits[0].utilization == 0.5


def test_figures_and_names_are_kept_for_the_next_start(config):
    keeper = keeper_with(config)
    keeper.note(figures(claimed=True, using=True), model="claude-fable-5-2", at=NOW.timestamp())
    again = UsageKeeper(config, on=True, clock=Clock())
    assert again.report == keeper.report and again.names == {"264d05e766ec": "Fable"}
    (config.data_dir / "claude-usage.json").write_text("{not json")
    assert UsageKeeper(config, on=True).report is None          # a damaged file is a start with no figures


def test_the_meter_is_on_when_claude_is_for_readings_or_for_reviews(tmp_path):
    def keeper(**sections):
        return UsageKeeper(parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, **sections}, base_dir=tmp_path))

    assert not keeper().on
    assert keeper(ai={"enabled": True}).on
    assert keeper(sessions={"notes_dir": "notes"}).on


# ---------------------------------------------------------------- levels


@pytest.mark.parametrize("five, fable, level, label", [
    (0.38, 0.74, "ok", "Claude usage"),
    (0.38, 0.75, "near", "Claude usage, close to a limit"),
    (1.0, 0.81, "at", "Claude usage, at a limit"),
])
def test_the_closed_meter_says_how_close_and_never_how_much(config, five, fable, level, label):
    keeper = keeper_with(config)
    keeper.note(figures(five=five, fable=fable), at=NOW.timestamp())
    shown = build_view(keeper, zone=timezone.utc)
    assert (shown.level, shown.label) == (level, label)
    assert not any(character.isdigit() for character in shown.label)


def test_a_window_that_has_reset_since_counts_for_nothing(config):
    clock = Clock()
    keeper = keeper_with(config, clock=clock)
    keeper.note(figures(five=1.0, fable=0.2), at=NOW.timestamp())
    assert keeper.level() == "at"
    clock.later(73 * 60)                       # the 5-hour window reset a minute ago
    shown = build_view(keeper, zone=timezone.utc)
    assert shown.level == "ok"
    five = shown.limits[0]
    assert (five.level, five.percent, five.words) == ("reset", None, "Reset 2:10 pm, after these figures.")


def test_no_figures_yet_is_a_quiet_meter(config):
    shown = build_view(keeper_with(config), zone=timezone.utc)
    assert (shown.level, shown.label, shown.limits, shown.given) == (None, "Claude usage", (), None)


# ----------------------------------------------------------------- words


def test_each_limit_says_how_much_is_spent_and_when_it_resets(config):
    clock = Clock()
    keeper = keeper_with(config, clock=clock)
    given = NOW - timedelta(minutes=6)
    keeper.note(figures(claimed=True, at=given), model="claude-fable-5-2", at=given.timestamp())
    shown = build_view(keeper, zone=timezone.utc)
    assert [(limit.label, limit.percent, limit.level, limit.words) for limit in shown.limits] == [
        ("5-hour", 38, "ok", "Resets 2:04 pm, in 1 h 6 min."),
        ("Week, all models", 48, "ok", "Resets Mon 12:52 pm."),
        ("Week, Fable", 81, "near", "Resets Mon 12:52 pm."),
    ]
    assert shown.extra == "Extra usage is allowed, not in use."
    assert shown.given == "12:52 pm"            # said only if a check fails, for how old the figures may be


def test_a_limit_reached_says_so_and_extra_usage_in_use_says_so(config):
    keeper = keeper_with(config)
    keeper.note(figures(five=1.0, using=True, rejected=True), at=NOW.timestamp())
    shown = build_view(keeper, zone=timezone.utc)
    assert shown.limits[0].words == "Reached. Resets 2:10 pm, in 1 h 12 min."
    assert shown.limits[0].percent == 100
    assert (shown.extra, shown.given) == ("Using extra usage.", "12:58 pm")


def test_a_reset_far_off_gives_the_date(config):
    keeper = keeper_with(config)
    info = figures()
    info["unifiedWindows"]["seven_day"]["resetsAt"] = datetime(2026, 12, 31, 19, tzinfo=timezone.utc).timestamp()
    info["overageStatus"] = "rejected"
    keeper.note(info, at=NOW.timestamp())
    shown = build_view(keeper, zone=timezone.utc)
    assert shown.limits[1].words == "Resets Dec 31, 7:00 pm."
    assert shown.extra == "Extra usage is not available."


@pytest.mark.parametrize("given, said", [
    (datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc), "Tue 9:30 am"),
    (datetime(2026, 12, 1, 12, 58, tzinfo=timezone.utc), "Dec 1, 12:58 pm"),
])
def test_figures_from_another_day_say_which(config, given, said):
    keeper = keeper_with(config)
    keeper.note(figures(at=given), at=given.timestamp())
    assert build_view(keeper, zone=timezone.utc).given == said


# ---------------------------------------------------------------- checks


def test_a_check_runs_a_tiny_headless_haiku_call_and_takes_its_figures(config):
    keeper = keeper_with(config, stream(figures(five=0.42)))
    keeper.check()
    (arguments, prompt), = keeper.asked
    assert arguments == ["claude", *CHECK_ARGUMENTS] and arguments[arguments.index("--model") + 1] == "haiku"
    assert arguments[-2:] == ["--tools", ""] and "--safe-mode" in arguments and "stream-json" in arguments
    assert prompt
    assert keeper.report.limits[0].utilization == 0.42 and keeper.error is None


def test_opening_the_meter_again_within_a_minute_does_not_check_again(config):
    clock = Clock()
    keeper = keeper_with(config, stream(figures()), stream(figures(five=0.5)), clock=clock)
    keeper.check()
    clock.later(COOLDOWN - 1)
    keeper.check()
    assert len(keeper.asked) == 1
    clock.later(1)
    keeper.check()
    assert len(keeper.asked) == 2 and keeper.report.limits[0].utilization == 0.5


def test_a_check_that_fails_keeps_the_figures_and_says_why(config):
    keeper = keeper_with(config, stream(figures(five=0.3)), stream(error="Not logged in. Please run /login"),
                         UsageError("Claude Code did not answer within 60 seconds."))
    keeper.check()
    keeper.check(force=True)
    assert keeper.error == "Not logged in. Please run /login" and keeper.report.limits[0].utilization == 0.3
    assert build_view(keeper, zone=timezone.utc).error == "Not logged in. Please run /login."   # another sentence follows
    keeper.check(force=True)
    assert build_view(keeper, zone=timezone.utc).error == "Claude Code did not answer within 60 seconds."


def test_a_check_with_no_figures_means_no_limits_and_no_more_checks_after_syncs(config):
    clock = Clock()
    keeper = keeper_with(config, stream(None), clock=clock)
    keeper.check()
    assert keeper.unlimited and build_view(keeper).unlimited
    clock.later(STALE * 2)
    keeper.check_if_stale()
    assert len(keeper.asked) == 1


def test_a_check_is_made_only_while_the_meter_is_on(config):
    keeper = keeper_with(config, on=False)
    keeper.check()
    keeper.check_if_stale()
    assert keeper.asked == []


def test_after_a_sync_only_figures_older_than_a_few_minutes_are_checked(config):
    clock = Clock()
    keeper = keeper_with(config, stream(figures()), clock=clock)
    keeper.note(figures(), at=NOW.timestamp())
    clock.later(STALE - 1)
    keeper.check_if_stale()
    assert keeper.asked == []
    clock.later(2)
    keeper.check_if_stale()
    assert len(keeper.asked) == 1


def test_no_check_is_made_once_the_app_is_closing(config):
    keeper = keeper_with(config, stream(figures()))
    keeper.stop()
    keeper.check()
    assert keeper.asked == []


def test_a_missing_claude_command_is_explained(tmp_path):
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, "ai": {"enabled": True},
                           "sessions": {"claude": str(tmp_path / "no-such-claude")}}, base_dir=tmp_path)
    keeper = UsageKeeper(config, clock=Clock())
    keeper.check()
    assert "Is Claude Code installed?" in keeper.error


# ---------------------------------------------------------------- naming


def review_log(config, name, text, age):
    """A first pass's log in the app's session logs, last written `age` seconds before NOW."""
    logs = config.session_logs_dir
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / f"{name}.jsonl"
    path.write_text(text, encoding="utf-8")
    stamp = NOW.timestamp() - age
    os.utime(path, (stamp, stamp))
    return path


def test_a_limit_with_no_name_is_named_from_the_newest_review_that_claimed_it(config):
    keeper = keeper_with(config)
    keeper.note(figures(), model="claude-haiku-5-5", at=NOW.timestamp())        # a check: Haiku claims no limit
    review_log(config, "broken", "not json\n{", age=30)
    review_log(config, "opus", stream(figures(), model="claude-opus-5-5"), age=60)          # claimed none either
    review_log(config, "fable", stream(figures(claimed=True), model="claude-fable-5-2"), age=HOUR)
    review_log(config, "older", stream(figures(claimed=True), model="claude-sonnet-5-5"), age=2 * HOUR)
    assert build_view(keeper, zone=timezone.utc).limits[2].label == "Week, one model"
    keeper.learn_names()
    assert keeper.names == {"264d05e766ec": "Fable"}                            # the newest claim, and only it
    assert build_view(keeper, zone=timezone.utc).limits[2].label == "Week, Fable"
    assert UsageKeeper(config, on=True, clock=Clock()).names == {"264d05e766ec": "Fable"}   # kept for the next start


def test_once_every_limit_has_a_name_the_logs_are_left_alone(config, monkeypatch):
    keeper = keeper_with(config)
    keeper.note(figures(claimed=True), model="claude-fable-5-2", at=NOW.timestamp())
    review_log(config, "newer", stream(figures(claimed=True), model="claude-sonnet-5-5"), age=0)
    started = []
    monkeypatch.setattr(threading, "Thread", lambda **kwargs: started.append(kwargs))
    keeper.learn_names_soon()
    keeper.learn_names()
    assert started == [] and keeper.names == {"264d05e766ec": "Fable"}


def test_with_no_figures_yet_any_name_in_the_logs_is_kept_for_the_first_ones(config):
    keeper = keeper_with(config)
    review_log(config, "fable", stream(figures(claimed=True), model="claude-fable-5-2"), age=HOUR)
    keeper.learn_names()
    keeper.note(figures(), model="claude-haiku-5-5", at=NOW.timestamp())
    assert build_view(keeper, zone=timezone.utc).limits[2].label == "Week, Fable"


def test_the_app_starts_without_waiting_for_the_logs_to_be_looked_through(config):
    keeper = keeper_with(config)
    keeper.note(figures(), model="claude-haiku-5-5", at=NOW.timestamp())
    review_log(config, "fable", stream(figures(claimed=True), model="claude-fable-5-2"), age=HOUR)
    release = threading.Event()
    learn = keeper.learn_names

    def slow():
        release.wait(5)
        learn()

    keeper.learn_names = slow
    client, _ = site(config, keeper)
    with client:                                     # the app's start, which sets the search going
        assert "Week, one model" in client.get("/usage").text
        release.set()
        deadline = time.monotonic() + 5
        while not keeper.names and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "Week, Fable" in client.get("/usage").text


# ------------------------------------------------------------------- page


def site(config, keeper, *, background_sync=False):
    from fastapi.testclient import TestClient

    from review_docket.sync import SyncStats
    from review_docket.web import SyncManager, create_app

    manager = SyncManager(config, run=lambda full: SyncStats(), read=lambda only, force, progress: None)
    app = create_app(config, sync_manager=manager, background_sync=background_sync, watch_sessions=False,
                     allowed_hosts=("testserver",), usage=keeper)
    return TestClient(app), manager


def test_the_top_bar_has_the_meter_only_while_claude_is_on(config, tmp_path):
    keeper = keeper_with(config)
    keeper.note(figures(fable=0.9), model="claude-haiku-5-5", at=NOW.timestamp())
    client, _ = site(config, keeper)
    page = client.get("/").text
    meter = page.split('<details class="usage-menu" id="usage">')[1].split("</summary>")[0]
    assert 'data-level="near"' in meter and 'aria-label="Claude usage, close to a limit"' in meter
    assert "%" not in meter                    # the closed meter gives no figures
    assert "Week, one model" in page and "90%" in page

    off = parse_config({"paths": {"data_dir": "off", "state_dir": "state"}}, base_dir=tmp_path)
    client, _ = site(off, UsageKeeper(off, clock=Clock()))
    assert 'id="usage"' not in client.get("/").text
    assert client.get("/usage").status_code == 404 and client.post("/usage/check").status_code == 404
    assert "usage" not in client.get("/sync/status").json()


def test_opening_the_meter_shows_the_figures_there_are_then_checks(config):
    keeper = keeper_with(config, stream(figures(five=0.99, rejected=True)))
    keeper.note(figures(five=0.2), at=NOW.timestamp() - 600)
    client, _ = site(config, keeper)
    shown = client.get("/usage").text
    assert "20%" in shown and keeper.asked == []
    assert 'class="usage-checking" hidden' in shown       # the page's script shows it while the check is under way
    checked = client.post("/usage/check", headers={"X-Requested-With": "fetch"}).text
    assert 'data-level="at"' in checked and "Reached." in checked
    assert "These figures are from" not in shown + checked    # figures just checked need no age
    assert len(keeper.asked) == 1


def test_a_check_that_fails_says_when_the_figures_shown_are_from(config):
    keeper = keeper_with(config, UsageError("Claude Code did not answer within 60 seconds."))
    keeper.note(figures(five=0.2), at=NOW.timestamp() - 24 * 3600)
    client, _ = site(config, keeper)
    checked = client.post("/usage/check", headers={"X-Requested-With": "fetch"}).text
    said = checked.split('<p class="usage-error" role="alert">')[1].split("</p>")[0]
    # The page is drawn in this machine's time zone, so the day is checked by its form: a day ago is named.
    assert re.fullmatch(r"Could not check: Claude Code did not answer within 60 seconds\. "
                        r"These figures are from [A-Z][a-z]{2} \d{1,2}:\d{2} [ap]m\.", said), said


def test_the_status_the_page_asks_after_keeps_the_meters_color_current(config):
    keeper = keeper_with(config)
    client, _ = site(config, keeper)
    assert client.get("/sync/status").json()["usage"] == {"level": "ok", "label": "Claude usage"}
    keeper.note(figures(week=1.0), at=NOW.timestamp())
    assert client.get("/sync/status").json()["usage"] == {"level": "at", "label": "Claude usage, at a limit"}


def test_a_check_follows_a_job_only_while_the_app_syncs_in_the_background(config):
    asked = []

    class Counting(UsageKeeper):
        def check_soon(self):
            asked.append(1)

    _, manager = site(config, Counting(config, on=True, clock=Clock()), background_sync=True)
    manager.after_job()
    _, manager = site(config, Counting(config, on=True, clock=Clock()), background_sync=False)
    manager.after_job()
    assert asked == [1]
