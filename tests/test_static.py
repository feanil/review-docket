"""Checks on the page script that need no browser."""

import re
from pathlib import Path

STATIC = Path(__file__).parent.parent / "src" / "review_docket" / "static"
SCRIPT = (STATIC / "app.js").read_text()
# What the script may call without defining: the language's own words, and the browser's functions.
GIVEN = {
    "if", "for", "while", "switch", "catch", "function", "return", "typeof", "await", "async",
    "fetch", "setInterval", "clearInterval", "setTimeout", "clearTimeout",
    "decodeURIComponent", "encodeURIComponent",
}


def calls_not_defined(script: str) -> set[str]:
    """The functions a script calls that it does not define, leaving out what the language and the browser give it."""
    code = re.sub(r"//[^\n]*", "", script)
    code = re.sub(r"`(?:[^`\\]|\\.)*`|\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'", '""', code)
    defined = set(re.findall(r"\bfunction\s+(\w+)", code))
    defined |= set(re.findall(r"\b(?:const|let)\s+(\w+)\s*=", code))
    defined |= {name for group in re.findall(r"\(([\w\s,=]*)\)\s*=>", code) for name in re.findall(r"[A-Za-z_]\w*", group)}
    called = set(re.findall(r"(?<![.\w])([a-z_]\w*)\s*\(", code))
    return called - defined - GIVEN


def test_every_function_the_script_calls_is_defined_in_it():
    """An edit once deleted the functions that follow a sync, and nothing noticed until the page was used."""
    assert calls_not_defined(SCRIPT) == set()
    assert calls_not_defined(PANEL_SCRIPT) == set()
    # The browser's own question, asked before losing words, and its next frame, which the notes' colors wait for.
    assert calls_not_defined(NOTES_SCRIPT) == {"confirm", "requestAnimationFrame"}


PANEL_SCRIPT = (STATIC / "claude-panel.js").read_text()
NOTES_SCRIPT = (STATIC / "notes.js").read_text()


def test_the_list_of_a_pull_requests_sessions_asks_the_window_and_says_what_is_in_front():
    # In the desktop window showing a session is the window's to carry out; in a browser, the page goes to it.
    show = PANEL_SCRIPT.split("function showSession(session, pr = prId) {")[1].split("\n  }\n")[0]
    assert 'if (inDesktop) askWindow("row", { id: pr, tab: "claude", session });' in show
    assert "else location.assign(`/session/${encodeURIComponent(session)}/terminal?${new URLSearchParams({ pr })}`);" in show
    assert "showSession(link.dataset.pick, where);" in PANEL_SCRIPT
    # Starting or connecting one is done in a dialog of the page's own, not on another page. The page a pull request
    # with no session has opens the blank session's the same way, though it has no list of sessions.
    assert "openDialog(button.dataset.openDialog);" in PANEL_SCRIPT and "dialog.showModal();" in PANEL_SCRIPT
    opener = 'const button = event.target.closest?.("button[data-open-dialog]");\n    if (button) openDialog(button.dataset.openDialog);'
    assert PANEL_SCRIPT.count("openDialog(button.dataset.openDialog);") == 1
    assert PANEL_SCRIPT.index(opener) < PANEL_SCRIPT.index("if (!picker) return;")
    # The session's menu posts its draft and takes it off this pull request's list; the terminal's page does the rest.
    assert "postDraft(button);" in PANEL_SCRIPT and "removeHere(button);" in PANEL_SCRIPT
    assert 'askWindow("row", { id: prId, tab: "claude", session: "" });' in PANEL_SCRIPT      # none left: the offer
    assert 'form.closest("dialog")?.close();' in PANEL_SCRIPT
    # The app hears which session the tab has in front of you, only while it is on show; the window, only of news.
    assert "if (!session || document.hidden) return;" in PANEL_SCRIPT
    assert 'if (answer.changed && inDesktop) askWindow("changed", {});' in PANEL_SCRIPT
    # What the app sends back is drawn from a template, never run.
    assert 'document.createElement("template")' in PANEL_SCRIPT and "eval(" not in PANEL_SCRIPT


def test_the_script_has_each_part_the_pages_rely_on():
    for name in ("refreshBoard", "redrawMask", "drawDetail", "redrawDetail", "closeDetail", "post", "checkSessions",
                 "checkSync", "describeSync", "watchSync", "applySearch", "openBeside", "markBeside", "showKeys",
                 "askWindow", "showRow", "tellReview", "showGitHub", "showReview", "showDetails", "follow"):
        assert re.search(rf"\bfunction {name}\(", SCRIPT), name
    for name in ("askWindow", "showSession", "say", "ask", "send", "localItem", "refreshLocal", "openDialog", "noteUsed", "refresh",
                 "postDraft", "removeHere", "showOther"):
        assert re.search(rf"\bfunction {name}\(", PANEL_SCRIPT), name


