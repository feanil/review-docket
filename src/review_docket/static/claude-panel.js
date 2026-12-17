// A pull request's Claude panel: the page that draws one of its sessions in a terminal, and the page a pull request
// with no session has. Both can start a review or a blank session, or connect one of your Claude Code sessions, and
// then show that session in the panel. The terminal's page does it in dialogs, opened from the list of the pull
// request's sessions in its bar; that list is for switching between them, too. The page with no session has the
// blank session's dialog, and the rest on the page itself. A session that is on other pull requests is flagged in
// the list, with a way to go to each. This makes all of that work, keeps the list current, and tells the app which
// session the panel has in front of you, to show again when you come back.
//
// In the desktop window the panel is a pane the window owns: showing a session asks the window, by "going" to an
// address it answers itself, and the window shows the session in the pane for it. In a browser, the page goes there.
(() => {
  "use strict";

  const inDesktop = window.reviewDocketDesktop === true;
  const FETCH = { "X-Requested-With": "fetch" };
  const EVERY = 10000;       // how often, in milliseconds, the list of sessions asks again while it is shut and on show
  const prId = document.body.dataset.pr || document.getElementById("claude-start")?.dataset.id || "";
  if (!prId) return;

  function askWindow(what, details) {
    location.assign(`/shell/${what}?${new URLSearchParams(details)}`);
  }

  // Show a session in the panel of a pull request whose session it is: this one, unless another is named.
  function showSession(session, pr = prId) {
    if (inDesktop) askWindow("row", { id: pr, tab: "claude", session });
    else location.assign(`/session/${encodeURIComponent(session)}/terminal?${new URLSearchParams({ pr })}`);
  }

  // Say why something could not be done: on the dialog or menu it was asked from, or else in the page's notice.
  function say(text, near) {
    const line = near?.closest?.("dialog, .session-menu")?.querySelector(".dialog-error, .menu-error") || document.getElementById("notice");
    if (!line) return;
    line.textContent = text;
    line.hidden = !text;
  }

  // Send a form's worth, and return the answer if the server took it. Says why if it did not.
  async function ask(action, body, near) {
    let response;
    try {
      response = await fetch(action, {
        method: "POST",
        headers: { ...FETCH, Accept: "application/json", "Content-Type": "application/x-www-form-urlencoded" },
        body,
      });
    } catch {
      say("Could not reach the app. Is it still running?", near);
      return null;
    }
    if (!response.ok) {
      say((await response.text()).slice(0, 600) || `The server answered ${response.status}.`, near);
      return null;
    }
    say("", near);
    return response;
  }

  // Send a form's worth that starts or connects a session, and return the session.
  async function send(action, body, near) {
    const response = await ask(action, body, near);
    return response ? (await response.json()).session || null : null;
  }

  // ------------------------------------------------- starting a review or a blank session

  // A review's model and effort are chosen only for Other, which needs both. With a profile they are put away,
  // and not sent: the profile says them.
  function showOther(form) {
    const other = form.querySelector('select[name="profile"]')?.value === "";
    for (const part of form.querySelectorAll("[data-other]")) {
      part.hidden = !other;
      for (const field of part.querySelectorAll("select")) field.disabled = !other;
    }
  }
  document.addEventListener("change", (event) => {
    const form = event.target.closest?.("form[data-start]");
    if (form && event.target.name === "profile") showOther(form);
  });
  for (const form of document.querySelectorAll("form[data-start]")) showOther(form);     // as a page brought back left it

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("form[data-start]")) return;
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    if (button) button.disabled = true;           // getting the code ready takes a moment; one click is enough
    const session = await send(form.action, new URLSearchParams(new FormData(form)), form);
    if (button) button.disabled = false;
    if (!session) return;
    form.closest("dialog")?.close();
    showSession(session);
  });

  // ------------------------------------------------------- connecting a session you have

  const list = document.getElementById("local-sessions");
  if (list) {
    const empty = document.getElementById("local-empty");
    const finder = document.getElementById("q");
    const dialog = list.closest("dialog");          // on the terminal's page; the page with no session has it open
    let listed = null;
    let localAsked = 0;
    let finding = null;

    list.addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-connect]");
      if (!button) return;
      button.disabled = true;
      const session = await send(`/pr/${encodeURIComponent(prId)}/connect`, new URLSearchParams({ session: button.dataset.connect }), list);
      button.disabled = false;
      if (!session) return;
      dialog?.close();
      showSession(session);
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
    // With words in the search box, only the sessions that have all of them, from all of yours. A list
    // in a dialog that is shut waits until it is opened.
    async function refreshLocal() {
      if (document.hidden || (dialog && !dialog.open)) return;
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
      event.preventDefault();                   // the first Esc empties the box; the next one shuts a dialog
      finder.value = "";
      refreshLocal();
    });
    dialog?.addEventListener("opened", refreshLocal);
    refreshLocal();
    setInterval(refreshLocal, 4000);
    document.addEventListener("visibilitychange", refreshLocal);
  }

  // ------------------------------------------------------------------- the dialogs

  // Open one of the panel's dialogs, with nothing left in it from the last time but what you chose.
  function openDialog(id) {
    const dialog = document.getElementById(id);
    if (!dialog || dialog.open) return;
    say("", dialog.querySelector(".dialog-error"));
    dialog.showModal();
    dialog.dispatchEvent(new Event("opened"));
  }

  // A button that opens one: in the list of the pull request's sessions, or on the page a pull request with none has.
  // And Cancel, beside the button that starts a review or a session, which shuts the dialog it is in.
  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("button[data-open-dialog]");
    if (button) openDialog(button.dataset.openDialog);
    event.target.closest?.("button[data-close-dialog]")?.closest("dialog")?.close();
  });

  // A dialog shut without starting anything gives the keyboard back to the terminal, on the page that has one.
  for (const dialog of document.querySelectorAll("dialog.dialog")) {
    dialog.addEventListener("close", () => document.querySelector(".xterm-helper-textarea")?.focus());
  }

  // ------------------------------------------------------ the list of the pull request's sessions

  // The parts of the bar that change as the sessions do: the list of them, and what the one on show has cost,
  // with its menu. Each is drawn again, alone, from what the app says.
  const PARTS = ["picker", "session-extras"];
  let picker = document.getElementById("picker");
  if (!picker) return;
  const current = () => picker.dataset.session || "";
  const inBar = (target) => PARTS.some((id) => document.getElementById(id)?.contains(target));
  const menus = () => PARTS.flatMap((id) => [...(document.getElementById(id)?.querySelectorAll("details") || [])]);

  // Tell the app the panel has this session in front of you. If it showed another last, the list and the window
  // hear of it: the row's Claude tab is now this one.
  async function noteUsed() {
    const session = current();
    if (!session || document.hidden) return;
    let answer;
    try {
      const response = await fetch(`/pr/${encodeURIComponent(prId)}/used`, {
        method: "POST",
        headers: { ...FETCH, "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ session }),
      });
      if (!response.ok) return;          // no longer one of the pull request's sessions: nothing to remember
      answer = await response.json();
    } catch {
      return;
    }
    if (answer.changed && inDesktop) askWindow("changed", {});
  }

  function closeMenus(except = null) {
    for (const menu of menus()) if (menu.open && menu !== except) menu.open = false;
  }

  // Draw the parts of the bar again from what the app says now. A part with a menu open is left as it is,
  // unless that menu has just opened: then it is brought up to date, and stays open.
  let asking = false;
  async function refresh(opening = null) {
    if (asking || document.hidden) return;
    if (!opening && menus().some((menu) => menu.open)) return;
    asking = true;
    let html;
    try {
      const response = await fetch(`/pr/${encodeURIComponent(prId)}/claude/picker?${new URLSearchParams({ session: current() })}`, {
        headers: FETCH,
      });
      if (!response.ok) return;
      html = await response.text();
    } catch {
      return;
    } finally {
      asking = false;
    }
    const holder = document.createElement("template");
    holder.innerHTML = html;
    for (const id of PARTS) {
      const part = document.getElementById(id);
      const fresh = holder.content.getElementById(id);
      if (!part || !fresh) continue;
      const shut = part.cloneNode(true);
      for (const menu of shut.querySelectorAll("details[open]")) menu.removeAttribute("open");
      if (fresh.outerHTML === shut.outerHTML) continue;              // nothing new: nothing moves
      const open = [...part.querySelectorAll("details[open]")].map((menu) => menu.className);
      const focused = part.contains(document.activeElement) ? document.activeElement.closest("details")?.className : null;
      part.replaceWith(fresh);
      for (const name of open) {
        const menu = fresh.querySelector(`details.${CSS.escape(name)}`);
        if (menu) menu.open = true;
      }
      if (focused) fresh.querySelector(`details.${CSS.escape(focused)} > summary`)?.focus();
    }
    picker = document.getElementById("picker");
  }

  // Post the review the session on show drafted, as a pending review. Its menu stays open, and says how it went.
  async function postDraft(button) {
    const menu = button.closest("details");
    button.disabled = true;
    const done = await ask(`/session/${encodeURIComponent(button.dataset.post)}/post`, new URLSearchParams(), button);
    button.disabled = false;
    if (done) await refresh(menu);
  }

  // Set the session on show back to Idle: you know it is not stuck. If that cannot be done, its menu opens to say why.
  async function clearStuck(button) {
    const menu = button.parentElement.querySelector(".session-menu");
    button.disabled = true;
    const done = await ask(`/session/${encodeURIComponent(button.dataset.clear)}/clear`, new URLSearchParams(), menu);
    button.disabled = false;
    if (done) await refresh();
    else if (menu) menu.open = true;
  }

  // Take the session on show off this pull request's list. The panel goes on to the session the pull request's
  // tab shows now, or to the page that starts one, if it has none left.
  async function removeHere(button) {
    button.disabled = true;
    const done = await ask(`/session/${encodeURIComponent(button.dataset.remove)}/remove`, new URLSearchParams({ pr: prId }), button);
    button.disabled = false;
    if (!done) return;
    closeMenus();
    let next = "";
    try {
      next = (await (await fetch(`/pr/${encodeURIComponent(prId)}/status`)).json()).review || "";
    } catch {
      // Not known: the page that starts one is as good a place as any.
    }
    if (next) showSession(next);
    else if (inDesktop) askWindow("row", { id: prId, tab: "claude", session: "" });
    else location.assign(`/pr/${encodeURIComponent(prId)}/claude`);
  }

  document.addEventListener("click", (event) => {
    if (!inBar(event.target)) {
      closeMenus();                       // a click anywhere else puts the menus away
      return;
    }
    const summary = event.target.closest("summary");
    if (summary) {
      const menu = summary.parentElement;
      closeMenus(menu);
      if (!menu.open) setTimeout(() => refresh(menu), 0);     // up to date as it opens
      return;
    }
    const button = event.target.closest("button");
    if (button?.dataset.openDialog) {
      closeMenus();                       // the dialog it opens is opened above, as any is
      return;
    }
    if (button?.dataset.post) {
      postDraft(button);
      return;
    }
    if (button?.dataset.remove) {
      removeHere(button);
      return;
    }
    if (button?.dataset.clear) {
      closeMenus();
      clearStuck(button);
      return;
    }
    if (button) {
      closeMenus();                       // Move to desktop app, End session: the terminal's page does them
      return;
    }
    const link = event.target.closest("a[data-pick]");
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
    closeMenus();
    const where = link.dataset.pickPr || prId;
    if (link.dataset.pick === current() && where === prId) {
      event.preventDefault();            // already in front
      return;
    }
    if (inDesktop) {
      event.preventDefault();
      showSession(link.dataset.pick, where);
    }                                     // in a browser, this window goes to it
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const menu = event.target.closest?.("#picker details[open], #session-extras details[open]");
    if (!menu) return;
    event.preventDefault();
    menu.open = false;
    menu.querySelector("summary")?.focus();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      closeMenus();
      return;
    }
    noteUsed();
    refresh();
  });
  setInterval(refresh, EVERY);
  noteUsed();
})();
