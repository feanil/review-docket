"""The `list` command: the board's lanes in a terminal."""

import argparse
import json

from review_docket import cli, db
from review_docket.config import parse_config
from review_docket.sessions import SessionStore
from review_docket.state import StateStore

from .test_web_board import CORE, NOW, a_board


def listed(config, conn, capsys, *, as_json=False, **options) -> str:
    """What `review-docket list` prints, with the options given."""
    args = argparse.Namespace(
        **{"group_by": "none", "lane": None, "role": None, "repo": None, "label": None, "author": None,
           "show_sensitive": False, **options}
    )
    store = StateStore(config.state_dir, config.local_state_dir)
    assert cli.run_list(conn, config, store, args, as_json=as_json, now=NOW) == 0
    return capsys.readouterr().out


def a_review_of(config, pr_id: str, number: int) -> None:
    SessionStore(config.sessions_db_path).add(
        id="11111111-1111-1111-1111-111111111111", pr_id=pr_id, repo=CORE, number=number, is_sensitive=0, name="Review",
        profile="review", profile_label="Review", model="opus", effort="high", permission_mode="auto", state="finished",
        created_at="2026-12-10T00:00:00Z", started_at="2026-12-10T00:00:00Z", finished_at="2026-12-10T00:10:00Z", cwd="/notes",
    )


def test_a_review_in_hand_is_your_turn_in_the_list_as_in_the_app(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    assert "Old import rewrite" not in listed(config, conn, capsys, lane="your_turn")
    a_review_of(config, "PR3", 3)
    assert "Old import rewrite" in listed(config, conn, capsys, lane="your_turn")


def as_json(config, conn, capsys, **options) -> dict:
    return json.loads(listed(config, conn, capsys, as_json=True, **options))


def test_json_gives_each_pull_request_once_with_where_it_stands(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    said = as_json(config, conn, capsys)
    assert said["viewer"] == "me" and said["last_sync"] and said["total"] == 7 and said["masked"] == 1
    rows = {row["id"]: row for row in said["pull_requests"]}
    assert len(rows) == len(said["pull_requests"]) == 7

    fresh = rows["PR1"]
    assert (fresh["repo"], fresh["number"], fresh["title"]) == (CORE, 1, "Fresh parser fix")
    assert fresh["url"] == f"https://github.com/{CORE}/pull/1" and fresh["author"] == "alice" and not fresh["masked"]
    assert fresh["lane"] == "not_started" and fresh["role"] == "reviewer" and fresh["reason"]
    assert fresh["last_activity_at"].startswith("2026-12-") and fresh["sessions"] == 0 and fresh["session"] is None
    assert (fresh["moved_by_you"], fresh["reading"], fresh["was"]) == (False, None, None)

    blocked = rows["PR5"]
    assert blocked["lane"] == "blocked" and "openedx/core" in blocked["blockers"] and blocked["since"]


def test_json_gives_a_snoozed_pull_request_in_its_lane(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    StateStore(config.state_dir, config.local_state_dir).set_snoozed(CORE, 1, sensitive=False, at="2026-12-11T12:00:00Z")
    rows = {row["id"]: row for row in as_json(config, conn, capsys)["pull_requests"]}
    assert len(rows) == 7                                      # folded away on the page, here like any other
    assert (rows["PR1"]["lane"], rows["PR1"]["snoozed"]) == ("not_started", True)
    assert not rows["PR2"]["snoozed"]


def test_json_is_flat_however_the_board_is_grouped(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    plain = as_json(config, conn, capsys)
    grouped = as_json(config, conn, capsys, group_by="repo")
    assert [row["id"] for row in grouped["pull_requests"]] == [row["id"] for row in plain["pull_requests"]]


def test_json_takes_the_filters_the_lanes_take(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    assert [row["id"] for row in as_json(config, conn, capsys, lane="blocked")["pull_requests"]] == ["PR5"]
    assert as_json(config, conn, capsys, author="nobody")["pull_requests"] == []


def test_json_masks_a_sensitive_pull_request_until_asked(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    text = listed(config, conn, capsys, as_json=True)
    assert "ghsa" not in text and "Secret fix" not in text
    masked = next(row for row in json.loads(text)["pull_requests"] if row["id"] == "PR7")
    assert masked["masked"] and (masked["repo"], masked["number"], masked["url"], masked["title"]) == (None, None, None, None)
    assert masked["lane"] == "not_started"

    named = next(row for row in as_json(config, conn, capsys, show_sensitive=True)["pull_requests"] if row["id"] == "PR7")
    assert not named["masked"] and named["number"] == 1 and named["title"] == "Secret fix" and "ghsa" in named["repo"]


def test_json_says_what_moved_a_row_and_what_its_session_is_doing(tmp_path, capsys):
    _, config, conn = a_board(tmp_path)
    a_review_of(config, "PR3", 3)
    StateStore(config.state_dir, config.local_state_dir).set_lane(CORE, 2, sensitive=False, lane="their_turn", at="2026-12-11T00:00:00Z")
    rows = {row["id"]: row for row in as_json(config, conn, capsys)["pull_requests"]}

    reviewed = rows["PR3"]
    assert reviewed["lane"] == "your_turn" and reviewed["was"] == "not_started" and reviewed["sessions"] == 1
    session = reviewed["session"]
    assert session["id"].startswith("11111111") and session["state"] == "ready" and session["is_review"] and session["needs_you"]
    assert session["touched_at"].startswith("2026-12-10")

    moved = rows["PR2"]
    assert moved["moved_by_you"] and moved["lane"] == "their_turn" and moved["was"] == "not_started"


def test_json_says_nothing_on_standard_output_before_a_first_sync(tmp_path, capsys):
    config = parse_config({}, base_dir=tmp_path)
    conn = db.connect(config.cache_db_path)
    store = StateStore(config.state_dir, config.local_state_dir)
    args = argparse.Namespace(group_by="none", lane=None, role=None, repo=None, label=None, author=None,
                              show_sensitive=False)
    assert cli.run_list(conn, config, store, args, as_json=True) == 1
    said = capsys.readouterr()
    assert said.out == "" and "Nothing synced yet" in said.err


def test_json_is_on_the_command_line(tmp_path, monkeypatch, capsys):
    _, config, conn = a_board(tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda path: config)
    monkeypatch.setattr(cli.db, "connect", lambda path: conn)
    assert cli.main(["list", "--json", "--lane", "blocked"]) == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)["pull_requests"]] == ["PR5"]