def test_a_job_that_changed_nothing_leaves_the_list_as_it_is():
    """A redraw throws away the keyboard's place in the list, and a sync every minute mostly finds nothing new.
    A job that changed something is redrawn for, as is one you started here, and a page ten minutes old."""
    check = SCRIPT.split("async function checkSync() {")[1].split("\n  }\n")[0]
    redraw = "if (changed || askedHere || Date.now() - drawnAt >= REDRAW_AFTER) {"
    assert "const changed = String(state.changes) !== changes;" in check and redraw in check
    assert check.index(redraw) < check.index("await refreshBoard();") < check.index("await redrawDetail();")
    assert check.count("await refreshBoard();") == 1
    assert "const REDRAW_AFTER = 10 * 60 * 1000;" in SCRIPT
    assert "let changes = counted ? counted.dataset.changes : null;" in SCRIPT
    # A button on a page with no status line says "Claude is reading…" until the redraw puts it back.
    assert "if (now) askedHere = true;" in SCRIPT
    assert "if (!state.running) askedHere = false;" in check


def test_each_redraw_of_the_list_puts_the_masking_switch_it_brings_on_the_bar():
    """The bar is drawn once, and the switch that masks sensitive pull requests is on it. A redraw brings a fresh one."""
    assert 'const mask = document.getElementById("mask");' in SCRIPT
    redraw = SCRIPT.split("async function refreshBoard() {")[1].split("\n  }\n")[0]
    assert "board.innerHTML = html;\n    redrawMask();" in redraw
    swap = SCRIPT.split("function redrawMask() {")[1].split("\n  }\n")[0]
    assert 'board.querySelector("template#mask-fresh")' in swap and "fresh.remove();" in swap
    assert "if (!mask || fresh.innerHTML === mask.innerHTML) return;" in swap      # an unchanged switch is left be
    assert "mask.replaceChildren(fresh.content);" in swap
    # A switch pressed from the keyboard keeps the keyboard once it is replaced.
    assert swap.index("mask.contains(document.activeElement)") < swap.index("replaceChildren")
    assert 'if (focused) mask.querySelector("button")?.focus();' in swap


BESIDE = SCRIPT.split("---- beside the list")[1].split("---- the details")[0]


def test_github_opens_in_a_named_window_not_a_frame():
    """GitHub refuses to be framed, so the script must never try. In a browser it reuses one window, found by name."""
    assert "<iframe" not in SCRIPT and "createElement(\"iframe\")" not in SCRIPT
    assert "window.open(address, name" in SCRIPT and "openBeside(address, BESIDE)" in SCRIPT
    # The window can only be found again by name while it knows who opened it.
    assert '"noopener"' not in SCRIPT.split("function openBeside")[1].split("function nowShowing")[0]


def test_in_the_desktop_window_the_script_asks_for_a_row_and_selects_it():
    assert "window.reviewDocketDesktop === true" in SCRIPT
    assert "location.assign(`/shell/${what}?${new URLSearchParams(details)}`)" in BESIDE    # answered by the window, never loaded
    assert 'askWindow("row", { id, tab,' in BESIDE
    # With where the pull request is on GitHub, as its row says, for its GitHub panel to go straight there.
    assert "...(row.dataset.url ? { github: row.dataset.url } : {})" in BESIDE.split("function showRow(")[1].split("\n  }\n")[0]
    assert "window.reviewDocketPanes = " in BESIDE                      # how the window says what is on show
    assert "setCursor(row, false)" in BESIDE                            # going to a review selects its row
    assert 'link.dataset.beside === "exact"' in BESIDE


