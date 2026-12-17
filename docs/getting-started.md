# Getting started

This page takes you from nothing to a list of your pull requests, sorted by whose turn it
is. It takes about fifteen minutes. Claude stays off until the last part, and until then
the app costs nothing and talks to nothing but GitHub.

## Before you start

- **A Linux machine.** Review Docket is made and tested on Linux. It should work on a Mac,
  but nobody has tried it there yet. It does not run on Windows.
- **Python 3.11 or later, and [uv](https://docs.astral.sh/uv/).**
- **The [GitHub CLI](https://cli.github.com), signed in.** Run `gh auth login` if you have
  not. The app uses that sign-in to read GitHub, and its usual scopes are the ones the app
  needs. If `GH_TOKEN` or `GITHUB_TOKEN` is set, the app uses that token instead.

## 1. Install it

```bash
uv tool install "review-docket[desktop] @ git+https://github.com/ormsbee/review-docket"
```

`[desktop]` brings the desktop window, which shows each pull request's GitHub page beside
the list. It needs Qt's web view, which is about 700 MB. Leave `[desktop]` out to use the
list in a browser instead; running the command above later adds the window.

If your shell cannot find `review-docket` afterwards, run `uv tool update-shell` and open a
new terminal. To bring the app up to date later:

```bash
uv tool upgrade review-docket
```

## 2. Set it up

```bash
review-docket init --owner openedx
```

This writes `~/.config/review-docket/config.toml`, with every setting explained in it.
`--owner openedx` keeps the list to pull requests under that GitHub owner. Give it more
than once for more owners, or leave it off to follow the pull requests you are involved in
everywhere. `init` never writes over a file that is there.

As written, the file follows the open pull requests where your review was asked for (of
you, or of a team you are on), the ones you have reviewed or commented on, and the ones you
opened. Two things are worth changing before the first sync:

- **`bots`, under `[status]`.** Activity by a bot never passes the turn. GitHub marks most
  bots itself, but some are ordinary accounts. For Open edX, set
  `bots = ["openedx-webhooks", "edx-status-bot"]`.
- **`watch_repos` and `watch_epics`, under `[track]`.** These follow every pull request in a
  repository, or under an epic and its sub-issues, whether or not you are involved.

Leave `[ai]` and `[sessions]` alone for now. Then check the rest of the machine:

```bash
review-docket doctor
```

It prints something like this, and changes nothing:

```text
ok    Configuration   ~/.config/review-docket/config.toml
ok    Data            ~/.local/share/review-docket/local (made when first needed)
ok    Shared state    ~/.local/share/review-docket/shared (made when first needed)
note  Review notes    Claude reviews are off until notes_dir is set under [sessions].
ok    git             2.53.0
ok    GitHub          Signed in as you, with the token from the GitHub CLI's sign-in.
ok    GitHub scopes   The token has repo and read:org.
ok    Claude Code     2.1.348, at ~/.local/bin/claude
ok    Desktop window  Qt's web view and the docking library are installed.

All set.
```

A `note` is something to know, not something wrong. A `warn` or a `FAIL` has a `Fix:` line
under it that says what to run.

## 3. Open it

```bash
review-docket app
```

The window opens on the list, and the first sync starts by itself: the arrows of Sync now,
on the top bar, turn, and the list fills in when it ends. Fifty pull requests take about
half a minute. After that the app syncs every ten minutes while it is open, and only
fetches what changed.

<!-- Picture: the window after the first sync, with the list alone. -->

- **Without the desktop window**, run `review-docket serve` and open
  <http://127.0.0.1:8642> in a browser. It is the same list. See
  [In a browser](using.md#in-a-browser) for what differs.
- **On a Linux desktop**, `review-docket launcher` adds the window to your list of
  applications, so that it starts and pins like any other. On a Mac it makes an app in your
  Applications folder, for Spotlight, Launchpad and the Dock.
- **The window has its own sign-in to GitHub**, apart from your browser's. The first pull
  request you open shows GitHub's page signed out. Sign in there once, and it is kept.

## 4. Read the list

Every pull request is in one lane, named for who has the next move:

| Lane | Meaning |
|---|---|
| Your turn | Someone is waiting on you. |
| Ready to merge | Approved and passing. It only needs merging. |
| Their turn | You are waiting on the author, or on reviewers. |
| Blocked | Waiting on someone outside the review. |
| Not started | Review has not begun. |
| Stalled | Nobody has acted on it for four weeks. |

Your turn puts the longest wait first, so the place to begin is its top row.

<!-- Picture: one row, with its parts named. -->

A row has, from left to right:

- **The lane marker**: two small cells. The left is you, the right is them, and a filled
  cell has the next move.
- **The title**, and under it **a sentence that says why the row is in this lane**: "You
  started a review 5 days ago and have not submitted it."
- **Where it belongs**: its repository and number, its author, and its epic, stack and
  labels where it has them. The repository, author, epic and labels are links that narrow
  the list to them.
- **Two times**, as `2d | 4h`: how long it has been waiting, then how long since a person
  last acted on it.
- **"Zz" and a pushpin**, to snooze it and to pin it.

Three more things you may see on a row:

- **Binoculars** before the sentence mean you only watch it: you are neither its author nor
  one of its reviewers.
- **unsure** after the sentence means the rules could not tell whether the author is
  finished: commits pushed, say, with no reply.
- **"Sensitive pull request, masked"** in place of a title is a pull request in a private
  repository. Its names stay off the screen until you choose the eye at the right end of the
  top bar. See [Sensitive pull requests](data-and-privacy.md#sensitive-pull-requests).

If a row is in a lane you did not expect, its sentence is the place to start, and its
details (press `d`) show what the sentence rests on. [Lanes](using.md#lanes) has the rules
in full.

## 5. Work through it

In the desktop window, press `Enter` on a row, or choose its title, and the pull request
opens beside the list with three tabs: **GitHub**, **Claude** and **Details**. Review it in
the GitHub tab as you would in a browser. A few seconds after you submit a review, comment
or merge there, the row moves to the lane it now belongs in.

<!-- Picture: a pull request open beside the list, with its GitHub tab in front. -->

The list is made to be worked from the keyboard:

| Key | What it does |
|---|---|
| `j` `k` | Move down and up the list |
| `Enter` | Open the selected pull request |
| `g` `c` `d` | Show its GitHub page, its Claude review, its details |
| `p` | Pin it to the top of its lane |
| `s` | Snooze it: set it aside for a week, or until someone next acts on it |
| `m` | Move it to another lane, which holds until someone next acts on it |
| `/` | Go to the search box |
| `@` | Show where you were mentioned lately, on pull requests and on issues |
| `h` | Show History: what happened to your pull requests, one day at a time |
| `?` | Show every key |

The filters down the left narrow the list to your part in it (reviewing, developing or
watching), or to one epic, repository, person, label or type of change. **Group by**, above
the lanes, gathers each lane's rows by epic, stack, advisory, label or repository.

Each pull request you open comes back as you left it, a half-written comment included, so
moving between them costs nothing. [The desktop window](using.md#the-desktop-window) says
what else the window can do.

## 6. Turn Claude on, if you want it

The app uses Claude in two ways. They are separate, both are off, and the list above works
without either. Each needs [Claude Code](https://claude.com/claude-code) installed and
signed in. The configuration is read when the app starts, so close the window and open it
again after changing it.

### Readings: Claude says whose turn it is

The rules read who did what and when. They cannot read meaning: "ready for another look"
and "still working on it" look the same to them. With readings on, Claude reads the
conversation of each pull request that changed and corrects its lane. To turn them on,
find `enabled = false` under `[ai]` in the configuration file, and change it:

```toml
enabled = true
```

Know this first:

- **Conversations go to Anthropic.** Claude is shown each pull request's description,
  reviews and recent comments, through your Claude Code sign-in.
- **A reading costs about a cent** with the default model, so a first pass over 60 pull
  requests is under a dollar. Later passes read only what changed. Readings stop for the
  day once they have cost `daily_budget_usd`, $5 unless you change it.
- **Sensitive pull requests are left out** unless you set `sensitive = true` there too.

A row whose lane or sentence comes from a reading carries a **Claude's reading** tag. Rest
the pointer on it for what the rules alone said. See
[Claude's readings](claude.md#claudes-readings).

### Reviews: Claude writes a first pass

With reviews on, each row has a **Review ▾** button. It checks the pull request out with
git, in a clone of the app's own, runs Claude Code on it in the background, and posts what
Claude wrote to GitHub as a pending review: a draft that only you can see, to read, change,
and submit or discard yourself. Afterwards the session carries on in a terminal in the pull
request's Claude tab.

Know this first:

- **The first pass runs unattended, on code written by strangers.** Nobody is there to
  approve what it does, so the profile's `permission_mode` decides. The starter profile's
  is `auto`, where Claude Code judges for itself what is safe. A review that runs a pull
  request's tests runs its author's code on your machine.
- **It costs what Claude Code costs.** The starter profile uses `fable`, the most expensive
  model, at high effort. `max_budget_usd` in a profile stops a first pass that has cost
  that much.
- **The code goes to Anthropic**, as in any Claude Code session.
- **Nothing is submitted for you.** Claude is never given a way to post to GitHub. The app
  posts its review as pending, and only you submit it.

To turn reviews on, make a folder for review notes:

```bash
mkdir -p ~/reviews
```

Then find the `notes_dir` line under `[sessions]` in the configuration file, which starts
with a `#`, and take the `#` off:

```toml
notes_dir = "~/reviews"
```

Run `review-docket doctor` again to check it. A profile, further down the same file, is
one way of starting a review: its prompt, model, effort and skills. Change the starter
profile, or add your own, to make reviews read like yours. See
[Claude reviews](claude.md#claude-reviews), [Profiles](claude.md#profiles) and
[Things to know](claude.md#things-to-know).

## Where to go next

- [Using Review Docket](using.md): the desktop window, mentions, History, the lanes' rules,
  and how pull requests are grouped into epics, stacks and advisories.
- [Claude in Review Docket](claude.md): readings and reviews in full.
- [Data and privacy](data-and-privacy.md): where everything is kept, and how sensitive pull
  requests are kept to this machine.
