// A pull request's Notes tab: your own notes on it, saved a moment after you stop typing (see notes.py).
(() => {
  "use strict";

  const page = document.getElementById("notes");
  const box = document.getElementById("notes-text");
  if (!page || !box) return;           // a sensitive pull request's, while masked: nothing to show
  const state = document.getElementById("notes-state");
  const changed = document.getElementById("notes-changed");
  const address = `/pr/${encodeURIComponent(page.dataset.id)}/notes`;
  const QUIET = 700;        // milliseconds without typing before what is typed is saved
  const RETRY = 5000;       // and before a save that failed is tried again
  // Which page a save comes from. A save sent before the answer to this page's last one came back names the
  // version before it, and the server lets it through for this page alone.
  const writer = crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;

  let version = page.dataset.version ?? "";   // what the file holds, as the server names it; "" for no file
  let saved = box.value;                      // and what that is, as far as this page knows
  let timer = null;
  let saving = null;        // the save under way, if one is
  let sequence = 0;         // each save is numbered, so that an answer to an older one, come late, is passed over
  let answered = 0;
  let stuck = false;        // the file changed somewhere else: nothing more is saved until you choose what to keep
  let theirs = "";          // the version it changed to

  const unsaved = () => box.value !== saved;
  const fields = (text, number) => new URLSearchParams({ text, base: version, writer, sequence: number });

  function show(words, bad = false) {
    state.textContent = words;
    state.classList.toggle("is-bad", bad);
  }

  function soon(wait = QUIET) {
    clearTimeout(timer);
    timer = setTimeout(save, wait);
  }

  // Save what is in the box, if the file holds anything else. One save at a time, except as the page goes out of
  // sight, when it may not get another chance: typing that comes in while one is under way is saved after it.
  async function save({ leaving = false } = {}) {
    clearTimeout(timer);
    timer = null;
    if (stuck || !unsaved()) return;
    if (saving && !leaving) {
      await saving;
      return save();
    }
    show("Saving…");
    const sending = send(box.value, ++sequence, leaving);
    if (!leaving) saving = sending;
    try {
      await sending;
    } finally {
      if (saving === sending) saving = null;
    }
    if (unsaved() && !stuck && !timer) soon();
  }

  async function send(text, number, leaving) {
    try {
      const response = await fetch(address, {
        method: "POST",
        headers: { Accept: "application/json", "X-Requested-With": "fetch" },
        body: fields(text, number),
        keepalive: leaving,     // a page that goes away still gets it there
      });
      if (number < answered) return;           // a later save has been answered already
      if (response.status === 409) {
        answered = number;
        changedElsewhere((await response.json()).version);
        return;
      }
      if (!response.ok) throw new Error((await response.text()) || `The server answered ${response.status}.`);
      const answer = await response.json();
      answered = number;
      took(text, answer.version);
    } catch (error) {
      if (number < answered) return;
      show(`Not saved: ${error.message}`, true);
      if (!timer) soon(RETRY);
    }
  }

  function took(text, now) {
    version = now;
    saved = text;
    if (!stuck) show(unsaved() ? "Saving…" : "Saved");
  }

  // The desktop window has every Notes page save before it closes one, or itself. It waits for the answer, so
  // this one save waits for its own.
  window.reviewDocketFlush = () => {
    clearTimeout(timer);
    timer = null;
    if (stuck || !unsaved()) return true;
    const text = box.value;
    const number = ++sequence;
    const request = new XMLHttpRequest();
    try {
      request.open("POST", address, false);
      request.setRequestHeader("Accept", "application/json");
      request.send(fields(text, number));
      if (request.status !== 200) return false;
      answered = number;
      took(text, JSON.parse(request.responseText).version);
      return true;
    } catch {
      return false;
    }
  };

  // ------------------------------------------- changed somewhere else

  function changedElsewhere(now) {
    stuck = true;
    theirs = now;
    clearTimeout(timer);
    timer = null;
    changed.hidden = false;
    show("Not saved", true);
  }

  function settle(words) {
    stuck = false;
    changed.hidden = true;
    show(words);
    box.focus();
  }

  async function load() {
    const response = await fetch(address, { headers: { Accept: "application/json", "X-Requested-With": "fetch" } });
    if (!response.ok) throw new Error((await response.text()) || `The server answered ${response.status}.`);
    const answer = await response.json();
    if (answer.hidden) {
      location.reload();          // masked since this page was drawn: it is drawn again without them
      return null;
    }
    return answer;
  }

  // Put what the file holds now in the box, with the caret and the scroll where they were, as near as can be.
  function take(fresh) {
    const [start, end, top] = [box.selectionStart, box.selectionEnd, box.scrollTop];
    box.value = fresh.text;
    saved = fresh.text;
    version = fresh.version;
    box.setSelectionRange(Math.min(start, box.value.length), Math.min(end, box.value.length));
    box.scrollTop = top;
  }

  document.getElementById("notes-keep").addEventListener("click", () => {
    version = theirs;             // written over what the file holds now
    settle("Saving…");
    save();
  });

  document.getElementById("notes-load").addEventListener("click", async () => {
    let copied = true;
    try {
      await navigator.clipboard.writeText(box.value);
    } catch {
      copied = false;
    }
    if (!copied && !confirm("Your version could not be put on the clipboard. Load the saved notes anyway, and lose what you typed?")) return;
    try {
      const fresh = await load();
      if (!fresh) return;
      take(fresh);
      settle(copied ? "Loaded. Your version is on the clipboard" : "Loaded");
    } catch (error) {
      show(`Could not load them: ${error.message}`, true);
    }
  });

  // What is on show is what the file holds, unless you have typed since: then the next save says if it changed.
  async function lookAgain() {
    if (stuck || saving || unsaved()) return;
    try {
      const fresh = await load();
      if (fresh && fresh.version !== version && !stuck && !saving && !unsaved()) {
        take(fresh);
        show("Saved");
      }
    } catch {
      // The next look will do.
    }
  }

  // ------------------------------------------------------------ events

  box.addEventListener("input", () => {
    if (stuck) return;
    show("Saving…");
    soon();
  });
  box.addEventListener("blur", () => save());
  box.addEventListener("focus", lookAgain);
  box.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "s") {
      event.preventDefault();      // not the browser's own Save Page
      save();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) save({ leaving: true });
    else lookAgain();
  });
  window.addEventListener("pagehide", () => save({ leaving: true }));
  window.addEventListener("beforeunload", (event) => {
    if (stuck && unsaved()) event.preventDefault();      // what you typed was not saved: the browser asks first
  });

  // Ready to write in, at the end, where new notes usually go.
  box.focus({ preventScroll: true });
  box.setSelectionRange(box.value.length, box.value.length);
  box.scrollTop = box.scrollHeight;
})();
