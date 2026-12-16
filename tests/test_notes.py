"""Your own notes on a pull request, as its Notes tab keeps them."""

import pytest

from review_docket.config import parse_config
from review_docket.notes import NotesChanged, notes_file, notes_path, read_notes, write_notes

REPO = "acme/widgets"


@pytest.fixture
def config(tmp_path):
    return parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, "sessions": {"notes_dir": "reviews"}}, tmp_path)


def test_notes_are_a_markdown_file_beside_claudes_notes_and_empty_notes_are_none(config, tmp_path):
    assert read_notes(config, REPO, 7, sensitive=False).text == ""
    assert read_notes(config, REPO, 7, sensitive=False).version == ""

    saved = write_notes(config, REPO, 7, sensitive=False, text="# Look at\n\n- the parser\n", base="")
    path = tmp_path / "reviews" / "widgets" / "pr-7-my-notes.md"
    assert saved.path == path and path.read_text() == "# Look at\n\n- the parser\n" and saved.version
    again = read_notes(config, REPO, 7, sensitive=False)
    assert (again.text, again.version) == ("# Look at\n\n- the parser\n", saved.version)
    assert not list(path.parent.glob(".*"))               # written whole, with nothing left over from the writing

    emptied = write_notes(config, REPO, 7, sensitive=False, text="  \n", base=saved.version)
    assert not path.exists() and emptied.version == "" and emptied.text == ""


def test_a_sensitive_pull_requests_notes_never_go_to_the_shared_folder(config, tmp_path):
    write_notes(config, REPO, 7, sensitive=True, text="The flaw is in the parser", base="")
    assert (tmp_path / "var" / "notes" / "widgets" / "pr-7-my-notes.md").read_text() == "The flaw is in the parser"
    assert not (tmp_path / "reviews").exists()


def test_with_no_notes_folder_notes_stay_on_this_machine_and_are_found_once_there_is_one(tmp_path):
    bare = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}}, tmp_path)
    saved = write_notes(bare, REPO, 7, sensitive=False, text="Mine", base="")
    assert saved.path == tmp_path / "var" / "notes" / "widgets" / "pr-7-my-notes.md"

    later = parse_config({"paths": {"data_dir": "var", "state_dir": "state"}, "sessions": {"notes_dir": "reviews"}}, tmp_path)
    found = read_notes(later, REPO, 7, sensitive=False)
    assert (found.text, found.path) == ("Mine", saved.path)              # left where they were, and still used
    assert write_notes(later, REPO, 7, sensitive=False, text="Mine, more", base=found.version).path == saved.path
    assert notes_file(later, REPO, 8, sensitive=False) == tmp_path / "reviews" / "widgets" / "pr-8-my-notes.md"


def test_a_save_over_notes_that_changed_since_is_refused(config):
    first = write_notes(config, REPO, 7, sensitive=False, text="Mine", base="")
    first.path.write_text("Changed in my editor")
    with pytest.raises(NotesChanged) as refused:
        write_notes(config, REPO, 7, sensitive=False, text="Mine, more", base=first.version)
    assert refused.value.current.text == "Changed in my editor"
    assert first.path.read_text() == "Changed in my editor"
    with pytest.raises(NotesChanged):
        write_notes(config, REPO, 8, sensitive=False, text="New", base=first.version)    # none there to write over

    over = write_notes(config, REPO, 7, sensitive=False, text="Mine, more", base=refused.value.current.version)
    assert over.path.read_text() == "Mine, more"


def test_a_page_may_save_again_before_its_last_save_is_answered_but_not_after_anyone_else(config):
    first = write_notes(config, REPO, 7, sensitive=False, text="a", base="", writer="page", sequence=1)
    # The next save was sent before the first's answer came back, so it names the version before it.
    second = write_notes(config, REPO, 7, sensitive=False, text="ab", base="", writer="page", sequence=2)
    assert second.text == "ab"
    with pytest.raises(NotesChanged):
        write_notes(config, REPO, 7, sensitive=False, text="x", base=first.version, writer="another page", sequence=1)
    # One that arrives after a later save from the same page is too late, and writes nothing.
    late = write_notes(config, REPO, 7, sensitive=False, text="a", base="", writer="page", sequence=1)
    assert late.text == "ab" and second.path.read_text() == "ab"
    # Once someone else has changed the file, the page's stale saves are refused too.
    second.path.write_text("theirs")
    with pytest.raises(NotesChanged):
        write_notes(config, REPO, 7, sensitive=False, text="abc", base=first.version, writer="page", sequence=3)


def test_notes_follow_a_pull_request_that_becomes_sensitive_but_never_back_out(config, tmp_path):
    shared = write_notes(config, REPO, 7, sensitive=False, text="Before it went private", base="")
    moved = read_notes(config, REPO, 7, sensitive=True)
    assert moved.path == tmp_path / "var" / "notes" / "widgets" / "pr-7-my-notes.md" and moved.text == "Before it went private"
    assert not shared.path.exists()

    kept = read_notes(config, REPO, 7, sensitive=False)                   # public again: they stay on this machine
    assert kept.path == moved.path and kept.text == "Before it went private"


def test_only_a_pull_request_names_a_notes_file(config):
    for repo, number in (("acme/..", 7), ("../etc", 7), ("acme/widgets/x", 7), ("acme", 7), (REPO, 0)):
        with pytest.raises(ValueError):
            notes_path(config, repo, number, sensitive=False)
    with pytest.raises(ValueError):
        write_notes(config, REPO, 7, sensitive=False, text="x" * 1_000_001, base="")
