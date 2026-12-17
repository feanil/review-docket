# Development

```bash
uv run pytest
uv run ruff check src tests icons
```

To try a change in a browser, run the demo server, which `.claude/launch.json` starts for
previews:

```bash
uv run python -m tests.demo_server --port 8651
```

It serves made-up pull requests, one or more in each lane, from a temporary folder of its
own that it removes when it stops (`--home` keeps one). It never reads your configuration,
calls GitHub or runs Claude. `review-docket serve` is not a stand-in for it: that uses your
own data, syncs and has Claude read in the background, and holds your data folder, so it
will not start while the desktop window is open.

The tests point `XDG_CONFIG_HOME` and `XDG_DATA_HOME` at temporary folders
(`tests/conftest.py`), so they never read your configuration or write to your data. The
desktop window's tests are skipped unless the `desktop` extra is installed
(`uv sync --extra desktop`). Ruff checks a fixed set of rules, listed in
`pyproject.toml`, so that a newer ruff does not bring new ones with it.

Commit messages are [conventional commits](https://www.conventionalcommits.org): a type,
then what the commit does, as in `fix: keep the wait when you begin a review`, with a body
that says why. The types are `feat`, `fix`, `perf`, `docs`, `test`, `build`, `refactor`,
`style`, `chore`, `revert` and `temp`; `commitlint.config.mjs` has the rules. On GitHub, CI
runs ruff and the tests on Python 3.11 to 3.14 (`.github/workflows/ci.yml`), and commitlint
checks a pull request's commit messages (`.github/workflows/commitlint.yml`).

| Module | Job |
|---|---|
| `sync.py`, `queries.py`, `github.py` | Fetch from GitHub into the cache (`db.py`) |
| `refs.py`, `grouping.py` | Find references in text; work out epics, stacks and security advisories |
| `status.py` | The lane rules, and how far a reading may change them |
| `ai.py` | What Claude is shown, how it is asked, and the pass that keeps readings current |
| `state.py` | Pins, lane changes and pull requests tracked by hand, split between the shared and local stores |
| `mentions.py` | Find mentions of you in what people wrote, and build the list of them |
| `history.py` | History: notice where each pull request moved and who moved it, write that down, and build the dialog's days |
| `checkout.py` | Check a pull request out without touching your own clones |
| `claude.py` | Run Claude Code, read its output and transcripts, estimate cost, hand over to the desktop app |
| `sessions.py` | The list of review sessions, and the manager that starts and watches them |
| `pending.py` | Read the review a first pass drafted, and post it to GitHub as a pending review |
| `usage.py` | The Claude usage meter: read Claude Code's figures, check for fresh ones, and say them |
| `synclog.py` | The log of recent syncs, fetches and readings, the top bar's age, and the panel it opens |
| `terminal.py` | Claude Code on a pseudo-terminal, for the terminal beside the list: starting each one's holder, and joining it |
| `holder.py` | The process that holds a session's terminal, apart from the app, so that the session outlives it |
| `views.py` | Shape all of that for display |
| `web.py`, `templates/`, `static/` | The web app |
| `desktop.py` | The desktop window: the list, with a pull request's panels beside it (GitHub, its review's terminal, its details) |
| `launcher.py` | The entry in the desktop's list of applications, or a Mac's app bundle |
| `config.py`, `config.example.toml` | Find, read and check the configuration; the example `init` writes |
| `doctor.py` | Check this machine's setup for `review-docket doctor` |
| `cli.py` | The `review-docket` command |

`icons/` holds the drawings the app's icon is made from: a full one, and a simpler one for
48 pixels and under. The window, the launcher and the pages' favicon all use the files that
`icons/build_icons.py` makes from them in `src/review_docket/static/icons/`. After changing
a drawing, run `uv run --extra desktop python icons/build_icons.py` and commit what it
writes there, the Mac's `review-docket.icns` among it, which the Mac's app bundle and Dock
use. It also makes an iconset of that icon in `icons/macos/`, for Apple's `iconutil`, which
is not committed.
