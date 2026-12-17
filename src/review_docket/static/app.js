// Progressive enhancement only: every link and form on the page works without this file.
(() => {
  "use strict";

  const board = document.getElementById("board");
  // A pull request's details are drawn into a panel: a drawer over the list, or the whole of a page
  // of their own. The desktop window shows that page as the row's Details tab.
  const panel = document.getElementById("drawer") || document.getElementById("detail");
  const solo = panel?.id === "detail";
  const syncBox = document.getElementById("sync");
  const syncText = document.getElementById("sync-text");
  const notice = document.getElementById("notice");
  const mask = document.getElementById("mask");      // where the switch that masks sensitive pull requests goes
  // The desktop window says so when a page is inside it. The window marks the page as well, before
  // anything is drawn; this is for a page that was drawn before the window could.
  const inDesktop = window.reviewDocketDesktop === true;
  if (inDesktop) document.documentElement.classList.add("in-desktop");
  let openId = solo ? panel.dataset.id : null;
  let lastOpener = null;

  const partial = (url) => {
    const target = new URL(url, location.href);
    target.searchParams.set("partial", "1");
    return fetch(target, { headers: { "X-Requested-With": "fetch" } }).then((response) => {
      if (!response.ok) throw new Error(`The server answered ${response.status}.`);
      return response.text();
    });
  };

  // ------------------------------------------------------------- board

  let boardAsked = 0;

  async function refreshBoard() {
    if (!board) return;
    const mine = ++boardAsked;
    const cursor = document.querySelector(".row.is-cursor")?.dataset.id;
    const html = await partial(location.href);
    await released();
    if (mine !== boardAsked) return;      // a newer request is on its way; its answer is the one to show
    // A list that is open, of ways to start a review or of lanes to move to, stays open if its row still has one,
    // with what you ticked in it still ticked.
    const open = document.querySelector(".review-menu[open], .move-menu[open]");
    const choosing = open?.closest(".row")?.dataset.id;
    const kind = open?.classList.contains("move-menu") ? ".move-menu" : ".review-menu";
    const ticked = [...(open?.querySelectorAll("input[type=checkbox]:checked") ?? [])].map((box) => box.value);
    board.innerHTML = html;
    redrawMask();
    redrawMentionsButton();
    if (choosing) {
      const menu = rowOf(choosing)?.querySelector(kind);
      menu?.setAttribute("open", "");
      for (const box of menu?.querySelectorAll("input[type=checkbox]") ?? []) box.checked = ticked.includes(box.value);
    }
    restoreGroups();
    markBeside();
    tellReview();
    if (cursor) setCursor(rowOf(cursor), false);
    if (mentionsDialog?.open) await loadMentions(true);      // what the list of mentions says may have changed too
    if (historyDialog?.open) await loadHistory(true);        // and History, which looks whenever the list changes
  }

  // The switch that masks sensitive pull requests is on the bar, which is drawn once. Each redraw of the
  // list brings a fresh one, counted with the rows, to put in its place: names shown or masked from this
  // page or another, or a sync that brings the first sensitive pull request, show on it as on the rows.
  function redrawMask() {
    const fresh = board.querySelector("template#mask-fresh");
    if (!fresh) return;
    fresh.remove();
    if (!mask || fresh.innerHTML === mask.innerHTML) return;
    const focused = mask.contains(document.activeElement);
    mask.replaceChildren(fresh.content);
    if (focused) mask.querySelector("button")?.focus();      // a switch that had the keyboard keeps it
  }

  // Redrawing part of the page while a button in it is held down would swallow the click.
  // Anything that redraws by itself waits here until the pointer is up.
  let pressed = false;
  let onRelease = [];
  document.addEventListener("pointerdown", () => { pressed = true; }, true);
  for (const type of ["pointerup", "pointercancel"]) {
    document.addEventListener(type, () => {
      pressed = false;
      // After the click that this release completes has been delivered.
      setTimeout(() => { onRelease.splice(0).forEach((resume) => resume()); }, 0);
    }, true);
  }

  function released() {
    return pressed ? new Promise((resume) => onRelease.push(resume)) : Promise.resolve();
  }

  // Lanes, groups and folds are all <details>. Each remembers how it was left, in this
  // browser, whenever that differs from how the page draws it (the fold of snoozed rows
  // at the foot of a lane starts closed; everything else starts open).
  const startsOpen = (details) => !details.classList.contains("fold");

  function restoreGroups() {
    for (const details of document.querySelectorAll("details[data-key]")) {
      const kept = localStorage.getItem(`fold:${details.dataset.key}`);
      if (kept) details.open = kept === "open";
    }
  }

  document.addEventListener("toggle", (event) => {
    const details = event.target;
    if (!(details instanceof HTMLDetailsElement) || !details.dataset.key) return;
    const key = `fold:${details.dataset.key}`;
    if (details.open === startsOpen(details)) localStorage.removeItem(key);
    else localStorage.setItem(key, details.open ? "open" : "closed");
  }, true);

  // Expand all and collapse all, over the lanes. Expanding opens every lane and group, and leaves the folds of
  // snoozed rows as they are: you set those aside to keep them out of sight. Collapsing closes the lot. Each one
  // changed is remembered, as one changed by hand is.
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-fold-all]");
    if (!button) return;
    const open = button.dataset.foldAll === "open";
    const kinds = open ? ["lane", "group"] : ["lane", "group", "fold"];
    for (const details of document.querySelectorAll(kinds.map((kind) => `#board details.${kind}`).join(", "))) {
      details.open = open;
    }
  });

  // ------------------------------------------------------------ search

  // Search only looks through what is already on this machine, so it can answer as you type.
  const search = document.getElementById("q");
  let searchTimer = null;

  function applySearch() {
    clearTimeout(searchTimer);
    const address = new URL(location.href);
    const words = search.value.trim();
    if (words === (address.searchParams.get("q") || "")) return;
    if (words) address.searchParams.set("q", words);
    else address.searchParams.delete("q");
    history.replaceState(null, "", address);
    refreshBoard();
  }

  if (search && board) {
    search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(applySearch, 80);
    });
    search.form.addEventListener("submit", (event) => {
      event.preventDefault();
      applySearch();
    });
  }

  // ---------------------------------------------------- beside the list

  // A pull request has three things to show: its page on GitHub, its Claude review in a terminal,
  // and its details. GitHub does not allow its pages inside another page, so the three cannot all
  // be parts of this one.
  //
  // In the desktop window they do not have to be: the window keeps them as tabs beside the list, a
  // set for each pull request, and each tab keeps its place while another is on show. A page only
  // has to say which row is wanted, and on which tab. It does that by "going" to an address the
  // window answers itself, so the page never actually leaves.
  //
  // In a browser the details are a drawer over the list, and the nearest thing to the other panels is
  // a window each, placed to the right of this one and reused for every pull request. A window is
  // found again by name, which only works while it still knows this page opened it; that is why it
  // is opened without "noopener". These links lead only to github.com and to this app: the server
  // refuses to link anywhere else.
  const BESIDE = "review-docket-github";
  const TERMINAL = "review-docket-claude";
  const NOTES = "review-docket-notes";
  const besides = {};             // the windows this page has opened in a browser, by name
  // The row on show beside the list, the view of it in front, and every view of it on show: in the
  // desktop window, its panels side by side; in a browser, the one window this page opened for it.
  let showing = { row: null, tab: null, panels: [] };
  let withPanes = new Set();      // the rows with panes kept open, in the desktop window
  let terminals = "";             // the sessions with a terminal open there
  const told = {};                // the review the window has for each row, as this page last told or heard it
  const seen = {};                // the review each row said it had when this page last looked

  try {
    const kept = JSON.parse(sessionStorage.getItem("beside"));
    if (kept && typeof kept === "object") {
      const tab = kept.tab ?? null;
      showing = { row: kept.row ?? null, tab, panels: Array.isArray(kept.panels) ? kept.panels : tab ? [tab] : [] };
    }
  } catch {
    // Nothing kept, or something kept by an older version of this page.
  }

  const rowOf = (id) => (id ? document.querySelector(`.row[data-id="${CSS.escape(id)}"]`) : null);
  // The session a row's Claude tab shows, if it has one to show: the one you had in front of you there last,
  // else the one the row's button shows. The button can show another, one that needs you: clicking it shows that.
  const reviewOf = (row) => row?.dataset.tabSession || "";

  // Ask the desktop window for something. It answers the address itself and never lets the page go there.
  function askWindow(what, details = {}) {
    location.assign(`/shell/${what}?${new URLSearchParams(details)}`);
  }

  // The review the window is to take a row to have. What the row says is news only if it has changed
  // since this page last looked at it. Until the list is drawn again, a row can be out of date: a Claude
  // panel that started, connected or took off a session has told the window since, and the window knows
  // better. Then what the window `believed` stands; told the row's old word, the window would bring back a
  // session just taken off the pull request. Says whether the row had news.
  function settle(id, row, believed) {
    const session = reviewOf(row);
    const news = !Object.hasOwn(seen, id) || seen[id] !== session;
    seen[id] = session;
    told[id] = news ? session : believed;
    return news;
  }

  // Show a pull request beside the list in the desktop window: with the panel named turned on and in
  // front, or with none named as it was last shown. A page that can see the row says which review it
  // has as it asks, and where the pull request is on GitHub, for its GitHub panel to go straight there.
  function showRow(id, tab = "", more = {}) {
    const row = rowOf(id);
    if (row) settle(id, row, told[id]);
    const seen = row ? { session: told[id], ...(row.dataset.url ? { github: row.dataset.url } : {}) } : {};
    askWindow("row", { id, tab, ...seen, ...more });
  }

  // Tell the window which review the row on show has, when that is news to it: its Claude panel comes
  // and goes with this. `known` is what the window has just said it believes.
  function tellReview(known) {
    const id = showing.row;
    const row = inDesktop ? rowOf(id) : null;
    if (!row) return;
    const believed = known === undefined ? told[id] : known;
    if (settle(id, row, believed) && told[id] !== believed) askWindow("tabs", { id, session: told[id] });
  }

  function besideShape() {
    const screenLeft = screen.availLeft ?? 0;
    const screenTop = screen.availTop ?? 0;
    const edge = window.screenX + window.outerWidth;             // this window's right edge
    const room = screenLeft + screen.availWidth - edge;
    if (room >= 640) {
      // There is room to the right of the list: take all of it, at the list's own height.
      return `popup=yes,left=${edge},top=${window.screenY},width=${room},height=${window.outerHeight}`;
    }
    // Otherwise take the right half of the screen. The list is yours to move to the left half.
    const half = Math.floor(screen.availWidth / 2);
    return `popup=yes,left=${screenLeft + screen.availWidth - half},top=${screenTop},width=${half},height=${screen.availHeight}`;
  }

  // In a browser: load an address in the window kept under `name`, opening it if need be.
  function openBeside(address, name) {
    const fresh = !besides[name] || besides[name].closed;
    const opened = window.open(address, name, fresh ? besideShape() : "");
    if (!opened) {
      say("The browser stopped the window from opening. Allow pop-ups for this page, or hold Ctrl (Cmd on a Mac) as you click to use a tab.");
      return false;
    }
    besides[name] = opened;
    opened.focus();
    return true;
  }

  // In a browser, this page is the only thing that knows what it opened beside itself.
  function nowShowing(row, tab) {
    showing = { row, tab, panels: [tab] };
    sessionStorage.setItem("beside", JSON.stringify(showing));
    markBeside();
  }

  // A pull request on GitHub. `exact` means go to this very address (a link to one comment);
  // without it, a GitHub tab that is already open is shown as it was left.
  function showGitHub(id, address, exact = false) {
    if (inDesktop) showRow(id, "github", exact ? { github: address, exact: "1" } : {});
    else if (openBeside(address, BESIDE)) nowShowing(id, "github");
  }

  // A Claude review, carried on in a terminal.
  function showReview(id, session, address) {
    if (inDesktop) showRow(id, "claude", { session });
    else if (openBeside(address, TERMINAL)) nowShowing(id, "claude");
    setTimeout(checkSessions, 1500);      // by then the terminal has started, and the row can say so
  }

  // Your own notes on a pull request: their panel in the desktop window, a window of their own in a browser.
  function showNotes(id) {
    if (inDesktop) showRow(id, "notes");
    else if (openBeside(`/pr/${encodeURIComponent(id)}/notes`, NOTES)) nowShowing(id, "notes");
  }

  // A pull request's details: their panel in the desktop window, the drawer in a browser.
  function showDetails(id, opener) {
    if (inDesktop) showRow(id, "details");
    else drawDetail(id, opener);
  }

  // The desktop window calls this whenever what it has beside the list changes: the row on show, its
  // panels and the one in front, the rows with panes kept open, the sessions with a terminal, and the
  // review it has for the row.
  window.reviewDocketPanes = (state) => {
    const moved = state.row !== showing.row;
    const panels = state.panels ?? (state.tab ? [state.tab] : []);
    // A terminal coming into view, or going out of it, changes what you have seen of its session.
    const hadClaude = showing.panels.includes("claude");
    const hasClaude = panels.includes("claude");
    const claudeCameOrWent = hadClaude !== hasClaude || (moved && (hadClaude || hasClaude));
    const started = [...state.terminals].sort().join();
    const terminalsChanged = started !== terminals;
    terminals = started;
    withPanes = new Set(state.rows);
    showing = { row: state.row, tab: state.tab, panels };
    markBeside();
    // The window can go to another row unasked, as when one row's details link to the next in its stack.
    const row = moved ? rowOf(state.row) : null;
    if (row && !row.classList.contains("is-cursor")) setCursor(row);
    tellReview(state.review || "");
    // A terminal that has come or gone usually means a session has started or ended in one.
    if (terminalsChanged || claudeCameOrWent) setTimeout(checkSessions, 800);
  };

  // The desktop window passes on word that another of its pages changed something this one may be
  // showing: a pin, a lane, a review started. A tab that is put away catches up when it is next shown.
  window.reviewDocketChanged = async () => {
    if (document.hidden) return;
    await refreshBoard();
    await redrawDetail();
  };

  // The desktop window says a job has just ended on the server, as when it had a pull request fetched again
  // from GitHub after you changed it in the GitHub panel: look now, not at the next check.
  window.reviewDocketJobEnded = () => {
    if (!document.hidden) checkSync();
  };

  // Mark the row that is on show beside the list, by which of its views are on show, and the rows
  // with panes kept open behind it.
  function markBeside() {
    for (const row of document.querySelectorAll(".row")) {
      const on = row.dataset.id === showing.row;
      row.classList.toggle("is-beside", on);
      row.classList.toggle("shows-github", on && showing.panels.includes("github"));
      row.classList.toggle("shows-claude", on && showing.panels.includes("claude"));
      row.classList.toggle("has-pane", withPanes.has(row.dataset.id));
    }
  }

  // Do what a link stands for. Returns false to leave it to the browser.
  function follow(link, id) {
    if ("beside" in link.dataset) {
      showGitHub(id, link.href, link.dataset.beside === "exact");
    } else if (link.dataset.terminal) {
      showReview(id, link.dataset.terminal, link.href);
    } else if ("claude" in link.dataset) {
      // A pull request's Claude tab with no session in it: where any profile, model and effort can be chosen.
      if (inDesktop) showRow(id, "claude");
      else if (openBeside(link.href, TERMINAL)) nowShowing(id, "claude");
    } else {
      // A link to a pull request's details: a row's title, or one of its stack named in another's details.
      const wanted = decodeURIComponent(new URL(link.href).pathname.split("/").pop());
      if (inDesktop) showRow(wanted, link.dataset.tab || (solo ? "details" : ""));
      else if (solo) return false;        // in a browser, one page of details leads to the next like any link
      else drawDetail(wanted, link);
    }
    return true;
  }

  // The lists hung from a row: the ways to start a review, from its Review button, and the lanes to
  // move it to, from its lane marker. One at a time, and away again at a click anywhere else.
  function closeReviewMenus(except = null) {
    for (const menu of document.querySelectorAll(".review-menu[open], .move-menu[open]")) {
      if (menu !== except) menu.removeAttribute("open");
    }
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-close]")) {
      closeDetail();
      return;
    }
    // A click on a Review button or a lane marker opens its own list, which the browser does by itself;
    // every other list goes, and so does this one once a way out of it has been chosen. The selected row
    // stays where it is: starting a review in another row, or moving it to another lane, does not put
    // that row beside the list, so selecting it would mark a row other than the one on show.
    const menu = event.target.closest?.(".review-menu, .move-menu");
    closeReviewMenus(event.target.closest?.(".review-choices a") ? null : menu);
    const link = event.target.closest?.("a[data-beside], a[data-terminal], a[data-claude], a[data-detail]");
    // A modified click keeps its usual meaning: a new tab, a new window, a download.
    if (link && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      const row = link.closest(".row");
      if (row) setCursor(row, false);       // the review you went to is the one you are on
      // A link in a pull request's details belongs to the pull request they describe.
      if (follow(link, row?.dataset.id || openId)) event.preventDefault();
      return;
    }
    if (panel && !solo && !panel.hidden && !panel.contains(event.target) && !event.target.closest?.(".row, dialog")) closeDetail();
  });

  // ------------------------------------------------------- the details

  // `quiet` redraws details that are already up without taking the focus or losing the reader's place.
  async function drawDetail(id, opener, quiet = false) {
    if (!panel) return false;
    const close = solo ? "" : '<button type="button" class="drawer-close" data-close>Close</button>';
    const place = id === openId ? panel.scrollTop : 0;
    try {
      // The fragment is rendered by this app's own server, which escapes everything in it.
      panel.innerHTML = close + (await partial(`/pr/${encodeURIComponent(id)}`));
    } catch (error) {
      panel.innerHTML = close;
      const message = document.createElement("p");
      message.textContent = `Could not load this pull request. ${error.message}`;
      panel.append(message);
    }
    panel.hidden = false;
    openId = id;
    lastOpener = opener || lastOpener;
    panel.scrollTop = place;
    if (!quiet && !solo) panel.focus();
    return true;
  }

  // Redraw the details that are up, quietly: not while you are typing or choosing in a box there.
  async function redrawDetail() {
    if (!openId) return;
    if (panel.contains(document.activeElement) && document.activeElement.matches("select, input, textarea")) return;
    await released();
    if (openId) await drawDetail(openId, null, true);
  }

  // Put the drawer away. Details on a page of their own have nowhere to go.
  function closeDetail() {
    if (!panel || solo || panel.hidden) return;
    panel.hidden = true;
    panel.innerHTML = "";
    openId = null;
    lastOpener?.focus?.();
  }

  // ------------------------------------------------------------- forms

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (form.matches("[data-sync]")) {
      event.preventDefault();
      if (!(await post(form))) return;
      const reading = form.action.endsWith("/read");
      watchSync(true);
      // A page with no status line of its own says it on the button, until the details are redrawn.
      const button = form.querySelector("button");
      if (!syncBox && button) {
        button.disabled = true;
        button.textContent = reading ? "Claude is reading…" : "Syncing…";
      }
      return;
    }
    if (!form.matches("[data-async]")) return;
    event.preventDefault();
    // A form of several buttons, such as the ways to start a review, says which one was pressed.
    const body = new URLSearchParams(new FormData(form, event.submitter));
    const button = event.submitter ?? form.querySelector("button[type=submit]");
    if (button) button.disabled = true;      // opening a session takes a moment; one click is enough
    let done;
    try {
      done = await post(form, body);
    } finally {
      if (button) button.disabled = false;
    }
    if (!done) return;
    form.closest(".move-menu")?.removeAttribute("open");     // moved: the list of lanes has done its work
    if (form.matches("[data-syncs]")) watchSync(true);     // the server started a sync: follow it, and redraw when done
    if (form.dataset.undo) offerUndo(form);
    // A form marked quiet changes nothing the page shows by itself (it opens another app).
    if (!form.matches("[data-quiet]")) {
      await refreshBoard();
      if (openId) await drawDetail(openId);
    }
    checkSessions();
    // The list and a row's details are separate pages in the desktop window. Each hears of the other's changes.
    if (inDesktop) askWindow("changed");
  });

  // Send a form. Says why on the page if the server refuses, and returns whether it went through.
  async function post(form, body = new URLSearchParams(new FormData(form))) {
    let response;
    try {
      response = await fetch(form.action, {
        method: "POST",
        headers: { "X-Requested-With": "fetch", "Content-Type": "application/x-www-form-urlencoded" },
        body,
      });
    } catch {
      say("Could not reach the app. Is it still running?");
      return false;
    }
    if (!response.ok) {
      say((await response.text()).slice(0, 600) || `The server answered ${response.status}.`);
      return false;
    }
    say("");
    return true;
  }

  let noticeTimer = null;

  // Say that something you did has happened, with a way to undo it for a while: the same form, sent with each of
  // its "0"s and "1"s the other way round. Stopping tracking a row by hand takes it off the list at once, so the
  // way back is here.
  function offerUndo(form) {
    if (!notice) return;
    clearTimeout(noticeTimer);
    const undo = document.createElement("button");
    undo.type = "button";
    undo.className = "undo";
    undo.textContent = "Undo";
    undo.addEventListener("click", async () => {
      const back = new URLSearchParams(new FormData(form));
      for (const [name, value] of [...back]) if (value === "0" || value === "1") back.set(name, value === "0" ? "1" : "0");
      say("");
      let response;
      try {
        response = await fetch(form.action, {
          method: "POST",
          headers: { "X-Requested-With": "fetch", "Content-Type": "application/x-www-form-urlencoded" },
          body: back,
        });
      } catch {
        say("Could not reach the app. Is it still running?");
        return;
      }
      if (!response.ok) {
        say((await response.text()).slice(0, 600) || `The server answered ${response.status}.`);
        return;
      }
      watchSync(true);
      await refreshBoard();
      if (inDesktop) askWindow("changed");
    });
    notice.replaceChildren(form.dataset.undo, undo);
    notice.classList.add("is-done");
    notice.hidden = false;
    noticeTimer = setTimeout(() => { notice.hidden = true; }, 12000);
  }

  function say(text) {
    if (mentionsDialog?.open) {
      mentionsError.textContent = text;
      mentionsError.hidden = !text;
      return;
    }
    if (historyDialog?.open) {
      historyError.textContent = text;
      historyError.hidden = !text;
      return;
    }
    if (!notice) return;
    clearTimeout(noticeTimer);
    notice.classList.remove("is-done");
    notice.textContent = text;
    notice.hidden = !text;
    if (text) noticeTimer = setTimeout(() => { notice.hidden = true; }, 12000);
  }

  // ---------------------------------------------------- Claude sessions

  // The board carries a version of the session records, and so do details on a page of their
  // own. When the server's differs, a review started, finished, or changed hands, and what is
  // on the page is redrawn.
  let sessionsMoving = false;
  let sessionsChecked = 0;

  async function checkSessions() {
    const versioned = board ? board.querySelector(".shell") : solo ? panel.querySelector(".detail") : null;
    if (!versioned) return;
    sessionsChecked = Date.now();
    let state;
    try {
      state = await (await fetch("/sessions/status")).json();
    } catch {
      return;
    }
    sessionsMoving = state.moving;
    if (state.version === versioned.dataset.sessions) return;
    await refreshBoard();
    await redrawDetail();
  }

  // Look again every few seconds while anything is in motion, and now and then while nothing is.
  if (board || solo) {
    setInterval(() => {
      if (document.hidden) return;
      if (Date.now() - sessionsChecked >= (sessionsMoving ? 3000 : 15000)) checkSessions();
    }, 1000);
    document.addEventListener("visibilitychange", async () => {
      if (document.hidden) return;
      // A Details tab that was put away may have missed a pin, a snooze, or a move made from the list.
      if (solo) await redrawDetail();
      checkSessions();
    });
    checkSessions();
  }

  // ------------------------------------------------------ Claude usage

  // The meter on the top bar, after Sync now: a dial whose color alone says how close you are to a limit of your
  // Claude plan. Opening it shows the newest figures there are at once, then has Claude Code check, which takes a
  // second or two, and shows those. A spinner at the panel's top right says a check is under way; one that answers
  // at once, as a check made less than a minute before does, shows none. The server lets a check stand for a
  // minute, so opening it again soon after costs nothing. Its color is kept current with the status line, from the
  // same question to the server.
  const usageMenu = document.getElementById("usage");
  const usagePanel = document.getElementById("usage-panel");
  const USAGE_SPIN_AFTER = 150;           // milliseconds: a check that answers sooner never shows the spinner
  let usageAsked = 0;
  let usageBusy = false;

  async function openUsage() {
    const mine = ++usageAsked;
    const spin = setTimeout(() => {
      if (mine === usageAsked) showUsageBusy(true);
    }, USAGE_SPIN_AFTER);
    try {
      try {
        showUsage(await partial("/usage"), mine);
      } catch {
        // The panel keeps what it showed: the figures the page was drawn with.
      }
      if (mine !== usageAsked) return;
      let html;
      try {
        const response = await fetch("/usage/check", { method: "POST", headers: { "X-Requested-With": "fetch" } });
        if (!response.ok) throw new Error(`The server answered ${response.status}.`);
        html = await response.text();
      } catch (error) {
        if (mine === usageAsked) showUsageFailure(error.message);
        return;
      }
      showUsage(html, mine);
    } finally {
      clearTimeout(spin);
      if (mine === usageAsked) showUsageBusy(false);
    }
  }

  function showUsage(html, mine) {
    if (mine !== usageAsked) return;      // the meter was opened again since; that answer is the one to show
    // The panel is rendered by this app's own server, which escapes everything in it.
    usagePanel.innerHTML = html;
    const body = usagePanel.querySelector(".usage-body");
    if (body) showUsageLevel(body.dataset.level, body.dataset.label);
    if (usageBusy) showUsageBusy(true);   // the figures there are, drawn while the check is still under way
  }

  function showUsageBusy(busy) {
    usageBusy = busy;
    usagePanel.querySelector(".usage-body")?.setAttribute("aria-busy", String(busy));
    usagePanel.querySelector(".usage-checking")?.toggleAttribute("hidden", !busy);
  }

  // The check could not reach the server. Said as the server says a check that failed, with when the figures shown
  // are from, since they may be old.
  function showUsageFailure(message) {
    const body = usagePanel.querySelector(".usage-body");
    const foot = usagePanel.querySelector(".usage-foot");
    if (!body || !foot) return;
    let line = foot.querySelector(".usage-error");
    if (!line) {
      line = document.createElement("p");
      line.className = "usage-error";
      line.setAttribute("role", "alert");
      foot.append(line);
    }
    const said = /[.!?]$/.test(message) ? message : `${message}.`;
    line.textContent = `Could not check: ${said}` + (body.dataset.given ? ` These figures are from ${body.dataset.given}.` : "");
  }

  function showUsageLevel(level, label) {
    const meter = usageMenu?.querySelector("summary");
    if (!meter || !level) return;
    meter.dataset.level = level;
    if (label) meter.setAttribute("aria-label", label);
  }

  usageMenu?.addEventListener("toggle", () => {
    if (usageMenu.open) openUsage();
  });

  // Away again at a click anywhere else, as the lists hung from a row are. So is the panel the list's age opens.
  document.addEventListener("click", (event) => {
    if (usageMenu?.open && !usageMenu.contains(event.target)) usageMenu.open = false;
    if (syncMenu?.open && !syncMenu.contains(event.target)) syncMenu.open = false;
  });

  // ---------------------------------------------------- the list's age

  // How old the list is, in a word, on the top bar: "now" under a minute, then "4m", "3h". It is worked out here
  // again as time passes, as the server works it out when it draws the page (synclog.bar), and says more only when
  // something needs you: the list has gone stale, or a sync or a reading failed. While a job runs it says no more
  // than the age: Sync now's arrows turn. It opens a panel with the rest, drawn by the server each time it opens.
  const syncMenu = document.getElementById("sync-details");
  const syncPanel = document.getElementById("sync-panel");
  const syncSaid = document.getElementById("sync-said");
  const AGE_UNITS = [[604800, "w", "week"], [86400, "d", "day"], [3600, "h", "hour"], [60, "m", "minute"]];
  const AGE_EVERY = 15000;          // milliseconds between redraws of the age, so that "now" turns to "1m" on time
  let saidLevel = null;
  let syncAsked = 0;

  // A span of seconds, short and in words, as views.short_age and long_age say it: weeks only from the second.
  function age(seconds) {
    for (const [size, unit, word] of AGE_UNITS) {
      if (seconds >= size * (unit === "w" ? 2 : 1)) {
        const count = Math.floor(seconds / size);
        return { short: `${count}${unit}`, long: `${count} ${word}${count === 1 ? "" : "s"} ago` };
      }
    }
    return { short: "now", long: "just now" };
  }

  // What the bar says, how much it matters, and the same in full: as synclog.bar works it out.
  function describeAge() {
    const box = syncBox.dataset;
    const last = box.last ? Date.parse(box.last) : NaN;
    const seconds = Number.isNaN(last) ? null : Math.max((Date.now() - last) / 1000, 0);
    const since = seconds === null ? null : age(seconds);
    const synced = since ? `Synced ${since.long}` : "Never synced";
    const staleAfter = Number(box.staleAfter) || 0;
    if (box.running === "true") return [since ? since.short : "", "ok", synced];
    if (box.failed === "sync") return ["Sync failed", "failed", "Sync failed"];
    if (!since) return ["Never synced", "ok", synced];
    if (staleAfter && seconds > staleAfter) return [`Last synced ${since.short} ago`, "stale", `Last ${synced.toLowerCase()}`];
    if (box.failed === "read") return ["Reading failed", "read-failed", "Claude could not read"];
    if (box.failed === "budget") return ["Reading stopped", "read-stopped", "Claude has stopped reading for today"];
    return [since.short, "ok", synced];
  }

  function drawAge() {
    if (!syncBox || !syncText) return;
    const [words, level, label] = describeAge();
    syncText.textContent = words;
    syncBox.dataset.level = level;
    const opener = syncMenu?.querySelector("summary");
    if (opener) {
      opener.title = label;
      opener.setAttribute("aria-label", `${label}, details`);
    }
    // A screen reader hears the words as they turn to news, or back, and not the age as it goes up each minute.
    if (syncSaid && level !== saidLevel) {
      if (saidLevel !== null) syncSaid.textContent = level === "ok" ? "" : label;
      saidLevel = level;
    }
  }

  async function loadSyncPanel() {
    const mine = ++syncAsked;
    let html;
    try {
      html = await partial("/sync/details");
    } catch {
      return;       // the panel keeps what it showed
    }
    if (mine !== syncAsked || !syncPanel) return;      // asked again since; that answer is the one to show
    // The panel is rendered by this app's own server, which escapes everything in it.
    syncPanel.innerHTML = html;
  }

  if (syncBox) {
    drawAge();
    setInterval(() => { if (!document.hidden) drawAge(); }, AGE_EVERY);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) drawAge(); });
  }
  syncMenu?.addEventListener("toggle", () => {
    if (syncMenu.open) loadSyncPanel();
  });

  // -------------------------------------------------- sync and reading

  // The server counts finished background jobs (a sync, or Claude reading conversations), and apart
  // from them, the jobs that changed what the pages show. A job that ends is news for the top bar's age.
  // The page is redrawn only for one that changed something, or that you started here. Each redraw
  // throws away the keyboard's place in the list, and a sync every minute mostly finds nothing new.
  let watching = null;
  // The counts this page was drawn at: on the list's top bar, or on details that are a page of their own.
  const counted = syncBox || (solo ? panel.querySelector(".detail") : null);
  let generation = counted ? counted.dataset.generation : null;
  let changes = counted ? counted.dataset.changes : null;
  let askedHere = false;             // a job started from this page: what it did is shown, whatever it was
  // Ages on the page, and lanes that move with time alone (Stalled, a snooze running out), are only as
  // fresh as the last redraw. So after a job, a page drawn longer ago than this is redrawn regardless.
  const REDRAW_AFTER = 10 * 60 * 1000;
  let drawnAt = Date.now();

  async function checkSync() {
    if (generation === null) return;
    let state;
    try {
      state = await (await fetch("/sync/status")).json();
    } catch {
      return;
    }
    const moved = String(state.generation) !== generation;
    if (syncBox) describeSync(state);
    if (syncMenu?.open) loadSyncPanel();      // what it says may have moved on: a job's progress, or its end
    if (state.usage) showUsageLevel(state.usage.level, state.usage.label);
    if (!state.running && watching) {
      clearInterval(watching);
      watching = null;
    }
    if (moved) {
      generation = String(state.generation);
      const changed = String(state.changes) !== changes;
      changes = String(state.changes);
      if (changed || askedHere || Date.now() - drawnAt >= REDRAW_AFTER) {
        drawnAt = Date.now();
        await refreshBoard();
        await redrawDetail();
      }
      if (!state.running) askedHere = false;      // what you asked for here is done, and shown
    }
  }

  // Bring the top bar's age up to date with what the server says of the background work.
  function describeSync(state) {
    syncBox.dataset.running = String(state.running);
    syncBox.dataset.last = state.last_sync || "";
    syncBox.dataset.failed = state.failed || "";
    if (state.stale_after !== undefined) syncBox.dataset.staleAfter = String(state.stale_after);
    drawAge();
  }

  function watchSync(now) {
    if (now) askedHere = true;
    if (now && syncBox) {
      syncBox.dataset.running = "true";
      drawAge();
    }
    if (!watching) watching = setInterval(checkSync, 2000);
  }

  if (generation !== null) {
    if (syncBox?.dataset.running === "true") watchSync(false);
    setInterval(() => { if (!watching && !document.hidden) checkSync(); }, 30000);
  }

  // ---------------------------------------------------------- mentions

  // The list of mentions of you: a dialog over the list, from the @ on the top bar or the "@" key. Its rows are
  // fetched each time it opens, and again whenever the list is redrawn while it is up. Seeing it counts as having
  // seen what is in it: the count on the @ goes, and the server notes when, so that only what is found later is new.
  const mentionsDialog = document.getElementById("mentions");
  const mentionsList = document.getElementById("mentions-list");
  const mentionsError = document.getElementById("mentions-error");
  const mentionsPlace = document.getElementById("mentions-place");
  let mentionsAsked = 0;
  let mentionsOpener = null;
  let showingInList = false;      // the list is closing to show a row: the keyboard goes to the list, not the @

  const mentionOf = (id) => (id ? mentionsList.querySelector(`.mention[data-id="${CSS.escape(id)}"]`) : null);

  // Draw the list's rows afresh. `again` keeps your place in it: the row you were on, and the keyboard there.
  async function loadMentions(again = false) {
    if (!mentionsDialog) return;
    const mine = ++mentionsAsked;
    const was = again ? mentionsList.querySelector(".mention.is-cursor")?.dataset.id : null;
    const focused = again && mentionsList.contains(document.activeElement);
    const place = mentionsList.scrollTop;
    let html;
    try {
      html = await partial("/mentions");
    } catch (error) {
      if (mine === mentionsAsked) mentionsList.textContent = `Could not load the list of mentions. ${error.message}`;
      return;
    }
    if (mine !== mentionsAsked) return;
    // The fragment is rendered by this app's own server, which escapes everything in it.
    mentionsList.innerHTML = html;
    if (again) {
      mentionsList.scrollTop = place;
      mentionCursor(mentionOf(was) || mentionsList.querySelector(".mention"), focused, false);
    }
    if (mentionsDialog.open) markMentionsSeen();
  }

  async function openMentions(opener = null) {
    if (!mentionsDialog || mentionsDialog.open) return;
    mentionsOpener = opener || document.activeElement;
    mentionsError.hidden = true;
    await loadMentions();
    mentionsDialog.showModal();
    mentionsList.scrollTop = 0;
    mentionCursor(mentionsList.querySelector(".mention"));
    markMentionsSeen();
  }

  // Everything the list shows has been seen, up to the newest mention in it: one found after that is still new.
  function markMentionsSeen() {
    const at = mentionsList.querySelector(".mentions-body")?.dataset.latest;
    const button = mentionsPlace?.querySelector("a");
    button?.querySelector(".mentions-count")?.remove();
    button?.setAttribute("aria-label", "Mentions");
    button?.setAttribute("title", "Mentions of you (@)");
    if (!at) return;
    fetch("/mentions/seen", {
      method: "POST",
      headers: { "X-Requested-With": "fetch", "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ at }),
    }).catch(() => {});
  }

  // The @ on the bar, with its count, comes fresh with each redraw of the list, as the masking switch after it does.
  function redrawMentionsButton() {
    const fresh = board.querySelector("template#mentions-fresh");
    if (!fresh) return;
    fresh.remove();
    // While the list is up, what is new in it is being seen: the redraw of the list brings no count.
    if (!mentionsPlace || mentionsDialog?.open || fresh.innerHTML === mentionsPlace.innerHTML) return;
    const focused = mentionsPlace.contains(document.activeElement);
    mentionsPlace.replaceChildren(fresh.content);
    if (focused) mentionsPlace.querySelector("a")?.focus();
  }

  // The row of the list you are on: marked, in view, and with the keyboard on its title.
  function mentionCursor(item, focus = true, scroll = true) {
    mentionsList.querySelector(".mention.is-cursor")?.classList.remove("is-cursor");
    if (!item) return;
    item.classList.add("is-cursor");
    if (scroll) item.scrollIntoView({ block: "nearest" });
    if (focus) item.querySelector(".mention-title[href], a, button")?.focus();
  }

  function mentionKeys(event) {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key !== "j" && event.key !== "k") return;
    event.preventDefault();
    const all = [...mentionsList.querySelectorAll(".mention")];
    const index = all.findIndex((item) => item.classList.contains("is-cursor"));
    mentionCursor(all[Math.min(Math.max(index + (event.key === "j" ? 1 : -1), 0), all.length - 1)]);
  }

  // Close a dialog over the list (mentions, or History) and show a pull request in the list: selected, in view, and
  // opened, as a click on its title opens it (beside the list in the desktop window, with the panel you were last in
  // at the front; the drawer in a browser). A search or a filter that hides it is cleared (the grouping stays), and
  // the lane, group or fold it is in is opened.
  async function showInList(id, dialog = mentionsDialog) {
    showingInList = true;
    dialog.close();
    let row = rowOf(id);
    if (!row) {
      const address = new URL(location.href);
      const group = address.searchParams.get("group");
      address.search = group ? new URLSearchParams({ group }).toString() : "";
      history.replaceState(null, "", address);
      if (search) search.value = "";
      await refreshBoard();
      row = rowOf(id);
    }
    if (!row) {
      say("That pull request is not on your list any more.");
      return;
    }
    for (let details = row.closest("details"); details; details = details.parentElement?.closest("details")) {
      details.open = true;
    }
    setCursor(row, false);
    row.scrollIntoView({ block: "center" });      // in the middle, where the eye goes, not at an edge
    row.classList.remove("is-found");
    void row.offsetWidth;             // so that the light comes on again for a row found twice
    row.classList.add("is-found");
    const title = row.querySelector("a.title");
    if (title) follow(title, id);
  }

  // An issue or pull request that is not on your list, or one of its comments: in your usual browser from the
  // desktop window, and in the window kept for GitHub from a browser, as the rows' GitHub links are.
  function openOutside(href) {
    const address = new URL(href, location.href).href;
    if (inDesktop) askWindow("browser", { url: address });
    else openBeside(address, BESIDE);
  }

  if (mentionsDialog) {
    mentionsDialog.addEventListener("click", (event) => {
      // A click on the dimmed page around the list puts it away.
      const box = mentionsDialog.getBoundingClientRect();
      if (event.target === mentionsDialog && (event.clientY < box.top || event.clientY > box.bottom
          || event.clientX < box.left || event.clientX > box.right)) {
        mentionsDialog.close();
        return;
      }
      const link = event.target.closest?.("a[data-show-in-list], a[data-comment], a[data-out]");
      if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const id = link.closest(".mention")?.dataset.id;
      mentionCursor(link.closest(".mention"), false, false);
      if ("showInList" in link.dataset) {
        showInList(id);
      } else if ("comment" in link.dataset) {
        // A comment on a pull request on your list: its GitHub panel, at that comment. The list stays up.
        setCursor(rowOf(id), false);
        showGitHub(id, new URL(link.href, location.href).href, true);
      } else {
        openOutside(link.href);
      }
    });
    mentionsList.addEventListener("focusin", (event) => {
      const item = event.target.closest?.(".mention");
      if (item && !item.classList.contains("is-cursor")) mentionCursor(item, false, false);
    });
    mentionsDialog.addEventListener("close", () => {
      // Showing a row hands the keyboard to the list. Otherwise it goes back to whatever opened this.
      if (showingInList) document.activeElement?.blur?.();
      else mentionsOpener?.focus?.();
      showingInList = false;
      mentionsOpener = null;
      say("");
    });
  }

  document.addEventListener("click", (event) => {
    const opener = event.target.closest?.("a[data-mentions]");
    if (!opener || !mentionsDialog || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openMentions(opener);
  });

  // ----------------------------------------------------------- history

  // History: what happened to your pull requests, one day at a time. A dialog over the list, from the clock on the top
  // bar or the "h" key. It opens on today, showing everything, and is fetched each time it opens, and again whenever
  // the list is redrawn while it is up: what redrew the list has just been looked at. The arrows, and the left and
  // right keys, go to the days before and after; a count shows only what it counts. Both are links, followed here.
  // The search box over it narrows the day on show as you type, and stays as you go from day to day.
  const historyDialog = document.getElementById("history");
  const historyList = document.getElementById("history-list");
  const historyError = document.getElementById("history-error");
  const historySearch = document.getElementById("history-q");
  let historySearchTimer = null;
  let historyAsked = 0;
  let historyOpener = null;
  let historyAddress = "/history";       // the day shown, and what of it: today and everything until you choose

  const historyItems = () => [...historyList.querySelectorAll(".history-pr")];

  // Draw History afresh. `again` keeps your place: how far down it is scrolled, the pull request you were on (by
  // its place), the keyboard there, and the moves you opened out between a pull request's first and last of the day.
  // Opened afresh, or on another day, they are all folded again.
  async function loadHistory(again = false) {
    if (!historyDialog) return;
    const mine = ++historyAsked;
    const was = again ? historyItems().findIndex((item) => item.classList.contains("is-cursor")) : -1;
    const focused = again && historyList.contains(document.activeElement);
    const place = historyList.scrollTop;
    let html;
    try {
      const target = new URL(historyAddress, location.href);
      const words = historySearch?.value.trim() || "";
      if (words) target.searchParams.set("q", words);
      else target.searchParams.delete("q");
      html = await partial(target.href);
    } catch (error) {
      if (mine === historyAsked) historyList.textContent = `Could not load History. ${error.message}`;
      return;
    }
    if (mine !== historyAsked) return;
    const opened = new Set([...historyList.querySelectorAll("details[data-moves][open]")].map((d) => d.dataset.moves));
    // The fragment is rendered by this app's own server, which escapes everything in it.
    historyList.innerHTML = html;
    if (again) {
      for (const details of historyList.querySelectorAll("details[data-moves]")) {
        details.open = opened.has(details.dataset.moves);
      }
      historyList.scrollTop = place;
      const items = historyItems();
      historyCursor(items[Math.min(Math.max(was, 0), items.length - 1)], focused, false);
    }
  }

  async function openHistory(opener = null) {
    if (!historyDialog || historyDialog.open) return;
    historyOpener = opener || document.activeElement;
    historyError.hidden = true;
    historyAddress = "/history";
    if (historySearch) historySearch.value = "";
    await loadHistory();
    historyDialog.showModal();
    historyList.scrollTop = 0;
    historyCursor(historyItems()[0]);
  }

  // The pull request in History you are on: marked, in view, and with the keyboard on its title.
  function historyCursor(item, focus = true, scroll = true) {
    historyList.querySelector(".history-pr.is-cursor")?.classList.remove("is-cursor");
    if (!item) return;
    item.classList.add("is-cursor");
    if (scroll) item.scrollIntoView({ block: "nearest" });
    if (focus) item.querySelector(".history-title[href]")?.focus();
  }

  // Show another day, or only part of one: whatever a link at the head of the day says. The keyboard stays on the
  // arrow or count it was on, where the day has it; else it goes to the first pull request.
  async function goHistory(link) {
    const target = new URL(link.href, location.href);
    const key = link.dataset.historyGo;
    historyAddress = target.pathname + target.search;
    await loadHistory();
    historyList.scrollTop = 0;
    const first = historyItems()[0];
    historyCursor(first, false, false);
    const same = historyList.querySelector(`a[data-history-go="${CSS.escape(key)}"]`);
    if (same) same.focus();
    else first?.querySelector(".history-title[href]")?.focus();
  }

  // Show only what matches the search box, on the day on show, with the keyboard left in the box.
  async function searchHistory() {
    clearTimeout(historySearchTimer);
    await loadHistory();
    historyList.scrollTop = 0;
    historyCursor(historyItems()[0], false, false);
  }

  function historyKeys(event) {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.target.closest?.("input, textarea")) {
      // Keys typed in the search box are words. Down goes from it to the first pull request it found.
      if (event.target === historySearch && event.key === "ArrowDown" && historyItems().length) {
        event.preventDefault();
        historyCursor(historyItems()[0]);
      }
      return;
    }
    if (event.key === "/" && historySearch) {
      event.preventDefault();
      historySearch.focus();
      historySearch.select();
      return;
    }
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      const step = historyList.querySelector(`a[data-history-go="${event.key === "ArrowLeft" ? "earlier" : "later"}"]`);
      if (!step) return;
      event.preventDefault();
      goHistory(step);
      return;
    }
    if (event.key !== "j" && event.key !== "k") return;
    event.preventDefault();
    const all = historyItems();
    const index = all.findIndex((item) => item.classList.contains("is-cursor"));
    historyCursor(all[Math.min(Math.max(index + (event.key === "j" ? 1 : -1), 0), all.length - 1)]);
  }

  if (historySearch) {
    historySearch.addEventListener("input", () => {
      clearTimeout(historySearchTimer);
      historySearchTimer = setTimeout(searchHistory, 80);
    });
    historySearch.form.addEventListener("submit", (event) => {
      event.preventDefault();
      searchHistory();
    });
  }

  if (historyDialog) {
    historyDialog.addEventListener("click", (event) => {
      // A click on the dimmed page around it puts it away.
      const box = historyDialog.getBoundingClientRect();
      if (event.target === historyDialog && (event.clientY < box.top || event.clientY > box.bottom
          || event.clientX < box.left || event.clientX > box.right)) {
        historyDialog.close();
        return;
      }
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const go = event.target.closest?.("a[data-history-go]");
      if (go) {
        event.preventDefault();
        goHistory(go);
        return;
      }
      const link = event.target.closest?.("a[data-show-in-list], a[data-out]");
      if (!link) return;
      event.preventDefault();
      const item = link.closest(".history-pr");
      historyCursor(item, false, false);
      // On your list: shown there. Merged, closed, or no longer tracked: on GitHub.
      if ("showInList" in link.dataset) showInList(item.dataset.id, historyDialog);
      else openOutside(link.href);
    });
    historyList.addEventListener("focusin", (event) => {
      const item = event.target.closest?.(".history-pr");
      if (item && !item.classList.contains("is-cursor")) historyCursor(item, false, false);
    });
    historyDialog.addEventListener("close", () => {
      // Showing a row hands the keyboard to the list. Otherwise it goes back to whatever opened this.
      if (showingInList) document.activeElement?.blur?.();
      else historyOpener?.focus?.();
      showingInList = false;
      historyOpener = null;
      say("");
    });
  }

  document.addEventListener("click", (event) => {
    const opener = event.target.closest?.("a[data-history]");
    if (!opener || !historyDialog || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openHistory(opener);
  });

  // ---------------------------------------------------------- keyboard

  // The rows that can be seen: not those inside a lane, group or fold that is closed.
  function rows() {
    return [...document.querySelectorAll(".row")].filter((row) => !row.closest("details:not([open])"));
  }

  function setCursor(row, scroll = true) {
    document.querySelector(".row.is-cursor")?.classList.remove("is-cursor");
    if (!row) return;
    row.classList.add("is-cursor");
    if (scroll) row.scrollIntoView({ block: "nearest" });
  }

  // The list of keys, shown on "?". It is a <dialog>, so Esc and its own button close it unaided.
  const keys = document.getElementById("keys");

  function showKeys() {
    if (!keys || keys.open) return;
    keys.querySelector("[data-desktop]")?.toggleAttribute("hidden", !inDesktop);
    keys.showModal();
  }

  document.addEventListener("click", (event) => {
    const opener = event.target.closest?.("[data-keys]");
    if (opener) {
      opener.blur();        // or closing the list would hand the focus back to a button, where the keys are off
      showKeys();
    } else if (event.target === keys) {
      keys.close();         // a click on the dimmed page around it
    }
  });

  document.addEventListener("keydown", (event) => {
    if (keys?.open) return;       // while the list of keys is up, the keys in it do nothing
    if (mentionsDialog?.open) {
      mentionKeys(event);
      return;
    }
    if (historyDialog?.open) {
      historyKeys(event);
      return;
    }
    if (event.key === "Escape") {
      if (usageMenu?.open) {
        usageMenu.open = false;
        usageMenu.querySelector("summary").focus();      // the keyboard goes back to the meter
        return;
      }
      if (syncMenu?.open) {
        syncMenu.open = false;
        syncMenu.querySelector("summary").focus();       // and to the list's age
        return;
      }
      const from = document.activeElement?.closest?.(".review-menu[open], .move-menu[open]");
      closeReviewMenus();
      from?.querySelector("summary")?.focus();      // the keyboard goes back to what opened the list
      closeDetail();
      return;
    }
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.target.closest?.("input, select, textarea, button")) return;
    if (event.key === "?") {
      event.preventDefault();
      showKeys();
      return;
    }
    if (event.key === "@" && mentionsDialog) {
      event.preventDefault();
      openMentions();
      return;
    }
    if (event.key === "h" && historyDialog) {
      event.preventDefault();
      openHistory();
      return;
    }
    const all = rows();
    const current = document.querySelector(".row.is-cursor");
    const index = all.indexOf(current);
    if (event.key === "j" || event.key === "k") {
      event.preventDefault();
      const next = all[Math.min(Math.max(index + (event.key === "j" ? 1 : -1), 0), all.length - 1)];
      setCursor(next);
      // A drawer that is open follows the cursor. Tabs beside the list do not: each is a page to
      // load and to keep, so a row is only shown there when it is asked for.
      if (openId && next && !solo) drawDetail(next.dataset.id);
    } else if ((event.key === "Enter" || event.key === "o") && current) {
      event.preventDefault();
      current.querySelector("a.title")?.click();      // as a click on its title: the tab it was last on
    } else if (event.key === "g" && current?.dataset.url) {
      showGitHub(current.dataset.id, new URL(current.dataset.url, location.href).href);
    } else if (event.key === "d" && current) {
      showDetails(current.dataset.id, current.querySelector("a.title"));
    } else if (event.key === "n" && current) {
      event.preventDefault();      // or the n would be typed into the notes, which take the keyboard as they open
      showNotes(current.dataset.id);
    } else if (event.key === "p" && current) {
      current.querySelector("form[data-async] button.pin")?.click();
    } else if (event.key === "s" && current) {
      // Snooze the row, or wake it if it is snoozed: the one button every row has for both.
      current.querySelector("form[data-async] button.snooze")?.click();
    } else if (event.key === "c" && current) {
      // Show the row's Claude panel. In the desktop window, with the session it showed you last, or with
      // none to show, the ways to start one or connect a session you have. In a browser, the row's review in
      // its terminal, or with none, the ways to start one.
      const control = current.querySelector(".claude:not(.claude-start)");
      const menu = current.querySelector(".review-menu");
      if (inDesktop) {
        event.preventDefault();
        showRow(current.dataset.id, "claude");
        setTimeout(checkSessions, 1500);      // by then its terminal has started, and the row can say so
      } else if (control) {
        control.click();
      } else if (menu) {
        event.preventDefault();
        closeReviewMenus(menu);
        menu.setAttribute("open", "");
        menu.querySelector(".choice")?.focus();      // Enter starts the usual review; Tab goes on to the others
      } else {
        showDetails(current.dataset.id, current.querySelector("a.title"));
      }
    } else if (event.key === "m" && current) {
      // Move the row to another lane: its lane marker's list, with the keyboard in it. Tab goes down it.
      const menu = current.querySelector(".move-menu");
      if (menu) {
        event.preventDefault();
        closeReviewMenus(menu);
        menu.setAttribute("open", "");
        menu.querySelector("button.choice")?.focus();
      }
    } else if (event.key === "/") {
      event.preventDefault();
      document.getElementById("q")?.focus();
    }
  });

  restoreGroups();
  markBeside();
})();
