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

  // ------------------------------------------------- Markdown, in color

  // The box's own text is see-through. Behind it is the same text drawn again, with Markdown's parts in color.
  // Only colors and lines that take no room tell them apart (see app.css): anything that changed how wide a
  // character is would put the colored words out of step with where you type. The copy is built of text
  // nodes, never markup, so nothing typed can become part of the page.
  const field = document.getElementById("notes-field");
  const paint = document.getElementById("notes-paint");
  // The parts of a line, outside code blocks, in the order they are looked for where two could start at once.
  const INLINE = new RegExp([
    /(?<code>`[^`\n]+`)/,
    /(?<link>\[[^\]\n]+\]\([^)\s]+\))/,
    /(?<url>\bhttps?:\/\/[^\s<>()]*[^\s<>().,;:!?'"])/,
    /(?<strong>\*\*[^*\n]+\*\*|(?<![\w_])__[^_\n]+__(?![\w_]))/,
    /(?<strike>~~[^~\n]+~~)/,
    /(?<em>(?<![\w*])\*[^*\s](?:[^*\n]*[^*\s])?\*(?![\w*])|(?<![\w_])_[^_\s](?:[^_\n]*[^_\s])?_(?![\w_]))/,
    // @someone or @org/team, and #123 or owner/repo#123: who and what a review is about.
    /(?<ref>(?<![\w@#/.-])(?:@[A-Za-z0-9][A-Za-z0-9-]*(?:\/[A-Za-z0-9._-]+)?|(?:[\w.-]+\/[\w.-]+)?#\d+\b))/,
  ].map((part) => part.source).join("|"), "g");
  const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
  const HEADING = /^( {0,3}#{1,6})((?:[ \t].*)?)$/;
  const RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
  const QUOTE = /^((?:[ \t]*>[ \t]?)+)(.*)$/;
  const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)(?:(\[[ xX]\])(?=[ \t]|$))?(.*)$/;

  function span(kind, ...parts) {
    const made = document.createElement("span");
    made.className = kind;
    made.append(...parts.filter((part) => part !== ""));
    return made;
  }

  // A line's words, with each part found in them in its color.
  function words(text) {
    const parts = [];
    let at = 0;
    for (const found of text.matchAll(INLINE)) {
      parts.push(text.slice(at, found.index), part(found));
      at = found.index + found[0].length;
    }
    parts.push(text.slice(at));
    return parts.filter((piece) => piece !== "");
  }

  function part(found) {
    const [whole] = found;
    const { code, link, url, strong, strike, em } = found.groups;
    if (code || url) return span(code ? "md-code" : "md-url", whole);
    if (link) {
      const [, label, target] = whole.match(/^\[(.*)\]\((.*)\)$/);
      return span("md-link", span("md-mark", "["), label, span("md-mark", "]("), span("md-url", target), span("md-mark", ")"));
    }
    const edge = strong || strike ? 2 : em ? 1 : 0;
    if (!edge) return span("md-ref", whole);
    const kind = strong ? "md-strong" : strike ? "md-strike" : "md-em";
    return span(kind, span("md-mark", whole.slice(0, edge)), whole.slice(edge, -edge), span("md-mark", whole.slice(-edge)));
  }

  // The whole of the notes, line by line, as the copy behind the box.
  function painted(text) {
    const drawn = document.createDocumentFragment();
    let fence = null;          // the run of backticks or tildes that opened the code block we are in
    text.split("\n").forEach((line, index) => {
      if (index) drawn.append("\n");
      const marks = line.match(FENCE);
      if (fence) {
        drawn.append(span("md-block", line));
        if (marks && marks[1][0] === fence[0] && marks[1].length >= fence.length && !marks[2].trim()) fence = null;
        return;
      }
      if (marks && !(marks[1][0] === "`" && marks[2].includes("`"))) {
        fence = marks[1];
        drawn.append(span("md-block", line));
        return;
      }
      const heading = line.match(HEADING);
      if (heading) {
        drawn.append(span("md-mark", heading[1]), span("md-heading", heading[2]));
        return;
      }
      if (RULE.test(line)) {
        drawn.append(span("md-mark", line));
        return;
      }
      const quote = line.match(QUOTE);
      if (quote) {
        drawn.append(span("md-mark", quote[1]), span("md-quote", ...words(quote[2])));
        return;
      }
      const item = line.match(ITEM);
      if (item) {
        const [, indent, bullet, gap, box, rest] = item;
        drawn.append(indent, span("md-mark", bullet), gap);
        if (box) drawn.append(span(/x/i.test(box) ? "md-done" : "md-mark", box));
        drawn.append(...words(rest));
        return;
      }
      drawn.append(...words(line));
    });
    return drawn;
  }

  // Draw the copy now. A last line break needs something after it, or the copy is a line shorter than the box.
  function paintNow() {
    const text = box.value;
    paint.replaceChildren(painted(text.endsWith("\n") ? `${text} ` : text));
    follow();
  }

  // Draw it before the next frame: typing faster than that draws it once.
  let paintQueued = false;
  function repaint() {
    if (paintQueued) return;
    paintQueued = true;
    requestAnimationFrame(() => {
      paintQueued = false;
      paintNow();
    });
  }

  function follow() {
    paint.scrollTop = box.scrollTop;
    paint.scrollLeft = box.scrollLeft;
  }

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
    paintNow();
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
    repaint();
    if (stuck) return;
    show("Saving…");
    soon();
  });
  box.addEventListener("scroll", follow);
  new ResizeObserver(follow).observe(box);       // a narrower box wraps both alike, but can scroll it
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

  // Ready to write in, at the end, where new notes usually go, with the copy drawn behind it.
  paintNow();
  field.classList.add("is-painted");
  box.focus({ preventScroll: true });
  box.setSelectionRange(box.value.length, box.value.length);
  box.scrollTop = box.scrollHeight;
  follow();
})();
