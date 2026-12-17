// A Claude session in a terminal: this page draws what Claude Code prints and sends back what you type.
//
// Claude Code itself runs on the server, on a terminal of its own that outlives this page.
// Reloading the page, or coming back to it, joins the same process and is sent what it printed.
//
// While a review's first pass is still running, there is no terminal yet: Claude Code works on its
// own. The page shows what it does as it does it, and becomes the terminal once the pass is over.
(() => {
  "use strict";

  const body = document.body;
  const session = body.dataset.session;
  const screenBox = document.getElementById("terminal");
  const stateLine = document.getElementById("term-state");
  const over = document.getElementById("term-over");
  const overTitle = document.getElementById("term-over-title");
  const overText = document.getElementById("term-over-text");
  // In the desktop window this page is a pull request's Claude tab, and asks the window for things
  // by "going" to an address the window answers itself. In a browser it is a tab or window.
  const inDesktop = window.reviewDocketDesktop === true;
  // A tab cannot be closed in the desktop window: a session that ends there leaves this page saying so,
  // with the ways to carry it on, and no button to close it.
  if (inDesktop) over.querySelector("[data-leave]")?.remove();

  // Colours for the sixteen named colours a terminal has. Claude Code picks most of its own
  // colours exactly; these are for the rest, and for whatever else runs in here.
  const PALETTES = {
    dark: {
      black: "#1d232b", red: "#f0877e", green: "#62c792", yellow: "#e0b458",
      blue: "#7fb0f5", magenta: "#c79bf2", cyan: "#5fc8d4", white: "#cdd5df",
      brightBlack: "#6b7888", brightRed: "#ffa198", brightGreen: "#86e0b0", brightYellow: "#f2cf7e",
      brightBlue: "#a6c8ff", brightMagenta: "#dcbcff", brightCyan: "#8ee0ea", brightWhite: "#f4f7fa",
    },
    light: {
      black: "#17202b", red: "#b4322a", green: "#17794a", yellow: "#8a5a00",
      blue: "#2456b8", magenta: "#8a3ab0", cyan: "#0d6f7c", white: "#8d98a5",
      brightBlack: "#5b6877", brightRed: "#d1453b", brightGreen: "#1f9960", brightYellow: "#a87100",
      brightBlue: "#3a6fd6", brightMagenta: "#a352cc", brightCyan: "#1a8a99", brightWhite: "#ffffff",
    },
  };
  const style = getComputedStyle(body);
  const shade = (name) => style.getPropertyValue(name).trim();
  // Dark or light: the desktop's, for a terminal that follows it, or the setting's. The page's own colors,
  // in app.css, follow the same.
  const desktopDark = matchMedia("(prefers-color-scheme: dark)");
  const follows = body.classList.contains("term-auto");
  const isDark = () => (follows ? desktopDark.matches : body.classList.contains("term-dark"));
  const colors = () => ({
    ...PALETTES[isDark() ? "dark" : "light"],
    background: shade("--term-bg"),
    foreground: shade("--term-fg"),
    cursor: shade("--term-fg"),
    cursorAccent: shade("--term-bg"),
    selectionBackground: shade("--term-select"),
  });

  const term = new Terminal({
    fontFamily: shade("--term-font") || "monospace",
    fontSize: 14,
    lineHeight: 1.2,
    cursorBlink: true,
    scrollback: 20000,
    macOptionIsMeta: true,
    theme: colors(),
    linkHandler: { activate: (_event, address) => follow(address) },
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  // The terminal is put on the page the first time it is shown. One put there while the first
  // pass has the page, out of sight, would take its measurements from nothing.
  let opened = false;
  function openTerminal() {
    if (opened) return;
    opened = true;
    term.open(screenBox);
  }

  // ---------------------------------------------------------------- size

  // Fit the terminal to the room it has. A pane that is not on show can report no room at
  // all; fitting to that would have Claude redraw everything two columns wide.
  function fitToRoom() {
    if (!opened || document.hidden || screenBox.clientWidth < 120 || screenBox.clientHeight < 60) return;
    fit.fit();
  }

  let fitting = null;
  new ResizeObserver(() => {
    clearTimeout(fitting);
    fitting = setTimeout(fitToRoom, 60);
  }).observe(screenBox);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) fitToRoom();
    tellFocus();
    watch();      // a page that was put away during the first pass catches up, and may find it over
  });

  // ---------------------------------------------------------- the socket

  const encoder = new TextEncoder();
  let socket = null;
  let live = false;        // joined to a running terminal
  let settled = false;     // ended on purpose, or refused: do not try again unasked
  let leaving = false;     // on the way out: what the server says now is of no interest
  let tries = 0;
  let hadKeyboard = null;  // whether this page last told the app it had the keyboard, on this socket

  function say(words) {
    stateLine.textContent = words;
  }

  function connect() {
    leaveFirstPass();
    openTerminal();
    settled = false;
    over.hidden = true;
    for (const button of over.querySelectorAll("[data-again], [data-move]")) button.hidden = false;
    body.classList.remove("is-over");
    say("Starting…");
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const mine = new WebSocket(`${scheme}://${location.host}/session/${encodeURIComponent(session)}/terminal/socket`);
    socket = mine;
    mine.binaryType = "arraybuffer";

    mine.addEventListener("open", () => {
      fitToRoom();
      term.reset();        // everything printed so far is about to be sent again
      toldOfScheme = false;
      mine.send(JSON.stringify({ type: "start", cols: term.cols, rows: term.rows }));
    });

    mine.addEventListener("message", (event) => {
      if (mine !== socket || leaving) return;
      if (typeof event.data !== "string") {
        term.write(new Uint8Array(event.data));
        return;
      }
      let said;
      try {
        said = JSON.parse(event.data);
      } catch {
        return;
      }
      if (said.type === "live") {
        live = true;
        tries = 0;
        say("");
        term.focus();
        hadKeyboard = null;      // a socket of its own: the app has heard nothing on it yet
        tellFocus();
      } else if (said.type === "exit") {
        finish("Claude has exited", "The session is kept. Resume it here, or carry on in the Claude desktop app.");
      } else if (said.type === "error") {
        finish("This session could not be opened here", said.message || "The app did not say why.");
      }
    });

    mine.addEventListener("close", () => {
      if (mine !== socket) return;
      live = false;
      if (settled || leaving) return;
      // The app stopped answering: it was restarted, or the machine slept. Keep trying, ever more slowly.
      say("Lost touch with the app. Trying again…");
      setTimeout(() => { if (mine === socket && !settled && !leaving) connect(); }, Math.min(1000 * 2 ** tries++, 15000));
    });
  }

  function send(bytes) {
    if (live && socket.readyState === WebSocket.OPEN) socket.send(bytes);
  }

  // Say whether this page has the keyboard: whether you are in the terminal, and not only that it is on show.
  // That is how the list knows what you have looked at. A turn Claude finishes while you are in it is not news;
  // one it finishes while you are elsewhere is, even with the terminal on screen beside what you are reading.
  function tellFocus() {
    const now = !document.hidden && document.hasFocus();
    if (!live || socket.readyState !== WebSocket.OPEN || now === hadKeyboard) return;
    hadKeyboard = now;
    socket.send(JSON.stringify({ type: "focus", focused: now }));
  }

  term.onData((typed) => send(encoder.encode(typed)));

  // Some mouse reports are bytes that are not text. They arrive as a string of byte values.
  term.onBinary((typed) => send(Uint8Array.from(typed, (char) => char.charCodeAt(0))));
  term.onResize(({ cols, rows }) => {
    if (live && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "resize", cols, rows }));
  });

  // ----------------------------------------------------- light and dark

  // Claude Code, with its theme set to follow the terminal, asks to be told when the terminal goes from light to
  // dark (private mode 2031), and when it is, asks the terminal's background again: xterm.js answers that itself,
  // with the colors it has just been given. xterm.js keeps no such mode, so this page keeps it, from what Claude
  // Code prints. The output the app sends again to a page that comes late says it again (see holder.Modes).
  let toldOfScheme = false;
  const MODE_2031 = (params) => params.some((param) => param === 2031 || (Array.isArray(param) && param[0] === 2031));
  term.parser.registerCsiHandler({ prefix: "?", final: "h" }, (params) => {
    if (MODE_2031(params)) toldOfScheme = true;
    return false;                   // and xterm.js does whatever else it was asked
  });
  term.parser.registerCsiHandler({ prefix: "?", final: "l" }, (params) => {
    if (MODE_2031(params)) toldOfScheme = false;
    return false;
  });
  if (follows) {
    desktopDark.addEventListener("change", () => {
      term.options.theme = colors();
      if (toldOfScheme) send(encoder.encode(isDark() ? "\x1b[?997;1n" : "\x1b[?997;2n"));
    });
  }

  // Show the panel that takes the terminal's place once it is over, with what can be done next.
  function finish(title, text) {
    settled = true;
    live = false;
    say("");
    overTitle.textContent = title;
    overText.textContent = text;
    over.hidden = false;
    body.classList.add("is-over");
    over.querySelector("button")?.focus();
  }

  // ------------------------------------------------------- the first pass

  const pass = document.getElementById("pass");
  const passLog = document.getElementById("pass-log");
  const passPrompt = document.getElementById("pass-prompt");
  const passMasked = document.getElementById("pass-masked");
  const passHint = document.getElementById("pass-hint");
  const stopButton = document.querySelector(".term-bar [data-stop]");
  let watching = body.classList.contains("first-pass");
  let passAt = 0;            // the byte of the pass's stream that the next look goes on from
  let looking = false;       // a look is under way
  let nextLook = null;

  // Look at what the first pass has done since the last look, and look again soon if it is still
  // going. A page that is not on show does not look: it catches up when it is next shown.
  async function watch() {
    clearTimeout(nextLook);
    if (!watching || looking || document.hidden) return;
    looking = true;
    let heard;
    try {
      const response = await fetch(`/session/${encodeURIComponent(session)}/first-pass?at=${passAt}`, {
        headers: { "X-Requested-With": "fetch" },
      });
      if (response.status === 404) {
        watching = false;
        finishPass("This review is not in the list any more", "", false);
        return;
      }
      if (!response.ok) throw new Error(`The app answered ${response.status}.`);
      heard = await response.json();
    } catch {
      say("Lost touch with the app. Trying again…");
      nextLook = setTimeout(watch, 5000);
      return;
    } finally {
      looking = false;
    }
    if (!watching) return;
    drawPass(heard);
    if (heard.more) nextLook = setTimeout(watch, 0);           // there is more to read already
    else if (heard.active) nextLook = setTimeout(watch, 1500);
    else passOver(heard);
  }

  function drawPass(heard) {
    say(heard.status || "");
    stateLine.classList.toggle("is-busy", heard.active);
    passAt = heard.at;
    passMasked.hidden = !heard.hidden;
    if (heard.prompt && passPrompt.hidden) {
      passPrompt.querySelector("pre").textContent = heard.prompt;
      passPrompt.hidden = false;
    }
    if (!heard.entries.length) return;
    // Keep the newest in view, unless you have scrolled up to read something.
    const atFoot = pass.scrollHeight - pass.scrollTop - pass.clientHeight < 48;
    for (const entry of heard.entries) drawEntry(entry);
    if (atFoot) pass.scrollTop = pass.scrollHeight;
  }

  // One thing the pass did, as Claude Code would show it. All of it is text, never markup.
  function drawEntry(entry) {
    const item = document.createElement("li");
    if (entry.kind === "said") {
      item.className = "pass-said";
      item.textContent = entry.text;
    } else if (entry.kind === "tool") {
      item.className = "pass-tool";
      item.dataset.tool = entry.id;
      const name = document.createElement("strong");
      name.textContent = entry.name;
      const detail = document.createElement("span");
      detail.className = "pass-detail";
      detail.textContent = entry.detail ? `  ${entry.detail}` : "";
      item.append(name, detail);
    } else if (entry.kind === "result") {
      item.className = entry.error ? "pass-result is-error" : "pass-result";
      const more = entry.more ? `\n… ${entry.more} more line${entry.more === 1 ? "" : "s"}` : "";
      item.textContent = entry.lines.join("\n") + more;
      // Under the tool it answers, which is not always the last thing shown: Claude can use several at once.
      const tool = entry.id && passLog.querySelector(`.pass-tool[data-tool="${CSS.escape(entry.id)}"]`);
      if (tool) {
        tool.after(item);
        return;
      }
    } else {
      return;
    }
    passLog.append(item);
  }

  // The pass is over. One that finished carries on at once in the terminal; one that was stopped or
  // failed says so, and offers to carry it on.
  function passOver(heard) {
    stopButton.hidden = true;
    passHint.hidden = true;
    if (heard.state === "finished") {
      connect();
      return;
    }
    // A blank session has no first pass: only getting its checkout ready comes before the terminal.
    const blank = body.dataset.kind === "blank";
    const title = heard.state === "stopped" ? (blank ? "You stopped it before it began" : "You stopped the first pass")
      : heard.openable ? "The first pass did not finish" : blank ? "The session could not be got ready" : "The review did not start";
    const kept = heard.openable ? "What it did is kept. Carry the session on here, or in the Claude desktop app." : "";
    finishPass(title, [heard.error, kept].filter(Boolean).join(" "), heard.openable);
  }

  function finishPass(title, text, openable) {
    watching = false;
    stateLine.classList.remove("is-busy");
    stopButton.hidden = true;
    passHint.hidden = true;
    finish(title, text || "There is nothing of it to carry on.");
    for (const button of over.querySelectorAll("[data-again], [data-move]")) button.hidden = !openable;
    over.querySelector("button:not([hidden])")?.focus();
  }

  // Give the page to the terminal: the session is about to be carried on in one.
  function leaveFirstPass() {
    watching = false;
    clearTimeout(nextLook);
    stateLine.classList.remove("is-busy");
    if (!body.classList.contains("first-pass")) return;
    body.classList.remove("first-pass");
    stopButton.hidden = true;
    for (const button of document.querySelectorAll(".term-bar [data-move], .term-bar [data-end]")) button.hidden = false;
  }

  async function stopPass() {
    stopButton.disabled = true;
    say("Stopping…");
    try {
      await post(`/session/${encodeURIComponent(session)}/stop`);
    } catch (error) {
      stopButton.disabled = false;
      say(error.message);
      return;
    }
    watch();
  }

  // ---------------------------------------------------------------- keys

  function copySelection() {
    if (!term.hasSelection()) return;
    // The terminal answers the page's own "copy" with its selection.
    if (!document.execCommand("copy")) navigator.clipboard?.writeText(term.getSelection()).catch(() => {});
  }

  term.attachCustomKeyEventHandler((event) => {
    if (event.type !== "keydown") return true;
    const letter = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (event.ctrlKey && event.shiftKey && letter === "c") {
      // Ctrl+C alone belongs to Claude Code: it interrupts. With Shift it copies, as in other terminals.
      event.preventDefault();
      copySelection();
      return false;
    }
    if (event.ctrlKey && event.shiftKey && letter === "v") {
      return false;        // left to the browser, which pastes; the terminal takes the text from there
    }
    if (event.key === "Enter" && event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey) {
      // A new line in what you are writing, not "send". Terminals have no key for that of their
      // own, so it is sent as Alt+Enter, which Claude Code reads the same way.
      event.preventDefault();
      send(encoder.encode("\x1b\r"));
      return false;
    }
    return true;
  });

  // A link Claude printed. In the desktop window, the window decides where it goes: a page of this
  // pull request to its GitHub tab, anything else to your usual browser. In a browser, a tab will do.
  function follow(address) {
    let target;
    try {
      target = new URL(address);
    } catch {
      return;
    }
    if (target.protocol !== "https:" && target.protocol !== "http:") return;
    if (inDesktop) {
      location.assign(`/shell/link?${new URLSearchParams({ id: body.dataset.pr || "", url: target.href })}`);
      return;
    }
    window.open(target.href, "_blank", "noopener");
  }

  // ------------------------------------------------------------- actions

  async function post(path) {
    const response = await fetch(path, { method: "POST", headers: { "X-Requested-With": "fetch" } });
    if (!response.ok) throw new Error((await response.text()).slice(0, 600) || `The app answered ${response.status}.`);
  }

  // Leave this page once the session has ended here: close the tab in a browser. In the desktop window
  // the page is the pull request's Claude tab, which stays, and says where things stand. So does a
  // tab the browser will not let a page close.
  function leave(title = "This session has ended here", text = "It is kept. Resume it here, or carry on in the Claude desktop app.") {
    if (!inDesktop) {
      leaving = true;
      window.close();
    }
    leaving = false;
    // Anything the old terminal still says on its way out is not news: this page has said how it ended.
    socket = null;
    finish(title, text);
  }

  async function endHere() {
    leaving = true;
    say("Ending the session here…");
    try {
      await post(`/session/${encodeURIComponent(session)}/terminal/close`);
    } catch (error) {
      leaving = false;
      say(error.message);
      return;
    }
    leave();
  }

  async function moveToDesktop() {
    leaving = true;
    over.hidden = true;
    say("Handing it to the Claude desktop app…");
    try {
      await post(`/session/${encodeURIComponent(session)}/open`);
    } catch (error) {
      // The terminal has been ended by now, but the desktop app did not take the session.
      leaving = false;
      finish("The Claude desktop app did not open the session", error.message);
      return;
    }
    leave("This session has moved to the Claude desktop app", "Carry it on there, or resume it here instead.");
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("button");
    if (button?.matches("[data-stop]")) stopPass();
    else if (button?.matches("[data-end]")) endHere();
    else if (button?.matches("[data-move]")) moveToDesktop();
    else if (button?.matches("[data-again]")) connect();
    else if (button?.matches("[data-leave]")) leave();
  });

  window.addEventListener("focus", () => {
    if (live) term.focus();
    tellFocus();
  });
  window.addEventListener("blur", tellFocus);
  if (watching) watch();
  else connect();
})();
