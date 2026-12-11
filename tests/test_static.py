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
    for name in ("refreshBoard", "openDrawer", "closeDrawer", "post", "checkSessions", "refreshSessionList", "checkSync", "watchSync"):
        assert re.search(rf"\bfunction {name}\(", SCRIPT), name
