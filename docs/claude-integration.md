# How the Claude integration works

Checked against Claude Code 2.1.335 on Linux. `claude.py` holds all of it, but for the usage
figures, which are in `usage.py`.

- **Start**: `claude -p --session-id <uuid> --name ... --model ... --effort ...
  --settings '{"permissions": {"additionalDirectories": ["<checkout>", ...]}}'` starts a
  session under an ID the app chooses, using the Claude Code login on the machine. The
  folders after the checkout are the `add_dirs` of the environments the review was given,
  and their `allowed_tools` join the profile's in `--allowedTools`. The prompt goes in on
  standard input. The process is detached, so a review keeps running if
  the web app is restarted, and is picked up again from its log.
- **Cost**: the run's JSON stream ends with `total_cost_usd`.
- **Usage figures**: the same stream has a `rate_limit_event` line after each answer. Its
  `rate_limit_info` gives the 5-hour and weekly windows under `unifiedWindows`, each with
  `utilization` from 0 to 1 and `resetsAt`; each model's own weekly limit under
  `usageScopes`, by an id, as `claimed` when the run's model counts against it and under
  `others` when not; and `overageStatus` and `isUsingOverage` for extra usage. A run's
  model, from its `init` line, names the limit it claimed: at start, a limit with no name is
  named from the newest first-pass log in `data_dir/session-logs` that claimed it. The meter on
  the top bar takes the figures from first passes, and from a check: `claude -p --safe-mode
  --system-prompt ... --model haiku --output-format stream-json --verbose
  --no-session-persistence --tools ""`, with a one-word prompt on standard input. Checked
  against 2.1.351.
- **Post the review**: when a first pass ends, the app reads the file it wrote and posts it
  through GitHub's GraphQL API, signed in as the GitHub command-line tool is:
  `addPullRequestReview` with no `event`, which is what leaves a review pending, and then
  `addPullRequestReviewThread` for each comment (`pending.py`).
- **Carry on in a terminal**: `claude --resume <uuid> --model ... --effort ...
  --permission-mode ...`, with the same `--settings`, runs on a pseudo-terminal held by a
  small process of its own (`holder.py`), started detached for each session so that the
  session outlives the app. The holder keeps the latest megabyte of output and listens on a
  Unix socket, only this user's, under `data_dir/terminals/`. The app's server connects
  there (`terminal.py`), and joins any holders still running when it starts. A page draws
  the terminal with [xterm.js](https://xtermjs.org), which is shipped in
  `static/vendor/xterm/`, and a WebSocket carries the output one way and the typing the
  other. The socket is refused to any page that is not this app's own.
- **Open in the desktop app**: `claude --desktop --resume <uuid>` hands the session over
  as `local_<uuid>`. It needs a terminal, so the app runs it under a pseudo-terminal. It
  refuses `--session-id`, `--model`, `--effort` and `--name`, which is why the desktop app
  cannot start the session itself. On Linux it needs 2.1.335 or later; when the `claude`
  on the PATH is older, the app uses the copy inside the desktop app for this one step.
- **Return to it**: opening `claude://claude.ai/epitaxy/local_<uuid>` (with `xdg-open`, or
  `open` on macOS) brings that session to the front.
- **Afterwards**: the session's transcript under `~/.claude/projects/` says whether Claude
  is mid-turn or waiting, and carries the token counts that later costs are estimated from.
- **Found on GitHub**: Claude Code sets `CLAUDE_CODE_SESSION_ID` for every command it runs,
  in a terminal, in the desktop app and headless, which is how a session can name itself
  in what it writes. A session is on this machine when `~/.claude/projects/*/<uuid>.jsonl`
  exists, and its transcript gives the folder it runs in and the model it used.

The link format, the transcript format and the usage figures are not documented, so they
may change. All are read defensively: if one stops working, sessions still start and finish,
and only the jump back, the live state after hand-off, or the usage meter's figures are lost.