def test_each_of_a_rows_tabs_is_asked_for_by_name_and_the_title_asks_for_the_last_one():
    # GitHub, and only a link to one comment says where on GitHub; the review, by its session; the details.
    assert 'showRow(id, "github", exact ? { github: address, exact: "1" } : {})' in BESIDE
    assert 'showRow(id, "claude", { session })' in BESIDE
    assert 'showRow(id, "details")' in BESIDE
    assert 'showRow(id, "notes")' in BESIDE
    # A row's title names no tab, so the window shows the one the row was last on.
    assert 'showRow(wanted, link.dataset.tab || (solo ? "details" : ""))' in BESIDE
    keys = SCRIPT.split('document.addEventListener("keydown", (event) => {')[1]
    assert 'current.querySelector("a.title")?.click()' in keys          # Enter is a click on the title
    assert 'event.key === "d" && current' in keys and 'event.key === "g" && current?.dataset.url' in keys
    assert 'event.key === "n" && current' in keys
    # The tabs do not follow the cursor down the list: only a drawer in a browser does.
    assert "if (openId && next && !solo) drawDetail(next.dataset.id);" in keys


def test_the_window_is_told_when_a_row_gains_or_loses_its_review():
    """The Review tab is there only while there is a review, and the list is what can see that."""
    assert 'askWindow("tabs", { id, session: told[id] })' in BESIDE
    # The session its Claude tab shows, which the server puts on the row: not always the one its button shows.
    assert 'const reviewOf = (row) => row?.dataset.tabSession || "";' in BESIDE
    assert "tellReview(state.review || \"\")" in BESIDE                 # checked against what the window believes
    assert "markBeside();\n    tellReview();" in SCRIPT                  # and again whenever the list is redrawn


def test_a_rows_word_is_news_to_the_window_only_once_the_row_has_changed():
    """A Claude panel that took its pull request's last session off tells the window there is none, before the list
    is drawn again. The row still has the session until then, and telling the window so brought the terminal back,
    to say "That session is not in the list any more". The desktop window's tests run this script to show it."""
    settle = BESIDE.split("function settle(id, row, believed) {")[1].split("\n  }\n")[0]
    assert "const news = !Object.hasOwn(seen, id) || seen[id] !== session;" in settle
    assert "told[id] = news ? session : believed;" in settle
    # Both ways the list tells the window what a row has go by it: asking for the row, and checking what it believes.
    assert "if (row) settle(id, row, told[id]);" in BESIDE
    tell = BESIDE.split("function tellReview(known) {")[1].split("\n  }\n")[0]
    assert "if (settle(id, row, believed) && told[id] !== believed)" in tell
    assert "reviewOf(row)" not in tell and "reviewOf(row)" not in BESIDE.split("function showRow(")[1].split("\n  }\n")[0]


def test_details_on_a_page_of_their_own_keep_themselves_current():
    """In the desktop window the details are a tab: a page with no list beside it to do its redrawing."""
    assert 'document.getElementById("drawer") || document.getElementById("detail")' in SCRIPT
    assert 'const solo = panel?.id === "detail"' in SCRIPT
    assert 'board ? board.querySelector(".shell") : solo ? panel.querySelector(".detail") : null' in SCRIPT
    assert "if (board || solo) {" in SCRIPT                              # it polls for sessions like the list
    assert "if (solo) await redrawDetail();" in SCRIPT                   # and catches up when its tab is shown again
    # Pages hear of each other's changes through the window.
    assert 'if (inDesktop) askWindow("changed");' in SCRIPT
    assert "window.reviewDocketChanged = async () => {" in SCRIPT


def test_a_question_mark_opens_the_list_of_keys_but_not_while_typing():
    handler = SCRIPT.split('document.addEventListener("keydown", (event) => {')[1]
    guard = handler.index('closest?.("input, select, textarea, button")')
    question = handler.index('event.key === "?"')
    assert guard < question                         # in the search box, "?" is just a character
    assert handler.index("if (keys?.open) return;") < handler.index('event.key === "Escape"')
    assert "keys.showModal()" in SCRIPT             # a real dialog: Esc and focus are the browser's job


# ------------------------------------------------------ the terminal's page

TERMINAL_SCRIPT = (STATIC / "terminal.js").read_text()
VENDOR = STATIC / "vendor" / "xterm"


def test_the_list_opens_a_sessions_terminal_beside_it_and_marks_the_row():
    assert 'closest?.("a[data-beside], a[data-terminal], a[data-claude], a[data-detail]")' in BESIDE
    assert "showReview(id, link.dataset.terminal, link.href)" in BESIDE
    assert "openBeside(address, TERMINAL)" in BESIDE
    assert 'const TERMINAL = "review-docket-claude"' in BESIDE       # a window of its own in a browser, beside GitHub's
    assert 'row.classList.toggle("shows-claude", on && showing.panels.includes("claude"))' in BESIDE


