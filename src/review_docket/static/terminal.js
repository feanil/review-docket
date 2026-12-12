// A Claude session in a terminal: this page draws what Claude Code prints and sends back what you type.
//
// Claude Code itself runs on the server, on a terminal of its own that outlives this page.
// Reloading the page, or coming back to it, joins the same process and is sent what it printed.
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
  const dark = body.classList.contains("term-dark");

  const term = new Terminal({
    fontFamily: shade("--term-font") || "monospace",
    fontSize: 14,
    lineHeight: 1.2,
    cursorBlink: true,
    scrollback: 20000,
    macOptionIsMeta: true,
    theme: {
      ...PALETTES[dark ? "dark" : "light"],
      background: shade("--term-bg"),
      foreground: shade("--term-fg"),
      cursor: shade("--term-fg"),
      cursorAccent: shade("--term-bg"),
      selectionBackground: shade("--term-select"),
    },
    linkHandler: { activate: (_event, address) => follow(address) },
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(screenBox);

  // ---------------------------------------------------------------- size

  // Fit the terminal to the room it has. A pane that is not on show can report no room at
  // all; fitting to that would have Claude redraw everything two columns wide.
  function fitToRoom() {
    if (document.hidden || screenBox.clientWidth < 120 || screenBox.clientHeight < 60) return;
    fit.fit();
  }

  let fitting = null;
  new ResizeObserver(() => {
    clearTimeout(fitting);
    fitting = setTimeout(fitToRoom, 60);
  }).observe(screenBox);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) fitToRoom();
    tellView();
  });

  // ---------------------------------------------------------- the socket

  const encoder = new TextEncoder();
  let socket = null;
  let live = false;        // joined to a running terminal
  let settled = false;     // ended on purpose, or refused: do not try again unasked
  let leaving = false;     // on the way out: what the server says now is of no interest
  let tries = 0;

  function say(words) {
    stateLine.textContent = words;
  }

  function connect() {
    settled = false;
    over.hidden = true;
    body.classList.remove("is-over");
    say("Starting…");
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const mine = new WebSocket(`${scheme}://${location.host}/session/${encodeURIComponent(session)}/terminal/socket`);
    socket = mine;
    mine.binaryType = "arraybuffer";

    mine.addEventListener("open", () => {
      fitToRoom();
      term.reset();        // everything printed so far is about to be sent again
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
        tellView();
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

  // Say whether this page is on show. A turn Claude finishes while you are looking at it is not
  // something the list needs to tell you about; one it finishes while you are elsewhere is.
  function tellView() {
    if (live && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "view", visible: !document.hidden }));
  }

  term.onData((typed) => send(encoder.encode(typed)));
  // Some mouse reports are bytes that are not text. They arrive as a string of byte values.
  term.onBinary((typed) => send(Uint8Array.from(typed, (char) => char.charCodeAt(0))));
  term.onResize(({ cols, rows }) => {
    if (live && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "resize", cols, rows }));
  });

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

  // A link Claude printed. GitHub belongs beside the list; in a browser, a tab will do.
  function follow(address) {
    let target;
    try {
      target = new URL(address);
    } catch {
      return;
    }
    if (target.protocol !== "https:" && target.protocol !== "http:") return;
    window.open(target.href, "_blank", "noopener");
  }

  // ------------------------------------------------------------- actions

  async function post(path) {
    const response = await fetch(path, { method: "POST", headers: { "X-Requested-With": "fetch" } });
    if (!response.ok) throw new Error((await response.text()).slice(0, 600) || `The app answered ${response.status}.`);
  }

  // Leave this page: have the desktop window put the terminal away, or close the tab in a browser.
  function leave() {
    leaving = true;
    if (inDesktop) {
      location.assign("/shell/close");      // the window answers this by closing the terminal
      return;
    }
    window.close();
    // A tab the browser will not let a page close is still here. Say where things stand.
    leaving = false;
    finish("This session has ended here", "It is kept. Resume it here, or carry on in the Claude desktop app.");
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
    leave();
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("button");
    if (button?.matches("[data-end]")) endHere();
    else if (button?.matches("[data-move]")) moveToDesktop();
    else if (button?.matches("[data-again]")) connect();
    else if (button?.matches("[data-leave]")) leave();
    if (button) return;

    const github = event.target.closest?.("a[data-github]");
    if (github && inDesktop && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      // Show the pull request's own GitHub tab, as the list would.
      event.preventDefault();
      const ask = new URLSearchParams({ id: body.dataset.pr || "", tab: "github" });
      location.assign(`/shell/row?${ask}`);
    }
  });

  window.addEventListener("focus", () => { if (live) term.focus(); });
  connect();
})();
