import pytest

from review_docket.state import PrState, StateStore

CORE = "openedx/openedx-core"
ADVISORY = "openedx/openedx-core-ghsa-1234-abcd"


@pytest.fixture
def store(tmp_path):
    return StateStore(tmp_path / "shared", tmp_path / "local")


def files(directory):
    return sorted(str(path.relative_to(directory)) for path in directory.rglob("*") if path.is_file())


def test_pin_and_lane_round_trip(store):
    store.set_pinned(CORE, 7, sensitive=False, pinned=True)
    store.set_lane(CORE, 7, sensitive=False, lane="blocked", at="2026-12-10T00:00:00Z")

    assert store.get(CORE, 7, sensitive=False) == PrState(True, "blocked", "2026-12-10T00:00:00Z")
    assert store.all() == {"openedx/openedx-core#7": PrState(True, "blocked", "2026-12-10T00:00:00Z")}


def test_stepping_back_tracks_it_by_hand_and_taking_that_back_leaves_no_trace(store):
    store.set_pinned(CORE, 8, sensitive=False, pinned=True)
    # A file says when you stepped back only of a pull request you did.
    assert "stepped_back_at" not in (store.shared_dir / "prs/openedx/openedx-core/8.json").read_text()

    store.set_stepped_back(CORE, 7, sensitive=False, at="2026-12-10T00:00:00Z", followed=True)
    assert store.get(CORE, 7, sensitive=False) == PrState(followed=True, stepped_back_at="2026-12-10T00:00:00Z")
    assert store.followed() == [(CORE, 7)]

    store.set_stepped_back(CORE, 7, sensitive=False, at=None, followed=False)
    assert store.get(CORE, 7, sensitive=False) == PrState() and store.followed() == []
    assert files(store.shared_dir) == ["prs/openedx/openedx-core/8.json"]


def test_choices_about_sensitive_pull_requests_never_reach_the_shared_store(store):
    store.set_pinned(ADVISORY, 1, sensitive=True, pinned=True)
    store.set_lane(ADVISORY, 1, sensitive=True, lane="your_turn", at="2026-12-10T00:00:00Z")

    assert files(store.shared_dir) == []
    assert files(store.local_dir) == ["prs/openedx/openedx-core-ghsa-1234-abcd/1.json"]
    assert store.all()[f"{ADVISORY}#1"].pinned is True


def test_a_pull_request_that_becomes_sensitive_is_removed_from_the_shared_store(store):
    store.set_pinned(CORE, 7, sensitive=False, pinned=True)
    assert files(store.shared_dir) == ["prs/openedx/openedx-core/7.json"]

    store.set_pinned(CORE, 7, sensitive=True, pinned=True)

    assert files(store.shared_dir) == []
    assert files(store.local_dir) == ["prs/openedx/openedx-core/7.json"]


def test_clearing_everything_removes_the_file(store):
    store.set_pinned(CORE, 7, sensitive=False, pinned=True)
    store.set_pinned(CORE, 7, sensitive=False, pinned=False)

    assert files(store.shared_dir) == []
    assert store.get(CORE, 7, sensitive=False) == PrState()


def test_clearing_the_lane_keeps_the_pin(store):
    store.set_pinned(CORE, 7, sensitive=False, pinned=True)
    store.set_lane(CORE, 7, sensitive=False, lane="blocked", at="2026-12-10T00:00:00Z")
    store.set_lane(CORE, 7, sensitive=False, lane=None, at="2026-12-11T00:00:00Z")

    assert store.get(CORE, 7, sensitive=False) == PrState(pinned=True)


@pytest.mark.parametrize("repo", ["../etc/passwd", "openedx/..", "openedx", "openedx/a/b", "/abs/path", ".hidden/x"])
def test_names_that_could_escape_the_store_are_rejected(store, repo):
    with pytest.raises(ValueError):
        store.set_pinned(repo, 1, sensitive=False, pinned=True)
    assert files(store.shared_dir.parent) == []


def test_a_damaged_file_reads_as_no_choices(store):
    path = store.shared_dir / "prs" / "openedx" / "openedx-core" / "7.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert store.get(CORE, 7, sensitive=False) == PrState()
    assert store.all() == {}