def test_the_terminal_emulator_is_shipped_with_its_licenses():
    for name in ("xterm.js", "xterm.css", "addon-fit.js", "LICENSE", "LICENSE-addon-fit", "README.md"):
        assert (VENDOR / name).is_file(), name
    assert "e.Terminal=" in (VENDOR / "xterm.js").read_text()
    assert "FitAddon" in (VENDOR / "addon-fit.js").read_text()
    for name in ("LICENSE", "LICENSE-addon-fit"):
        assert "The xterm.js authors" in (VENDOR / name).read_text() and "Permission is hereby granted" in (VENDOR / name).read_text()
    # No pointer to a source map that is not here to be fetched.
    assert "sourceMappingURL" not in (VENDOR / "xterm.js").read_text()[-300:]


def test_the_terminal_page_talks_to_its_own_server_only():
    assert "/session/${encodeURIComponent(session)}/terminal/socket" in TERMINAL_SCRIPT
    assert "location.host" in TERMINAL_SCRIPT and "http://" not in TERMINAL_SCRIPT and "https://" not in TERMINAL_SCRIPT
    # What Claude prints is handed to the terminal as bytes. None of it is ever made into markup.
    assert "term.write(new Uint8Array(event.data))" in TERMINAL_SCRIPT
    assert "innerHTML" not in TERMINAL_SCRIPT and "insertAdjacentHTML" not in TERMINAL_SCRIPT
    assert "eval(" not in TERMINAL_SCRIPT and "new Function" not in TERMINAL_SCRIPT


def test_a_terminal_that_follows_the_desktop_changes_with_it_and_tells_claude_code():
    """Claude Code, with its theme set to auto, asks to be told when the terminal goes from light to dark (private
    mode 2031), and asks the terminal's background again when it is, which xterm.js answers from its colors."""
    part = TERMINAL_SCRIPT.split("// ----------------------------------------------------- light and dark")[1]
    part = part.split("// Show the panel that takes the terminal's place")[0]
    assert 'const follows = body.classList.contains("term-auto");' in TERMINAL_SCRIPT
    assert 'registerCsiHandler({ prefix: "?", final: "h" }' in part and 'registerCsiHandler({ prefix: "?", final: "l" }' in part
    assert part.count("return false;") == 2                       # xterm.js still does whatever else it was asked
    assert 'desktopDark.addEventListener("change", () => {\n      term.options.theme = colors();' in part
    assert 'if (toldOfScheme) send(encoder.encode(isDark() ? "\\x1b[?997;1n" : "\\x1b[?997;2n"));' in part
    # Joined again, the page hears the mode again from what the app sends again, and only from that.
    assert "term.reset();        // everything printed so far is about to be sent again\n      toldOfScheme = false;" in TERMINAL_SCRIPT
    css = (STATIC / "app.css").read_text()
    assert ".term-light, .term-auto { --term-bg: #fbfcfd;" in css
    assert "@media (prefers-color-scheme: dark) {\n  .term-auto { --term-bg: #12161c;" in css
    # Nothing of xterm.js's own black is left under the last row, light or dark.
    assert ".term-screen .xterm .xterm-viewport { background-color: var(--term-bg); }" in css


def test_the_terminal_page_has_the_keys_a_terminal_needs_and_both_ways_out():
    assert 'send(encoder.encode("\\x1b\\r"))' in TERMINAL_SCRIPT           # Shift+Enter: a new line, not "send"
    assert 'letter === "c"' in TERMINAL_SCRIPT and "copySelection()" in TERMINAL_SCRIPT
    assert "/terminal/close" in TERMINAL_SCRIPT and "/open`" in TERMINAL_SCRIPT
    # A pane that is not on show reports no room. Fitting to that would have Claude redraw two columns wide.
    assert "document.hidden || screenBox.clientWidth < 120" in TERMINAL_SCRIPT


def test_in_the_desktop_window_an_ended_session_stays_in_its_tab_saying_so():
    """A tab cannot be closed there. The page says the session has ended, and offers to resume it, but not to close."""
    assert "/shell/close" not in TERMINAL_SCRIPT
    assert 'if (inDesktop) over.querySelector("[data-leave]")?.remove();' in TERMINAL_SCRIPT
    leave = TERMINAL_SCRIPT.split("function leave(")[1].split("\n  }\n")[0]
    assert "if (!inDesktop) {" in leave and "window.close();" in leave       # only a browser's tab or window is closed
    assert "socket = null;" in leave and "finish(title, text);" in leave     # the old terminal's last words are not news
    assert leave.index("leaving = false;") < leave.index("finish(title, text);")    # so that Resume here can connect again
    moved = TERMINAL_SCRIPT.split("async function moveToDesktop() {")[1].split("\n  }\n")[0]
    assert 'leave("This session has moved to the Claude desktop app"' in moved


