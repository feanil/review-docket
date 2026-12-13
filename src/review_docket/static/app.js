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
    // A list that is open, of ways to start a review or of lanes to move to, stays open if its row still has one.
    const open = document.querySelector(".review-menu[open], .move-menu[open]");
    const choosing = open?.closest(".row")?.dataset.id;
    const kind = open?.classList.contains("move-menu") ? ".move-menu" : ".review-menu";
    board.innerHTML = html;
    redrawMask();
    if (choosing) rowOf(choosing)?.querySelector(kind)?.setAttribute("open", "");
    restoreGroups();
    markBeside();
    tellReview();
    if (cursor) setCursor(rowOf(cursor), false);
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
  // browser, whenever that differs from how the page draws it (the fold of long-quiet rows
  // starts closed; everything else starts open).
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
  // In a browser the details are a drawer over the list, and the nearest thing to the other two is
  // a window each, placed to the right of this one and reused for every pull request. A window is
  // found again by name, which only works while it still knows this page opened it; that is why it
  // is opened without "noopener". These links lead only to github.com and to this app: the server
  // refuses to link anywhere else.
  const BESIDE = "review-docket-github";
  const TERMINAL = "review-docket-claude";
  const besides = {};             // the windows this page has opened in a browser, by name
  // The row on show beside the list, the view of it in front, and every view of it on show: in the
  // desktop window, its panels side by side; in a browser, the one window this page opened for it.
  let showing = { row: null, tab: null, panels: [] };
  let withPanes = new Set();      // the rows with panes kept open, in the desktop window
  let terminals = "";             // the sessions with a terminal open there
  const told = {};                // the review this page last told the window each row has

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

  // Show a pull request beside the list in the desktop window: with the panel named turned on and in
  // front, or with none named as it was last shown. A page that can see the row says which review it
  // has as it asks.
  function showRow(id, tab = "", more = {}) {
    const row = rowOf(id);
    if (row) told[id] = reviewOf(row);
    askWindow("row", { id, tab, ...(row ? { session: told[id] } : {}), ...more });
  }

  // Tell the window which review the row on show has, when that is news to it: its Claude panel comes
  // and goes with this. `known` is what the window has just said it believes.
  function tellReview(known) {
    const row = inDesktop ? rowOf(showing.row) : null;
    if (!row) return;
    const session = reviewOf(row);
    const news = session !== (known === undefined ? told[showing.row] : known);
    told[showing.row] = session;
    if (news) askWindow("tabs", { id: showing.row, session });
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
    // every other list goes, and so does this one once a way out of it has been chosen.
    const menu = event.target.closest?.(".review-menu, .move-menu");
    closeReviewMenus(event.target.closest?.(".review-choices a") ? null : menu);
    if (menu) setCursor(menu.closest(".row"), false);
    const link = event.target.closest?.("a[data-beside], a[data-terminal], a[data-detail]");
    // A modified click keeps its usual meaning: a new tab, a new window, a download.
    if (link && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      const row = link.closest(".row");
      if (row) setCursor(row, false);       // the review you went to is the one you are on
      // A link in a pull request's details belongs to the pull request they describe.
      if (follow(link, row?.dataset.id || openId)) event.preventDefault();
      return;
    }
    if (panel && !solo && !panel.hidden && !panel.contains(event.target) && !event.target.closest?.(".row")) closeDetail();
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

  // Redraw the details that are up, quietly. Someone choosing a profile or model there keeps their
  // form; only the list of sessions beside it is redrawn.
  async function redrawDetail() {
    if (!openId) return;
    const choosing = panel.contains(document.activeElement) && document.activeElement.matches("select, input, textarea");
    if (choosing) {
      await refreshSessionList(true);
      return;
    }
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
      watchSync(true, reading ? "Claude is reading…" : undefined);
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
    const button = form.querySelector("button[type=submit]");
    if (button) button.disabled = true;      // opening a session takes a moment; one click is enough
    let done;
    try {
      done = await post(form);
    } finally {
      if (button) button.disabled = false;
    }
    if (!done) return;
    form.closest(".move-menu")?.removeAttribute("open");     // moved: the list of lanes has done its work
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
  async function post(form) {
    let response;
    try {
      response = await fetch(form.action, {
        method: "POST",
        headers: { "X-Requested-With": "fetch", "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams(new FormData(form)),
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

  function say(text) {
    if (!notice) return;
    clearTimeout(noticeTimer);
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
  const drawn = new WeakMap();      // what each session list last showed, to skip redraws that change nothing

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

  // The details' list of sessions is redrawn alone, so that a form being filled in beside it is left be.
  async function refreshSessionList(force) {
    const list = panel?.querySelector("#session-list");
    if (!list || panel.hidden) return;
    if (!force && !list.querySelector('[data-live="true"]')) return;
    let html;
    try {
      html = await partial(`/pr/${encodeURIComponent(list.dataset.pr)}/sessions`);
    } catch {
      return;      // the next pass will try again
    }
    await released();
    if (list.isConnected && html !== drawn.get(list)) {
      list.innerHTML = html;
      drawn.set(list, html);
    }
  }

  if (board || solo) {
    let listDrawn = 0;
    setInterval(() => {
      if (document.hidden) return;
      const now = Date.now();
      if (now - listDrawn >= 3000) {
        listDrawn = now;
        refreshSessionList(false);
      }
      if (now - sessionsChecked >= (sessionsMoving ? 3000 : 15000)) checkSessions();
    }, 1000);
    document.addEventListener("visibilitychange", async () => {
      if (document.hidden) return;
      // A Details tab that was put away may have missed a pin, a snooze, or a move made from the list.
      if (solo) await redrawDetail();
      checkSessions();
    });
    checkSessions();
  }

  // -------------------------------------------------- sync and reading

  // The server counts finished background jobs (a sync, or Claude reading conversations).
  // When the count moves, something on the board may have changed, so it is redrawn.
  let watching = null;
  // The count this page was drawn at: on the list's status line, or on details that are a page of their own.
  const counted = syncBox || (solo ? panel.querySelector(".detail") : null);
  let generation = counted ? counted.dataset.generation : null;
  const phasesSeen = new Set();      // what has run since the status line last settled

  async function checkSync() {
    if (generation === null) return;
    let state;
    try {
      state = await (await fetch("/sync/status")).json();
    } catch {
      return;
    }
    const moved = String(state.generation) !== generation;
    if (syncBox) describeSync(state, moved);
    if (!state.running && watching) {
      clearInterval(watching);
      watching = null;
    }
    if (moved) {
      generation = String(state.generation);
      if (syncBox) syncBox.dataset.last = state.last_sync || "";
      await refreshBoard();
      await redrawDetail();
    }
  }

  // Say on the list's status line what the background work is doing, or has just done.
  function describeSync(state, moved) {
    syncBox.dataset.running = String(state.running);
    if (state.running) phasesSeen.add(state.phase);
    if (state.running && state.phase === "read") {
      syncText.textContent = `Claude is reading${state.progress ? ` ${state.progress}` : ""}…`;
    } else if (state.running) {
      syncText.textContent = "Syncing with GitHub…";
    } else if (state.error) {
      syncText.textContent = `Sync failed: ${state.error}`;
    } else if (state.read_error) {
      syncText.textContent = `Synced, but Claude could not read: ${state.read_error}`;
    } else if (moved || watching) {
      const synced = phasesSeen.has("sync") || !phasesSeen.has("read");
      syncText.textContent = synced && phasesSeen.has("read") ? "Synced and read just now" : synced ? "Synced just now" : "Read just now";
      phasesSeen.clear();
    }
  }

  function watchSync(now, words = "Syncing with GitHub…") {
    if (now && syncBox) {
      syncBox.dataset.running = "true";
      syncText.textContent = words;
      phasesSeen.add(words.startsWith("Claude") ? "read" : "sync");
    }
    if (!watching) watching = setInterval(checkSync, 2000);
  }

  if (generation !== null) {
    if (syncBox?.dataset.running === "true") watchSync(false);
    setInterval(() => { if (!watching && !document.hidden) checkSync(); }, 30000);
  }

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
    if (event.key === "Escape") {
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

  // --------------------------------------- a Claude panel with no review

  // A pull request's Claude panel, while it has no review to show, offers to start one or to connect
  // one of your Claude Code sessions. Either way it then has the window show that session in its
  // place. In a browser, the session's terminal takes this page's place.
  const claudeStart = document.getElementById("claude-start");
  if (claudeStart) {
    const prId = claudeStart.dataset.id;
    const list = document.getElementById("local-sessions");
    const empty = document.getElementById("local-empty");
    const finder = document.getElementById("q");
    let listed = null;
    let localAsked = 0;
    let finding = null;

    const showSession = (session) => {
      if (inDesktop) askWindow("row", { id: prId, tab: "claude", session });
      else location.assign(`/session/${encodeURIComponent(session)}/terminal?${new URLSearchParams({ pr: prId })}`);
    };

    // The panel's list of sessions asks for this page at one of its two parts, #start or #connect: starting a
    // review, or connecting a session. The keyboard goes there.
    function focusAsked() {
      const part = { "#start": "start-review", "#connect": "connect-session" }[location.hash];
      if (!part) return;
      document.getElementById(part)?.scrollIntoView({ block: "start" });
      if (part === "connect-session") finder?.focus();
      else document.querySelector("#start-review select, #start-review button")?.focus();
    }
    window.addEventListener("hashchange", focusAsked);

    // Send a form's worth, and return the session the server answers with. Says why on the page if it refuses.
    async function send(action, body) {
      let response;
      try {
        response = await fetch(action, {
          method: "POST",
          headers: { "X-Requested-With": "fetch", Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded" },
          body,
        });
      } catch {
        say("Could not reach the app. Is it still running?");
        return null;
      }
      if (!response.ok) {
        say((await response.text()).slice(0, 600) || `The server answered ${response.status}.`);
        return null;
      }
      say("");
      return (await response.json()).session || null;
    }

    document.addEventListener("submit", async (event) => {
      const form = event.target;
      if (!form.matches("[data-start]")) return;
      event.preventDefault();
      const button = form.querySelector("button[type=submit]");
      if (button) button.disabled = true;           // getting the code ready takes a moment; one click is enough
      const session = await send(form.action, new URLSearchParams(new FormData(form)));
      if (button) button.disabled = false;
      if (session) showSession(session);
    });

    list.addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-connect]");
      if (!button) return;
      button.disabled = true;
      const session = await send(`/pr/${encodeURIComponent(prId)}/connect`, new URLSearchParams({ session: button.dataset.connect }));
      button.disabled = false;
      if (session) showSession(session);
    });

    // One session of yours, as a line of the list. Everything in it is set as text.
    function localItem(found) {
      const item = document.createElement("li");
      item.className = "local-session";
      item.classList.toggle("on-branch", found.on_branch);
      const what = document.createElement("div");
      const title = document.createElement("p");
      title.className = "local-title";
      title.textContent = found.hidden ? "Hidden while sensitive pull requests are masked" : found.title || "Nothing asked in it yet";
      const where = document.createElement("p");
      where.className = "fine";
      where.textContent = [found.folder, found.branch && `on ${found.branch}`, `last worked in ${found.active} ago`].filter(Boolean).join(" · ");
      what.append(title, where);
      const notes = [
        found.here && "Already one of this pull request's sessions.",
        found.on_branch && "On this pull request's branch.",
        found.elsewhere && `Already one of ${found.elsewhere}'s sessions.`,
      ].filter(Boolean);
      if (notes.length) {
        const note = document.createElement("p");
        note.className = "fine local-note";
        note.textContent = notes.join(" ");
        what.append(note);
      }
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.connect = found.id;
      button.textContent = found.here ? "Show" : "Connect";
      button.title = found.here ? "Carry it on in this panel." : "Make it one of this pull request's sessions, and carry it on in this panel.";
      item.append(what, button);
      return item;
    }

    // Keep the list as it is on this machine: a session you start or work in elsewhere comes to the top.
    // With words in the search box, only the sessions that have all of them, from all of yours.
    async function refreshLocal() {
      if (document.hidden) return;
      const words = finder ? finder.value.trim() : "";
      const mine = ++localAsked;
      let answer;
      try {
        answer = await (await fetch(`/claude/sessions?${new URLSearchParams({ pr: prId, q: words })}`)).json();
      } catch {
        return;      // the next look will try again
      }
      if (mine !== localAsked) return;          // asked again since, as you typed: that answer is the one to show
      const text = JSON.stringify([words, answer.sessions]);
      if (text === listed) return;
      listed = text;
      const focused = document.activeElement?.closest?.("[data-connect]")?.dataset.connect;
      list.replaceChildren(...answer.sessions.map(localItem));
      empty.textContent = words ? `No session of yours has “${words}” in its name, folder, branch or ID.` : "No Claude Code sessions on this machine yet.";
      empty.hidden = answer.sessions.length > 0;
      if (focused) list.querySelector(`[data-connect="${CSS.escape(focused)}"]`)?.focus();
    }
    finder?.addEventListener("input", () => {
      clearTimeout(finding);
      finding = setTimeout(refreshLocal, 150);  // a moment after the last key, not at every one
    });
    finder?.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !finder.value) return;
      event.preventDefault();
      finder.value = "";
      refreshLocal();
    });
    refreshLocal();
    focusAsked();
    setInterval(refreshLocal, 4000);
    document.addEventListener("visibilitychange", refreshLocal);
  }

  restoreGroups();
  markBeside();
})();
