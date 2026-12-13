// A pull request's Claude panel lists the pull request's sessions, to switch from one to another, and offers to
// start a review or connect a session you have. A session that is on other pull requests too is flagged, with a
// way to go to each. This makes those choices work, keeps the list current, and tells the app which session the
// panel has in front of you, so that it shows that one again when you come back.
//
// In the desktop window the panel is a pane the window owns: a choice asks the window, by "going" to an address
// it answers itself, and the window shows the session in the pane for it. In a browser a choice is a link, and
// the page goes there.
(() => {
  "use strict";

  let picker = document.getElementById("picker");
  if (!picker) return;
  const pr = picker.dataset.pr;
  const inDesktop = window.reviewDocketDesktop === true;
  const FETCH = { "X-Requested-With": "fetch" };
  const EVERY = 10000;       // how often, in milliseconds, the list asks again while it is shut and on show

  const current = () => picker.dataset.session || "";

  function askWindow(what, details) {
    location.assign(`/shell/${what}?${new URLSearchParams(details)}`);
  }

  // Tell the app the panel has this session in front of you. If it showed another last, the list and the window
  // hear of it: the row's Claude tab is now this one.
  async function noteUsed() {
    const session = current();
    if (!session || document.hidden) return;
    let answer;
    try {
      const response = await fetch(`/pr/${encodeURIComponent(pr)}/used`, {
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
    for (const menu of picker.querySelectorAll("details[open]")) if (menu !== except) menu.open = false;
  }

  // Draw the list again from what the app says now. One that is open is left as it is, unless it has just
  // opened: then it is brought up to date, and stays open.
  let asking = false;
  async function refresh(opening = null) {
    if (asking || document.hidden) return;
    if (!opening && picker.querySelector("details[open]")) return;
    asking = true;
    let html;
    try {
      const response = await fetch(`/pr/${encodeURIComponent(pr)}/claude/picker?${new URLSearchParams({ session: current() })}`, {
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
    const fresh = holder.content.getElementById("picker");
    const shut = picker.cloneNode(true);
    for (const menu of shut.querySelectorAll("details[open]")) menu.removeAttribute("open");
    if (!fresh || fresh.outerHTML === shut.outerHTML) return;          // nothing new: nothing moves
    const open = [...picker.querySelectorAll("details[open]")].map((menu) => menu.className);
    const focused = document.activeElement?.closest?.("details")?.className;
    picker.replaceWith(fresh);
    picker = fresh;
    for (const name of open) {
      const menu = picker.querySelector(`details.${CSS.escape(name)}`);
      if (menu) menu.open = true;
    }
    if (focused) picker.querySelector(`details.${CSS.escape(focused)} > summary`)?.focus();
  }

  document.addEventListener("click", (event) => {
    if (!picker.contains(event.target)) {
      closeMenus();                       // a click anywhere else puts the lists away
      return;
    }
    const summary = event.target.closest("summary");
    if (summary) {
      const menu = summary.parentElement;
      closeMenus(menu);
      if (!menu.open) setTimeout(() => refresh(menu), 0);     // up to date as it opens
      return;
    }
    const link = event.target.closest("a[data-pick], a[data-pick-new]");
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) return;
    closeMenus();
    if (link.dataset.pick) {
      const where = link.dataset.pickPr || pr;
      if (link.dataset.pick === current() && where === pr) {
        event.preventDefault();          // already in front
        return;
      }
      if (inDesktop) {
        event.preventDefault();
        askWindow("row", { id: where, tab: "claude", session: link.dataset.pick });
      }
      return;                             // in a browser, this window goes to it
    }
    if (inDesktop) {
      event.preventDefault();
      askWindow("row", { id: pr, tab: "claude", start: link.dataset.pickNew });
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const menu = event.target.closest?.("#picker details[open]");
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