def test_a_link_claude_printed_is_the_desktop_windows_to_route_and_a_new_tab_in_a_browser():
    follow = TERMINAL_SCRIPT.split("function follow(address) {")[1].split("\n  }\n")[0]
    assert 'if (target.protocol !== "https:" && target.protocol !== "http:") return;' in follow     # web addresses only
    asked = 'location.assign(`/shell/link?${new URLSearchParams({ id: body.dataset.pr || "", url: target.href })}`);'
    assert asked in follow and follow.index("if (inDesktop) {") < follow.index(asked)
    assert follow.index(asked) < follow.index('window.open(target.href, "_blank", "noopener");')
    assert "linkHandler: { activate: (_event, address) => follow(address) }" in TERMINAL_SCRIPT


def test_the_terminal_page_watches_a_first_pass_until_it_can_carry_it_on():
    """While a review's first pass runs there is no terminal to join: the page shows the pass instead."""
    assert "/first-pass?at=${passAt}" in TERMINAL_SCRIPT
    assert "if (watching) watch();\n  else connect();" in TERMINAL_SCRIPT
    # A page that is not on show does not look, and catches up when it is shown again.
    assert "if (!watching || looking || document.hidden) return;" in TERMINAL_SCRIPT
    # A pass that finished becomes the terminal; the terminal is only put on the page once it is shown.
    assert 'if (heard.state === "finished") {\n      connect();' in TERMINAL_SCRIPT
    assert "function connect() {\n    leaveFirstPass();\n    openTerminal();" in TERMINAL_SCRIPT
    assert TERMINAL_SCRIPT.count("term.open(screenBox)") == 1
    # What Claude says and does is put on the page as text.
    draw = TERMINAL_SCRIPT.split("function drawEntry(entry) {")[1].split("\n  }\n")[0]
    assert "textContent" in draw and "innerHTML" not in draw


def test_the_terminal_page_says_when_it_has_the_keyboard_not_only_when_it_is_on_show():
    """A terminal on screen beside what you are reading, with nobody in it, has not been looked at."""
    assert 'socket.send(JSON.stringify({ type: "focus", focused: now }));' in TERMINAL_SCRIPT
    assert "const now = !document.hidden && document.hasFocus();" in TERMINAL_SCRIPT
    assert 'window.addEventListener("blur", tellFocus);' in TERMINAL_SCRIPT
    # Each socket is a page of its own to the app, which has heard nothing on a new one.
    joined = TERMINAL_SCRIPT.split('if (said.type === "live") {')[1].split("} else if")[0]
    assert "hadKeyboard = null;" in joined and "tellFocus();" in joined


def test_a_reviews_model_and_effort_are_shown_and_sent_only_for_other():
    """A profile says its own model and effort. Other, whose value is no profile, needs both chosen."""
    other = PANEL_SCRIPT.split("function showOther(form) {")[1].split("\n  }\n")[0]
    assert 'const other = form.querySelector(\'select[name="profile"]\')?.value === "";' in other
    assert "part.hidden = !other;" in other and "field.disabled = !other;" in other       # put away, and not sent
    assert 'if (form && event.target.name === "profile") showOther(form);' in PANEL_SCRIPT
    assert 'for (const form of document.querySelectorAll("form[data-start]")) showOther(form);' in PANEL_SCRIPT
    # Hidden, the model and effort stay hidden: they are laid out side by side, as a grid, otherwise.
    assert ".start-pair[hidden] { display: none; }" in (STATIC / "app.css").read_text()


def test_starting_a_review_or_a_session_is_a_form_of_fields_one_under_another_with_what_to_do_at_its_foot():
    """Each field has a place of its own, whatever is shown: they once flowed along a line, and wrapped wherever
    they came to its end, so that the button to start one turned up beside one field or under another."""
    css = (STATIC / "app.css").read_text()
    assert ".start { display: grid; gap: 0.85rem; max-width: 32rem; }" in css and ".local-search { margin-top: 0.75rem; max-width: 32rem; }" in css
    assert ".start-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 0.85rem; }" in css
    assert ".dialog .start-acts { justify-content: flex-end;" in css
    assert "flex-wrap: wrap; align-items: end" not in css.split(".start {")[1].split("}")[0]
    # Cancel, beside the button that starts one, shuts its dialog.
    assert 'event.target.closest?.("button[data-close-dialog]")?.closest("dialog")?.close();' in PANEL_SCRIPT


