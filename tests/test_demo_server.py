"""The demo server that previews start: made-up pull requests, and nothing of yours touched."""

from datetime import datetime, timezone

from review_docket import db
from review_docket.config import parse_config
from review_docket.state import StateStore
from review_docket.views import Filters, build_board

from . import demo_server


def test_the_demo_puts_made_up_pull_requests_in_every_lane(tmp_path):
    config = parse_config({"paths": {"data_dir": "data", "state_dir": "state"}}, base_dir=tmp_path)
    demo_server.seed(config, now=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc))
    conn = db.connect(config.cache_db_path)
    board = build_board(conn, config, StateStore(config.state_dir, config.local_state_dir), Filters(), show_sensitive=False)
    rows = {lane.key: [row.ref for group in lane.groups for row in group.rows] for lane in board.lanes}
    assert all(rows.values()), rows
    assert sum(map(len, rows.values())) == 7


def test_the_demo_never_syncs_reads_or_runs_reviews(tmp_path, monkeypatch):
    served = []
    monkeypatch.setattr("review_docket.cli.run_serve", lambda config, **kwargs: served.append((config, kwargs)) or 0)
    assert demo_server.main(["--port", "8659", "--home", str(tmp_path / "demo")]) == 0
    config, kwargs = served[0]
    usage = kwargs.pop("usage")
    assert kwargs == {"port": 8659, "background_sync": False}
    # The Claude usage meter is on, with checks that make figures up rather than run Claude.
    assert usage.on and usage._run is demo_server.demo_check and usage.report is not None
    assert not config.ai.enabled and config.sessions.notes_dir is None and config.server.sync_minutes == 0
    assert config.data_dir.is_relative_to(tmp_path)
