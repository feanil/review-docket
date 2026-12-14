"""The `list` command: the board's lanes in a terminal."""

import argparse

from review_docket import cli
from review_docket.sessions import SessionStore
from review_docket.state import StateStore

from .test_web_board import CORE, NOW, a_board


def listed(config, conn, capsys, **options) -> str:
    """What `review-docket list` prints, with the options given."""
    args = argparse.Namespace(
        **{"group_by": "none", "lane": None, "role": None, "repo": None, "label": None, "author": None,
           "show_sensitive": False, **options}
    )
    store = StateStore(config.state_dir, config.local_state_dir)
    assert cli.run_list(conn, config, store, args, now=NOW) == 0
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
