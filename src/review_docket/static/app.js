// Progressive enhancement only: every link and form on the page works without this file.
(() => {
  "use strict";

  const board = document.getElementById("board");
  const drawer = document.getElementById("drawer");
  const syncBox = document.getElementById("sync");
  const syncText = document.getElementById("sync-text");
  const notice = document.getElementById("notice");
  let openId = null;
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
    board.innerHTML = html;
    restoreGroups();
    markBeside();
    if (cursor) setCursor(document.querySelector(`.row[data-id="${CSS.escape(cursor)}"]`), false);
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

  // ------------------------------------------- GitHub, beside the list

  // GitHub does not allow its pages inside another page, so it cannot be a pane of this one.
  //
  // In the desktop window it does not have to be: the window shows GitHub in panes of its
  // own beside this page, one for each pull request, and each keeps its place while another
  // is on show. This page only has to say which pull request is wanted. It does that by
  // "going" to an address the window answers itself, so the page never actually leaves.
  //
  // In a browser the nearest thing is one window of its own, placed to the right of this
  // one and reused for every pull request. It is found again by name, which only works while
  // it still knows this page opened it; that is why it is opened without "noopener". These
  // links lead only to github.com: the server refuses to link anywhere else.
  //
  // A Claude session's terminal is shown the same way: a pane in the desktop window, and in
  // a browser a second window of its own, so that GitHub and Claude can both be up.
  const inDesktop = window.reviewDocketDesktop === true;
  const BESIDE = "review-docket-github";
  const TERMINAL = "review-docket-claude";
  const besides = {};             // the windows this page has opened in a browser, by name
  let withPanes = new Set();      // what has a pane kept open, in the desktop window
  const claudeKey = (session) => `claude:${session}`;      // a terminal's pane, as against a pull request's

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

  // Show a pull request on GitHub, or a session's terminal. `exact` means go to this very address
  // (a link to one comment); without it, a pane that is already open is shown as it was left.
  function openBeside(address, id, exact = false, name = BESIDE) {
    if (inDesktop) {
      const ask = new URLSearchParams({ to: address, id: id || "", exact: exact ? "1" : "" });
      location.assign(`/shell/show?${ask}`);     // the window answers this and tells us what is open
      return;
    }
    const fresh = !besides[name] || besides[name].closed;
    const opened = window.open(address, name, fresh ? besideShape() : "");
    if (!opened) {
      say("The browser stopped the window from opening. Allow pop-ups for this page, or hold Ctrl (Cmd on a Mac) as you click to use a tab.");
      return;
    }
    besides[name] = opened;
    opened.focus();
    if (id) sessionStorage.setItem("beside", id);
    markBeside();
  }

  // The desktop window calls this whenever its panes change: which one is on show, and which exist.
  window.reviewDocketPanes = (showing, open) => {
    const terminals = (keys) => [...keys].filter((key) => key.startsWith("claude:")).sort().join();
    const terminalsChanged = terminals(open) !== terminals(withPanes);
    withPanes = new Set(open);
    if (showing) sessionStorage.setItem("beside", showing);
    else sessionStorage.removeItem("beside");
    markBeside();
    // A terminal pane that has come or gone usually means a terminal has started or ended.
    if (terminalsChanged) setTimeout(checkSessions, 600);
  };

  // Mark the row that is showing beside the list, on GitHub or in a terminal, and those with a
  // GitHub pane waiting.
  function markBeside() {
    const showing = sessionStorage.getItem("beside");
    for (const row of document.querySelectorAll(".row")) {
      const session = row.querySelector("a[data-terminal]")?.dataset.terminal;
      const onGitHub = row.dataset.id === showing;
      const onClaude = Boolean(session) && claudeKey(session) === showing;
      row.classList.toggle("is-beside", onGitHub || onClaude);
      row.classList.toggle("shows-github", onGitHub);
      row.classList.toggle("shows-claude", onClaude);
      row.classList.toggle("has-pane", withPanes.has(row.dataset.id));
    }
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest?.("a[data-beside], a[data-terminal]");
    // A modified click keeps its usual meaning: a new tab, a new window, a download.
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const row = link.closest(".row");
    if (row) setCursor(row, false);       // the review you went to is the one you are on
    if (link.dataset.terminal) {
      openBeside(link.href, claudeKey(link.dataset.terminal), false, TERMINAL);
      setTimeout(checkSessions, 1500);    // by then the terminal has started, and the row can say so
      return;
    }
    openBeside(link.href, row?.dataset.id || (drawer?.contains(link) ? openId : null), link.dataset.beside === "exact");
  });

  // ------------------------------------------------------------ drawer

  // `quiet` redraws a drawer that is already open without taking the focus or losing the reader's place.
  async function openDrawer(id, opener, quiet = false) {
    if (!drawer) return false;
    const close = '<button type="button" class="drawer-close" data-close>Close</button>';
    const place = id === openId ? drawer.scrollTop : 0;
    try {
      // The fragment is rendered by this app's own server, which escapes everything in it.
      drawer.innerHTML = close + (await partial(`/pr/${encodeURIComponent(id)}`));
    } catch (error) {
      drawer.innerHTML = close;
      const message = document.createElement("p");
      message.textContent = `Could not load this pull request. ${error.message}`;
      drawer.append(message);
    }
    drawer.hidden = false;
    openId = id;
    lastOpener = opener || lastOpener;
    drawer.scrollTop = place;
    if (!quiet) drawer.focus();
    return true;
  }

  function closeDrawer() {
    if (!drawer || drawer.hidden) return;
    drawer.hidden = true;
    drawer.innerHTML = "";
    openId = null;
    lastOpener?.focus?.();
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-close]")) {
      closeDrawer();
      return;
    }
    const link = event.target.closest("a[data-detail]");
    if (link && drawer && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
      event.preventDefault();
      const id = decodeURIComponent(new URL(link.href).pathname.split("/").pop());
      setCursor(link.closest(".row"), false);
      openDrawer(id, link);
      return;
    }
    if (drawer && !drawer.hidden && !drawer.contains(event.target) && !event.target.closest(".row")) closeDrawer();
  });

  // ------------------------------------------------------------- forms

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (form.matches("[data-sync]")) {
      event.preventDefault();
      if (await post(form)) watchSync(true, form.action.endsWith("/read") ? "Claude is reading…" : undefined);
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
    // A form marked quiet changes nothing the page shows by itself (it opens another app).
    if (form.matches("[data-quiet]")) {
      checkSessions();
      return;
    }
    await refreshBoard();
    if (openId) await openDrawer(openId);
    checkSessions();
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

  // The board carries a version of the session records. When the server's differs,
  // a review started, finished, or changed hands, and the board is redrawn.
  let sessionsMoving = false;
  let sessionsChecked = 0;
  const drawn = new WeakMap();      // what each session list last showed, to skip redraws that change nothing

  async function checkSessions() {
    const shell = board?.querySelector(".shell");
    if (!shell) return;
    sessionsChecked = Date.now();
    let state;
    try {
      state = await (await fetch("/sessions/status")).json();
    } catch {
      return;
    }
    sessionsMoving = state.moving;
    if (state.version !== shell.dataset.sessions) {
      await refreshBoard();
      if (!openId) return;
      // Someone choosing a profile or model in the drawer keeps their form; only the list beside it is redrawn.
      const choosing = drawer.contains(document.activeElement) && document.activeElement.matches("select, input, textarea");
      if (choosing) {
        await refreshSessionList(true);
      } else {
        await released();
        if (openId) await openDrawer(openId, null, true);
      }
    }
  }

  // The drawer's list of sessions is redrawn alone, so that a form being filled in beside it is left be.
  async function refreshSessionList(force) {
    const list = drawer?.querySelector("#session-list");
    if (!list || drawer.hidden) return;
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

  if (board) {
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
    document.addEventListener("visibilitychange", () => { if (!document.hidden) checkSessions(); });
    checkSessions();
  }

  // -------------------------------------------------- sync and reading

  // The server counts finished background jobs (a sync, or Claude reading conversations).
  // When the count moves, something on the board may have changed, so it is redrawn.
  let watching = null;
  let generation = syncBox ? syncBox.dataset.generation : null;
  const phasesSeen = new Set();      // what has run since the status line last settled

  async function checkSync() {
    if (!syncBox) return;
    let state;
    try {
      state = await (await fetch("/sync/status")).json();
    } catch {
      return;
    }
    const moved = String(state.generation) !== generation;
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
    if (!state.running && watching) {
      clearInterval(watching);
      watching = null;
    }
    if (moved) {
      generation = String(state.generation);
      syncBox.dataset.last = state.last_sync || "";
      await refreshBoard();
      if (openId) await openDrawer(openId, null, true);
    }
  }

  function watchSync(now, words = "Syncing with GitHub…") {
    if (now) {
      syncBox.dataset.running = "true";
      syncText.textContent = words;
      phasesSeen.add(words.startsWith("Claude") ? "read" : "sync");
    }
    if (!watching) watching = setInterval(checkSync, 2000);
  }

  if (syncBox) {
    if (syncBox.dataset.running === "true") watchSync(false);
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
      closeDrawer();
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
      if (openId && next) openDrawer(next.dataset.id);
    } else if ((event.key === "Enter" || event.key === "o") && current) {
      event.preventDefault();
      openDrawer(current.dataset.id, current.querySelector("a[data-detail]"));
    } else if (event.key === "g" && current?.dataset.url) {
      openBeside(new URL(current.dataset.url, location.href).href, current.dataset.id);
    } else if (event.key === "p" && current) {
      current.querySelector("form[data-async] button.pin")?.click();
    } else if (event.key === "s" && current) {
      // Snooze a row in Your turn, or wake a snoozed one. Rows elsewhere have no such button.
      current.querySelector("form[data-async] button.snooze")?.click();
    } else if (event.key === "c" && current) {
      // Show the row's Claude session in its terminal. With none yet, show the panel where one is started.
      const control = current.querySelector(".claude:not(.claude-start)");
      if (control) control.click();
      else openDrawer(current.dataset.id, current.querySelector("a[data-detail]"));
    } else if (event.key === "/") {
      event.preventDefault();
      document.getElementById("q")?.focus();
    }
  });

  restoreGroups();
  markBeside();
})();