def test_a_hidden_choice_in_a_menu_stays_hidden():
    """Choices are laid out as rows, which would show one marked hidden: the session menu's Move to desktop app and
    End session while a first pass runs, when the bar's own Stop is the one thing to do."""
    css = (STATIC / "app.css").read_text()
    assert re.search(r"^\.choice\[hidden\] \{ display: none; \}", css, re.MULTILINE)
    # With none of its choices showing, no line is left under what the menu says.
    assert ".picker-menu:not(:has(> .choice:not([hidden]))) > .session-facts { margin-bottom: 0; border-bottom: 0; }" in css


def test_a_claude_panel_with_no_review_has_the_words_and_sizes_of_the_details():
    """Its page goes by the same name as the row's Review button, which alone is quiet."""
    css = (STATIC / "app.css").read_text()
    assert "summary.claude-start { color: var(--ink-3); }" in css
    assert not re.search(r"^\.claude-start\s*\{", css, re.MULTILINE)          # not every word of the page
    assert ".detail h1, .claude-start h1 {" in css and ".detail h2, .claude-start h2 {" in css


def test_the_claude_panel_lists_your_sessions_as_text_and_shows_the_one_chosen_in_its_place():
    """What a session's transcript says is set as text, never as markup: it is whatever you typed to Claude."""
    part = PANEL_SCRIPT.split("---- connecting a session you have")[1].split("---- the dialogs")[0]
    assert "innerHTML" not in part and "textContent" in part
    assert "dialog?.close();\n      showSession(session);" in part
    assert "setInterval(refreshLocal, 4000)" in part
    assert "if (document.hidden || (dialog && !dialog.open)) return;" in part      # a shut dialog's list waits
    # A search as you type asks with its words, and shows only the answer to the last question asked.
    assert "q: words" in part and "if (mine !== localAsked) return;" in part


def test_expand_all_leaves_quiet_rows_folded_and_collapse_all_closes_everything():
    part = SCRIPT.split('event.target.closest?.("[data-fold-all]")')[1].split("\n  });\n")[0]
    assert 'const open = button.dataset.foldAll === "open";' in part
    assert 'const kinds = open ? ["lane", "group"] : ["lane", "group", "fold"];' in part
    assert "`#board details.${kind}`" in part and "details.open = open;" in part
    # Each change sets off a toggle, and that is what remembers it, as for one made by hand.
    assert 'localStorage.setItem(key, details.open ? "open" : "closed");' in SCRIPT


def test_m_opens_the_selected_rows_lanes_and_a_lane_chosen_closes_them():
    """A row's lane marker opens its list of lanes. Its key is m, and it is listed with the others."""
    assert 'event.key === "m" && current' in SCRIPT and 'current.querySelector(".move-menu")' in SCRIPT
    assert 'form.closest(".move-menu")?.removeAttribute("open")' in SCRIPT
    # Both kinds of list close together, at a click elsewhere or at Esc, and survive the board being redrawn.
    assert SCRIPT.count('".review-menu[open], .move-menu[open]"') == 3
    board = (STATIC.parent / "templates" / "board.html").read_text()
    assert "<dt><kbd>m</kbd></dt><dd>Move it to another lane</dd>" in board


def test_starting_a_review_or_moving_another_row_leaves_the_selected_row_where_it_is():
    """The selected row is the one on show beside the list. A row's own lists put nothing new there."""
    click = SCRIPT.split('const menu = event.target.closest?.(".review-menu, .move-menu");')[1].split("const link =")[0]
    assert "setCursor" not in click
    # A link in a row's list that does show the row beside the list, as "Another model or effort…" does, selects it.
    assert "if (row) setCursor(row, false);" in SCRIPT


# --------------------------------------------------------- the list of mentions

MENTIONS = SCRIPT.split("---- mentions")[1].split("---- keyboard")[0]


def test_an_at_sign_opens_the_list_of_mentions_but_not_while_typing_and_the_list_has_its_own_keys():
    handler = SCRIPT.split('document.addEventListener("keydown", (event) => {')[1]
    assert handler.index('closest?.("input, select, textarea, button")') < handler.index('event.key === "@"')
    # While it is up, j and k move through it, and the list's own keys do nothing.
    assert handler.index("if (mentionsDialog?.open) {") < handler.index('event.key === "Escape"')
    assert "mentionsDialog.showModal();" in MENTIONS        # a real dialog: Esc and focus are the browser's job


