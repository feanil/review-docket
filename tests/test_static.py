"""Checks on the page script that need no browser."""

import re
from pathlib import Path

SCRIPT = (Path(__file__).parent.parent / "src" / "review_docket" / "static" / "app.js").read_text()
# What the script may call without defining: the language's own words, and the browser's functions.
GIVEN = {
    "if", "for", "while", "switch", "catch", "function", "return", "typeof", "await", "async",
    "fetch", "setInterval", "clearInterval", "setTimeout", "clearTimeout",
    "decodeURIComponent", "encodeURIComponent",
}


def test_every_function_the_script_calls_is_defined_in_it():
    """An edit once deleted the functions that follow a sync, and nothing noticed until the page was used."""
    code = re.sub(r"//[^\n]*", "", SCRIPT)
    code = re.sub(r"`(?:[^`\\]|\\.)*`|\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'", '""', code)
    defined = set(re.findall(r"\bfunction\s+(\w+)", code))
    defined |= set(re.findall(r"\b(?:const|let)\s+(\w+)\s*=", code))
    defined |= {name for group in re.findall(r"\(([\w\s,=]*)\)\s*=>", code) for name in re.findall(r"[A-Za-z_]\w*", group)}
    called = set(re.findall(r"(?<![.\w])([a-z_]\w*)\s*\(", code))
    assert called - defined - GIVEN == set()


def test_the_script_has_each_part_the_pages_rely_on():
    for name in ("refreshBoard", "openDrawer", "closeDrawer", "post", "checkSessions", "refreshSessionList", "checkSync",
                 "watchSync", "applySearch", "openBeside", "markBeside", "showKeys"):
        assert re.search(rf"\bfunction {name}\(", SCRIPT), name


def test_github_opens_in_a_named_window_not_a_frame():
    """GitHub refuses to be framed, so the script must never try. It reuses one window, found by name."""
    assert "<iframe" not in SCRIPT and "createElement(\"iframe\")" not in SCRIPT
    assert 'window.open(address, BESIDE' in SCRIPT
    # The window can only be found again by name while it knows who opened it.
    assert '"noopener"' not in SCRIPT.split("function openBeside")[1].split("function markBeside")[0]


def test_in_the_desktop_window_the_script_asks_for_a_pane_and_selects_the_row():
    beside = SCRIPT.split("GitHub, beside the list")[1].split("------ drawer")[0]
    assert "window.reviewDocketDesktop === true" in beside
    assert "location.assign(`/shell/show?${ask}`)" in beside           # answered by the window, never loaded
    assert "window.reviewDocketPanes = " in beside                      # how the window says what is open
    assert "setCursor(row, false)" in beside                            # going to a review selects its row
    assert 'link.dataset.beside === "exact"' in beside


def test_a_question_mark_opens_the_list_of_keys_but_not_while_typing():
    handler = SCRIPT.split('document.addEventListener("keydown", (event) => {')[1]
    guard = handler.index('closest?.("input, select, textarea, button")')
    question = handler.index('event.key === "?"')
    assert guard < question                         # in the search box, "?" is just a character
    assert handler.index("if (keys?.open) return;") < handler.index('event.key === "Escape"')
    assert "keys.showModal()" in SCRIPT             # a real dialog: Esc and focus are the browser's job