def test_each_redraw_of_the_list_brings_the_at_and_its_count_and_redraws_the_open_list_of_mentions():
    redraw = SCRIPT.split("async function refreshBoard() {")[1].split("\n  }\n")[0]
    assert "redrawMask();\n    redrawMentionsButton();" in redraw
    assert "if (mentionsDialog?.open) await loadMentions(true);" in redraw
    swap = MENTIONS.split("function redrawMentionsButton() {")[1].split("\n  }\n")[0]
    assert 'board.querySelector("template#mentions-fresh")' in swap and "fresh.remove();" in swap
    # While the list is up, what is new in it is being seen: no count comes back on the @ behind it.
    assert "mentionsDialog?.open" in swap


def test_opening_the_list_of_mentions_marks_seen_only_what_it_shows():
    load = MENTIONS.split("async function loadMentions(again = false) {")[1].split("\n  }\n")[0]
    assert "if (mentionsDialog.open) markMentionsSeen();" in load
    seen = MENTIONS.split("function markMentionsSeen() {")[1].split("\n  }\n")[0]
    assert 'querySelector(".mentions-body")?.dataset.latest' in seen and 'fetch("/mentions/seen"' in seen


def test_showing_a_pull_request_in_the_list_clears_what_hides_it_and_opens_what_it_is_in():
    # From whichever dialog over the list asked: the list of mentions, or History.
    show = MENTIONS.split("async function showInList(id, dialog = mentionsDialog) {")[1].split("\n  }\n")[0]
    assert show.index("dialog.close();") < show.index("rowOf(id)")
    assert 'address.search = group ? new URLSearchParams({ group }).toString() : "";' in show
    assert 'row.closest("details")' in show and "details.open = true;" in show and "setCursor(row, false);" in show
    assert 'row.scrollIntoView({ block: "center" });' in show
    # And opened, as its title opens it: beside the list in the desktop window, in the drawer in a browser.
    assert show.index("setCursor(row, false);") < show.index("follow(title, id);")


def test_what_is_not_on_your_list_opens_in_your_browser_from_the_desktop_window():
    outside = MENTIONS.split("function openOutside(href) {")[1].split("\n  }\n")[0]
    assert 'if (inDesktop) askWindow("browser", { url: address });' in outside
    assert "else openBeside(address, BESIDE);" in outside


def test_stopping_tracking_a_row_offers_an_undo_that_sends_the_form_back_the_other_way():
    submit = SCRIPT.split('document.addEventListener("submit", async (event) => {')[1].split("\n  });\n")[0]
    assert "if (form.dataset.undo) offerUndo(form);" in submit
    undo = SCRIPT.split("function offerUndo(form) {")[1].split("\n  }\n")[0]
    assert 'back.set(name, value === "0" ? "1" : "0")' in undo
    assert "notice.replaceChildren(form.dataset.undo, undo);" in undo     # words as text, never as markup
    assert 'notice.classList.add("is-done");' in undo
    say = SCRIPT.split("function say(text) {")[1].split("\n  }\n")[0]
    assert 'notice.classList.remove("is-done");' in say                  # a failure after it is in red again


# ----------------------------------------------------- a pull request's notes


def test_notes_are_saved_as_you_type_and_whenever_the_page_goes_out_of_sight():
    events = NOTES_SCRIPT.split("// ------------------------------------------------------------ events")[1]
    assert 'box.addEventListener("input"' in events and "soon();" in events
    assert 'box.addEventListener("blur", () => save());' in events
    assert 'if (document.hidden) save({ leaving: true });' in events
    assert 'window.addEventListener("pagehide", () => save({ leaving: true }));' in events
    assert "keepalive: leaving" in NOTES_SCRIPT          # a page that goes away still gets its last save there


def test_the_desktop_window_has_notes_saved_and_waits_for_the_answer():
    # It runs this before it closes a Notes pane, or itself, and waits on what it returns.
    flush = NOTES_SCRIPT.split("window.reviewDocketFlush = () => {")[1].split("\n  };\n")[0]
    assert 'request.open("POST", address, false);' in flush                  # false: the answer comes before it returns
    assert "return true;" in flush and "return false;" in flush


def test_a_save_says_what_it_was_written_over_and_stops_when_the_notes_changed_elsewhere():
    assert "new URLSearchParams({ text, base: version, writer, sequence: number })" in NOTES_SCRIPT
    assert "response.status === 409" in NOTES_SCRIPT and "changedElsewhere(" in NOTES_SCRIPT
    save = NOTES_SCRIPT.split("async function save(")[1].split("\n  }\n")[0]
    assert "if (stuck || !unsaved()) return;" in save                         # nothing more is written over them
    # Loading theirs over yours puts yours on the clipboard first, or asks.
    load = NOTES_SCRIPT.split('getElementById("notes-load").addEventListener("click"')[1].split("\n  });\n")[0]
    assert load.index("navigator.clipboard.writeText(box.value)") < load.index("take(fresh)")
    assert "confirm(" in load


STYLES = (STATIC / "app.css").read_text()


def rules(selector_start: str) -> dict[str, str]:
    """The stylesheet's rules whose selectors start with `selector_start`, by selector."""
    return {
        selector.strip(): body
        for selector, body in re.findall(r"(?m)^([^\s/@{}][^{}]*)\{([^{}]*)\}", STYLES)
        if selector.strip().startswith(selector_start)
    }


def rule(selector: str) -> str:
    """The body of the stylesheet's rule for exactly `selector`, or nothing."""
    return rules(selector).get(selector, "")


def test_the_notes_are_colored_by_a_copy_behind_the_box_made_of_text_alone():
    assert "innerHTML" not in NOTES_SCRIPT and "insertAdjacentHTML" not in NOTES_SCRIPT     # nothing typed becomes markup
    assert "made.append(" in NOTES_SCRIPT and "paint.replaceChildren(" in NOTES_SCRIPT
    # The box's own text goes see-through only once the copy is drawn: without the script, it shows as it is.
    start = NOTES_SCRIPT.split("// Ready to write in")[1]
    assert start.index("paintNow();") < start.index('field.classList.add("is-painted");')
    assert rule(".notes-text") and "transparent" not in rule(".notes-text")
    assert "color: transparent" in rule(".notes-field.is-painted .notes-text")
    # Typing, scrolling and notes loaded from the file all redraw it, or keep it in step.
    assert 'box.addEventListener("scroll", follow);' in NOTES_SCRIPT
    events = NOTES_SCRIPT.split("// ------------------------------------------------------------ events")[1]
    assert "repaint();" in events.split('box.addEventListener("input"')[1].split("});")[0]
    assert "paintNow();" in NOTES_SCRIPT.split("function take(fresh) {")[1].split("\n  }\n")[0]


def test_the_box_and_its_copy_are_laid_out_alike_and_the_colors_take_no_room():
    shared = rule(".notes-text, .notes-paint")
    for setting in ("position: absolute", "padding:", "border:", "font:", "tab-size:", "white-space: pre-wrap",
                    "overflow-wrap:", "scrollbar-gutter: stable", "letter-spacing:"):
        assert setting in shared, setting
    for selector in ('.notes-text', '.notes-paint', '.notes-field.is-painted .notes-text'):
        for setting in ("padding", "border-width", "font", "white-space", "letter-spacing"):
            assert f"{setting}:" not in rule(selector), (selector, setting)
    colors = rules(".md-")
    assert {".md-heading", ".md-code", ".md-url", ".md-ref", ".md-mark"} <= set(colors)
    for selector, body in colors.items():
        for setting in ("font", "padding", "margin", "border:", "border-width", "letter-spacing", "word-spacing", "display"):
            assert f"{setting}" not in body.replace("border-radius", ""), (selector, setting)


def test_quotes_on_the_details_wrap_at_the_width_of_the_words_around_them():
    """A quote with a long address once spread every quote in its list past the box, and the page with it.

    Both lists are grids, whose column grows to the longest word in it. Only `anywhere` breaks such a word when
    the column is sized: `break-word` breaks it only once the column has grown.
    """
    for selector in (".evidence", ".reading"):
        assert "display: grid" in rule(selector), selector
        assert "overflow-wrap: anywhere" in rule(selector), selector


def test_the_lists_age_is_a_size_smaller_than_the_bars_words():
    """It says little most of the time, and keeps out of the way. The desktop window's strip matches the bar's words,
    so it measures the group the age is in, not the age (desktop.BAR_WATCH)."""
    rule = STYLES.split("\n.sync-age {")[1].split("}")[0]
    assert "font-size: 0.87rem;" in rule


def test_the_log_under_the_lists_age_never_scrolls():
    """It lists no more than fit (synclog.SHOWN), so it has no height of its own to scroll within."""
    rule = STYLES.split("\n.sync-log {")[1].split("}")[0]
    assert "max-height" not in rule and "overflow" not in rule
