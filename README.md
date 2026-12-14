# Review Docket

Track the pull requests you review, write, or watch: which ones are waiting on you,
how they group into epics and stacks, and which Claude review session goes with each.

This is early. What exists today is the GitHub sync, the rules that sort pull requests
into lanes, Claude's reading of each conversation to correct those lanes, a web page that
shows them, a command-line listing, and starting, watching and opening Claude review
sessions from the list.

## Setup

Review Docket is made and tested on Linux. It should work on a Mac, but nobody has tried it
there yet, and the launcher (`review-docket launcher`) is for Linux desktops only. It does
not run on Windows: it runs Claude Code on a pseudo-terminal, which Windows does not have.

You need:

- Python 3.11 or later, and [uv](https://docs.astral.sh/uv/).
- A GitHub token. The app uses `GH_TOKEN` or `GITHUB_TOKEN` if one is set, and otherwise
  the sign-in of the [GitHub CLI](https://cli.github.com): run `gh auth login`, whose usual
  scopes include the `repo` and `read:org` the app needs. Reading GitHub Projects fields
  needs `read:project` as well (`gh auth refresh -s read:project`).
- For Claude reviews and Claude's readings: Claude Code, signed in (run `claude` once and
  use `/login`, or set `ANTHROPIC_API_KEY`), and git, which reviews check pull requests out
  with. Both features are off until the configuration turns them on, and the rest of the
  app works without either tool.

To use it, install it as a tool with uv, then set it up:

```bash
uv tool install "review-docket[desktop] @ git+https://github.com/ormsbee/review-docket"
review-docket init      # write a starter configuration file
review-docket doctor    # check the rest of this machine's setup
```

Leave out `[desktop]` for the web app and the command line alone: the desktop window needs
Qt's web view, which is about 700 MB. `uv tool upgrade review-docket` brings it up to date.
It is not on PyPI.

To work on it, run it from a clone instead:

```bash
git clone https://github.com/ormsbee/review-docket.git
cd review-docket
uv sync --extra desktop
uv run review-docket init
uv run review-docket doctor
```

From a clone, put `uv run` in front of each `review-docket` command in this README.

`init` writes `~/.config/review-docket/config.toml`, a copy of
[`config.example.toml`](src/review_docket/config.example.toml) with every setting
explained. Edit it to choose what to track. Two settings can be given to `init` instead:
`--owner openedx` follows the pull requests you are involved in only under that GitHub
owner (give it more than once for more), and `--notes-dir ~/reviews` turns Claude reviews
on, with their notes in that folder. `init` never writes over a file that is there.

The configuration is per-machine. When `XDG_CONFIG_HOME` is set, the app looks in
`$XDG_CONFIG_HOME/review-docket/` instead, and `--config` or `REVIEW_DOCKET_CONFIG` points
it at a file anywhere else, for `init` as for every other command. What the app keeps
goes under `~/.local/share/review-docket/` unless the configuration says otherwise; see
[Where things are kept](#where-things-are-kept). Nothing is kept with the app's code.

`doctor` checks the configuration and the folders it names, git, the GitHub token and
what it may do, Claude Code and its version, and whether the desktop window is installed.
It says how to fix each thing it finds, and changes nothing itself. It sends one request,
to GitHub, to learn whose the token is. It does not check Claude Code's sign-in, since the
only way to is to ask Claude something.

### Before you turn Claude on

Both of the app's uses of Claude are off until the configuration turns them on. Know this
first:

- **Readings send pull request conversations to Anthropic.** With `enabled = true` under
  `[ai]`, Claude reads the description, reviews and recent comments of each pull request
  that changed, through your Claude Code login. A reading costs about a cent with the
  default model. Sensitive pull requests are left out unless `sensitive = true` is set
  there too. See [Claude's readings](#claudes-readings).
- **A review runs Claude Code unattended, on code written by strangers.** Nobody is there
  to approve what the first pass does, so the profile's `permission_mode` decides, and the
  example's profiles use `auto`, where Claude Code judges for itself what is safe. A
  review that runs a pull request's tests runs its author's code on your machine. The
  pull request's code, and whatever else Claude reads, goes to Anthropic as in any Claude
  Code session, a sensitive pull request's included if you start a review of one. See
  [Things to know](#things-to-know).
- **Reviews cost what Claude Code costs.** The example's profile uses `fable`, the most
  expensive model, at high effort. `max_budget_usd` in a profile stops a first pass that
  has cost that much.
- **A finished review goes to GitHub as a pending review**, a draft that only you can see,
  which you submit or discard yourself. The app posts it; Claude is never given a way to
  post. `post_reviews = false` keeps it as a file instead. See
  [The pending review](#the-pending-review).

## Use

```bash
review-docket app                     # the desktop window: the list beside GitHub
review-docket launcher                # add that window to your desktop's list of applications
review-docket serve                   # the web app alone, at http://127.0.0.1:8642
review-docket sync                    # fetch from GitHub into the local cache
review-docket list                    # the same lanes, in the terminal
review-docket list --group-by stack   # or: epic, advisory, label, repo
review-docket show openedx/openedx-core#978
review-docket sessions                # Claude review sessions started here, with their cost
review-docket read                    # have Claude read the conversations that changed
review-docket match                   # connect your Claude sessions to the pull requests they belong to
```

While `serve` runs it syncs with GitHub every ten minutes (`sync_minutes` in the config),
and the page picks up the result by itself. A sync only refetches the details of pull
requests that changed since the last one; `sync --full` refetches everything. Opening the
desktop window stops a `serve` on the same port, since the window runs its own.

### The desktop window

`review-docket app` opens Review Docket as a window of its own. It opens with the list
alone; choose a row's title (or press `Enter` on the row) and that pull request opens on the
right, and its row is selected. Drag the divider to give either side more room; the window
remembers its size and the divider's place. Close the last pull request on the right
(Ctrl+W) and the list has the window to itself again.

**Each pull request has three panels of its own** on the right, as tabs of one place to
begin with, in this order, with GitHub in front:

| Panel | What it shows |
|---|---|
| GitHub | The pull request's page on GitHub. |
| Claude | Its Claude review: the first pass as Claude works, then the session carried on in a terminal. See [Watching the first pass](#watching-the-first-pass) and [Carrying a review on](#carrying-a-review-on) below. Before it has one, the panel offers to start a review or a blank session, or to connect a session you already have: see [Connecting a session you have](#connecting-a-session-you-have). A pull request with several sessions has a list of them over the terminal, to switch between them or to start or connect another, or start a blank session: see [Several sessions on one pull request](#several-sessions-on-one-pull-request) and [Blank sessions](#blank-sessions). |
| Details | Where it stands and why, Claude's reading, and its recent activity. Its Claude sessions are the Claude panel's. |

No panel can be closed, and every pull request has all three. To read the code and talk to
Claude at once, drag Claude's tab out beside GitHub, and drag the divider between them to share
out the room.

**The panels can be rearranged.** They are drawn by the
[Advanced Docking System](https://github.com/githubuser0xFFFF/Qt-Advanced-Docking-System)
(through [PySide6-QtAds](https://github.com/mborgerson/pyside6_qtads)). Drag a panel by its tab
and arrows appear: on the place under the pointer, to put it beside, above or below that
place, or in among its tabs, and at the edges of the panels, to give it a whole side. Let go
on one. Put the details under Claude, say, beside GitHub. A place holds as many tabs as you
drop on it, and each place keeps the one in front that you chose, underlined in your
theme's highlight color. Choosing a tab whose place has the keyboard gives the keyboard to
it, as in a browser. Drag a tab out of its place and the tab you were in before it comes back to
the front there: drag Claude's out from GitHub's tabs, and GitHub is beside it. Among tabs you
have not been in yet, GitHub's comes first. The one you dragged is still the panel you are in.

**To put them back as they started**, choose **Reset tabs**, the button at the right end of the
strip: a window with three tabs along its top and an arrow going round. The pull request's panels
become tabs of one place again, GitHub, Claude and Details, with GitHub in front, and the
arrangement you had for it is forgotten. Each panel's page stays as it was, and other pull
requests keep their own arrangements.

No panel can be dragged out of the window into one of its own. Let go of one outside the
window and it stays where it was. On Wayland the drag stops at the window's edge instead: the
docking library would otherwise turn a drag that leaves the window into a window of its own.

The button at the far left of the strip, a window with its side pane, hides the list to give
the panels its room, and brings it back; so does **F9**, as for a sidebar in GNOME's own apps.
That one is for the whole window. The list is always on show when the window opens, and comes
back if you close the last pull request beside it, since there would be nothing else to show.

**The strip says where the pull request stands**, as its row in the list does, so you can
still see it with the list put away: in bold, why it is where it is ("You started a review
4 days ago and have not submitted it."), and then in words how long it has waited and when
anyone last acted ("Waiting on you for 4 days, last updated 3 days ago"). With little room
the first is cut short before the second; rest the pointer on either for all of it. It asks
the app again every 30 seconds, and whenever a page in the window changes something, such
as a lane moved in the details.

The strip is as tall as the list's own top bar, the one with the search box, so the two make
one band across the window. Zoom the list (Ctrl with `+` or `-`, or Ctrl and the wheel) and
the strip grows or shrinks with it; narrow the list until its bar wraps onto a second line,
and the strip follows that too. It has the list page's background and text color, and the
line under the bar, whether your desktop is light or dark. The tabs below keep their own
colors.

**Each pull request comes back as you left it**: with its panels arranged and sized as you
left them, and the panel you were last in at the front. Each panel's page is kept as you left
it, too. Open one, go to "Files changed", start a comment, then choose another row: the first
is not closed, only hidden. Choose it again and it is exactly as it was, the half-written
comment included. Each pull request's arrangement is remembered from one run of the window to
the next. One left as it started, tabs of one place with GitHub in front, has nothing to
remember. In the list, the row on show carries a bar on its right edge, and every other row
with panes kept open carries a fainter one.

**A panel's page is made the first time you see it**, not before: when its tab comes to the
front, or when it has a place of its own in the arrangement you left. A tab behind another
waits. This matters most for Claude, whose page resumes the review's session in a terminal.

- **The keys bring a panel to the front.** With the list in focus, `g` shows the selected row
  with its GitHub panel in front, `c` with its Claude panel in front (and the keyboard in it:
  the terminal of the session it showed you last, or the offer to start or connect a session),
  and `d` with its details in front.
  Moving up and down the list with `j` and `k` does not change what is on the right; `Enter`
  does, with the panel you were last in at the front.
- **Twenty pull requests keep their panes** (`keep_open` under `[desktop]`). Open a
  twenty-first and the panes of the one you have not looked at for longest are closed. Each
  GitHub page is live and takes a few hundred megabytes. **Close** (Ctrl+W) closes the panes
  of the one on show. A review in a terminal carries on without its pane.
- **Panes last as long as the window.** Quit the app and they are gone; what you had
  submitted to GitHub is of course kept there. The arrangements stay.
- **A link to one comment** (in a pull request's details) brings its GitHub panel to the front
  and takes it to the comment. Nothing else moves a GitHub page that is already open.
- **It needs an optional extra.** Qt's web view is about 700 MB, so it is not installed by
  default. Installing `review-docket[desktop]` brings it, with the docking library; in a
  clone, `uv run --extra desktop review-docket app` installs it the first time. That
  library's build is made for one release of Qt, so the extra holds Qt at that release
  (6.12.0 at present) until the library catches up.
- **The GitHub panels have their own sign-in.** Sign in to GitHub in one of them once. The
  sign-in is kept under `desktop/` in `data_dir`, on this machine only; delete that folder to
  sign out.
- **Back, forward, reload and home** for the GitHub panel are above it (Alt+Left, Alt+Right,
  F5, Alt+Home), with its address. **Home** takes it back to its pull request's own page,
  wherever you have wandered from it. **Open in browser** hands the page to your usual
  browser. The keys are the panel's only while you are not typing in a terminal, where every
  key is Claude Code's, or reading the details. Ctrl+W closes the pull request from anywhere
  but a terminal.
- **Zoom is remembered.** Ctrl with `+` or `-` (or Ctrl and the mouse wheel) zooms the side
  you last clicked in, and Ctrl+0 puts it back. The list has one zoom, and the GitHub panels,
  the terminals and the details each share another. All are saved as you change them and
  are there the next time you open the window.
- **It serves itself, and only while it is open.** The window runs the web app on a thread
  of its own, and quitting stops it: its Claude terminals end (each session is kept, to
  resume), and so does any reading Claude is doing, which picks up again in a later pass.
  A review whose first pass is still running carries on, and the window takes it up again
  the next time it opens.
- **It takes over from `serve`.** A Review Docket already serving on the window's port, such
  as a `review-docket serve` left running, is asked to stop, and the window serves in its
  place. Two servers over the same data would each sync, have Claude read, and watch the
  reviews. If the one on the port cannot be asked (a Review Docket from before this was
  added), or something else has the port, the window says so and does not open.
- **No white flash.** A panel that has not drawn its page yet is the colour that page is
  about to be (dark when your desktop is dark), and a thin line under the GitHub strip
  fills as its page loads.
- **One window at a time.** A second launch says the window is already open and stops,
  because two windows would share one browser profile.

**In your list of applications.** On a Linux desktop, `review-docket launcher` adds
Review Docket to the applications GNOME (or any other desktop) lists, with its own icon, so
it starts and pins like anything else. It writes
`~/.local/share/applications/review-docket.desktop`, which records where this checkout and
your configuration file are, and the `PATH` of the terminal you ran it from (a desktop starts
applications with a shorter one, and the app needs `git`, `gh` and `claude`). A virtual
environment activated in that terminal is left out of the `PATH`, so that its `python` does
not come first in the Claude sessions the app starts. It also puts
the icon in `~/.local/share/icons/hicolor`, where the desktop finds the simpler drawing made
for small sizes. Run it again if you move the checkout or the configuration file;
`review-docket launcher --remove` takes both out.

It has to be a window of its own because GitHub does not allow its pages to be shown
inside another page. In this window each GitHub panel is a browser view of its own, with
GitHub as its whole page, so that rule does not apply.

### In a browser

`review-docket serve` is the same list as a web page. A browser has no panels to put beside
it, so the three views arrive differently. A row's title opens its details in a panel over
the list. Each row has a **GitHub** link, and every GitHub link loads into one separate
window, which opens to the right of the list and is reused from one pull request to the
next. A review's terminal gets a second window of the same kind. Hold Ctrl (Cmd on a Mac)
as you click to get a browser tab instead.

The search box narrows the list as you type. It only looks through the local cache, so
it costs nothing and never calls GitHub.

In either, `j` and `k` move between pull requests, `Enter` opens the selected one, `g`
shows it on GitHub, `c` shows its Claude review (or, with none, the ways to start one: its
Claude panel in the desktop window, the Review button's list in a browser),
`d` shows its details, `p` pins it, `s` snoozes it (or wakes a snoozed one), `m` opens
the list of lanes to move it to, and `/` jumps
to the search box. In a browser `Esc` closes the details panel. Press `?` for the full
list on screen.

Pin and snooze are small pictures on each row, not words: a pushpin, and a "Zz". Each is
a switch that is outlined when off and colored when on, and says what it does when the
pointer rests on it.

**To move a row to another lane**, click its lane marker, the two little cells left of its
title (or press `m` on the selected row). A list of the other lanes opens from it, each
with its marker; the lane it is in is marked "where it is". Choose one and the row moves
there. Snoozed is not in the list: the snooze button is that. A lane you choose holds until someone next acts on the pull request, and while it
does, the list also offers **Back to where the rules put it**. `Esc` closes the list.

## Lanes

Every tracked pull request is in one lane, decided by rules over GitHub's record of who
did what and when:

| Lane | Meaning |
|---|---|
| Your turn | Someone is waiting on you: the author replied or pushed since your review, re-requested it, or you have a review you started and never submitted. On your own pull requests: a reviewer responded, or checks are failing. |
| Ready to merge | Approved, checks passing, nothing else outstanding. |
| Their turn | You are waiting on the author, or (on yours) on reviewers. |
| Blocked | Waiting on someone outside the exchange: you approved but another reviewer has not, or it carries a label matching `blocked_labels`. |
| Stalled | It was under review, but nobody has acted for `stalled_after_days`. |
| Not started | Review has not begun: a request you have not picked up, or your own draft. |
| Snoozed | You set it aside. It sits at the foot of the page until someone next acts on it, or a week passes. |

The marker beside each row has two cells: the left is you, the right is them, and a
filled cell has the next move.

Each row gives two times in short, as `2d | 4h`: how long it has been waiting, then how
long since a person last acted on it. Resting the pointer on them says the same in words.
Where the two come out the same, the row gives just the one. The wait runs from when the
pull request came to stand as it does: the author's first reply or push since your
review, a re-request, a reviewer's first comment on yours, or your own last move when it
now waits on someone else. A row that cannot tell when that was shows `?` for the wait,
as `? | 2d`.

Beginning a review does not restart the wait, whether you began it on GitHub or with
Claude. Nobody else can see a review you have not submitted, so whoever was waiting on you
is waiting still. The row still says when you began it. Only where nobody was waiting on
you does the wait run from when you began.

Your turn and Ready to merge put the longest wait first. The other lanes put the most
recent activity first, except that Not started puts requests for your review ahead of the
rest.

Every lane opens and closes from its heading, and each row in Blocked starts with the
names of who or what it waits on, set apart so that you can run an eye down the lane.

A row nobody has touched for four weeks (`fold_after_days`) is folded away at the foot
of its lane, behind a line that gives the count and opens with a click. Nothing in Your
turn is ever folded: what waits on you stays in view however long it has waited. Rows you
pinned, and rows with a Claude session you touched in that time, stay in view too. A search
looks through folded rows as well. Which lanes and folds you left open is remembered in the
browser.

The rules cannot read meaning. When an author pushes commits without replying, the rules
cannot tell "done" from "still working", so that status is marked **unsure**. Activity by
bots (accounts GitHub marks as bots, plus any listed under `bots`) never passes the turn.
Reading meaning is what the next section adds.

You can pin a pull request to the top of its lane, and move one to a different lane by
hand. A lane you choose holds until someone next acts on the pull request.

**Snooze**, the "Zz" on every row, is the quick form of that: it sends the row to Snoozed,
whatever lane it was in. It comes back to the lane it belongs in when someone next acts on
the pull request or after a week (`snooze_days`), whichever is first, and sooner if you
choose the "Zz" again to wake it. A row whose snooze
ran out is marked "snooze ended" until something else happens to it. Snoozed rows are never
folded away.

A pull request with a Claude session in hand counts as begun: it moves from Not started
(or Stalled) to Your turn, and stays there for as long as the session has been touched
within `stalled_after_days`. A session in hand is a review started here, a session of
yours that GitHub names: in one of your reviews, or in the description of a pull request
you opened (see "Sessions found on GitHub" below), a session you connected to it yourself
(see "Connecting a session you have"), or one `review-docket match` matched to it as a
review. One it matched as work on the pull request, such as the session that opened it, is
not a review in hand, and leaves the lane as it was (see "Matching the sessions you have").

## Claude's readings

Turn on `[ai]` in `config.toml` and, after every sync, Claude reads the conversation of
each pull request that changed and says who has the next move: you, the author, other
reviewers, or something outside the review. A reading can then correct the lane:

- An author who wrote "ready for another look" hands the turn to you, re-request or not.
  One who wrote "still working on it" does not, even after pushing.
- A pull request everyone agrees is waiting on a release, a decision, or another reviewer
  moves to Blocked.
- A mention that only says thanks stops counting as your turn.
- An approval that came with requests ("approved, but please add a note") is your turn
  if the pull request is yours.

A row whose lane or reason comes from a reading carries a dotted **Claude's reading** tag;
hover over it for what the rules alone said. The pull request's details show the reading in full,
the comments it rests on (quoted from the cache, not from Claude), and a **Read again**
button.

A reading is limited in what it may do, because hiding something that waits on you costs
more than showing something that does not:

- To take a pull request out of Your turn, it must be at least as sure as the rules were.
  To disturb an approval, it must be fully sure.
- It cannot undo a plain fact: a review you started and never submitted, failing checks
  or conflicts on your own pull request, a label that says blocked.
- It never starts a review for you. An unstarted pull request stays in Not started unless
  it is blocked; if the author says it is not ready, the row says so.
- A stalled pull request comes back to Your turn only when the reading says it is waiting
  on you, and is at least as sure of that as the rules were of where it stood. (It still
  says how long it has been quiet.) One waiting on anyone else stays stalled, and the
  reading only says what it has been waiting on.
- A reading is of the pull request as it stood. Once the pull request changes, the old
  reading is dropped until Claude has read it again.

**Cost.** Each call runs Claude Code with no tools, in its safe mode, with the login already
on the machine. With `model = "sonnet"` a reading costs about one cent, so a first pass
over 60 pull requests is under a dollar, and later passes only read what changed.
`haiku` costs about a twentieth of that, but writes at more length and claims more
confidence than it should. `review-docket read` prints what a pass cost and the total so far.

**What Claude is shown.** The pull request's description, its labels and reviews, the last
40 things that happened, and the latest replies in open review threads, with bots left out.
`review-docket read owner/repo#12 --print` shows exactly that for one pull request. Text hidden in
HTML comments is removed first, the answer must fit a fixed form, and Claude has no tools,
so the most a hostile comment can do is misplace its own pull request.

## Claude reviews

Set `notes_dir` under `[sessions]` in `config.toml` and every row with no session gains a
**Review ▾** button. It is faint until you point at the row or move onto it, and its caret
sets it apart from the words beside it in other rows, which say how a session stands. It
opens a short list of the ways to start a review: your default profile first,
then your other profiles, then **Another model or effort**, which leads to the pull
request's Claude panel, where you can choose a model and effort yourself. Choosing one:

1. checks the pull request out, in a clone of the app's own in `data_dir`;
2. starts a Claude Code session in your notes folder, with the checkout's files to work on,
   and gives it the prompt from the profile;
3. runs that first pass in the background, with the model and effort the profile names;
4. posts the review that first pass wrote to the pull request, as a pending review.

The row shows what is happening, and in the desktop window the pull request's **Claude**
panel shows it at once. Click the row's session button, or bring the panel to the front, to
watch the first pass as Claude works. When it ends, the row turns to **Review ready**, and the same
panel carries the session on in a terminal beside the list.

### Watching the first pass

While the first pass runs, the Claude panel (a window of its own, from a browser) shows what
Claude is doing, set out as Claude Code sets out its own screen: what Claude says, each
tool it uses, and the first few lines of what each gave back. What Claude was asked is at
the top, folded away. The newest stays in view unless you scroll up to read something.

- **You can watch it, not answer it.** The first pass runs on its own, which is how it can
  report its exact cost and keep to `max_budget_usd`. **Stop** ends it; what it did is kept.
- **It becomes the terminal when it finishes.** If the panel is on show then, Claude Code
  resumes the session in a terminal in its place, with the whole conversation, ready for
  your reply. If you are looking elsewhere, that happens when you next come back to it. A
  pass that was stopped or failed says so, and offers to carry the session on anyway.
- **It is masked like the rest.** While sensitive pull requests are masked, the panel says
  that a sensitive one is being reviewed and shows nothing of what Claude reads or says.

### The pending review

A pending review is GitHub's own draft: it sits on the pull request, with its comments on
the lines they are about, and nobody but you can see it until you submit it. Open the
pull request's GitHub panel, go to "Files changed", and it is there to read, change, add
to, and submit or discard.

- **Claude writes it; the app posts it.** The prompt asks Claude to write the review to a
  file (`{review_file}`, which is `pr-<number>-review.json` beside the notes), as a summary
  and a list of comments with the file and line each belongs to. The app posts that file.
  The session is never given a way to post to GitHub itself: it reads code written by
  strangers, and what that code talks it into should not go out under your name.
- **It is never submitted for you.** What the app sends leaves the review pending. Only
  you submit it, on GitHub.
- **A comment GitHub will not place is not lost.** GitHub refuses a comment on a line the
  diff does not show. Such a comment goes into the review's summary instead, with where it
  was meant for.
- **One pending review at a time.** GitHub allows you one per pull request. If you already
  have one there, the app leaves it alone and says so; submit or discard it, then choose
  **Post as a pending review** in the session's ⋯ menu, at the end of the Claude panel's bar.
- **Changing it afterwards.** Edit the pending review on GitHub, or ask Claude in the
  terminal to change the file, discard the pending review on GitHub, and post again from
  the ⋯ menu.
- **A profile that asks for no review posts nothing.** A prompt that never mentions
  `{review_file}` leaves no file, and nothing is posted. `post_reviews = false` under
  `[sessions]` stops the posting altogether and leaves the button.
- **Afterwards the row says so.** Once GitHub has it, the next sync puts the pull request
  in Your turn: you have a review you have not submitted.

| On the row | Meaning |
|---|---|
| Checking out, Reviewing | The first pass is under way. Click it to watch, and to stop it if you want. |
| Review ready | The first pass finished, and you have not opened it. |
| Claude working | You carried the session on, and Claude is mid-turn. |
| Input needed | Claude asked you something and is waiting for your answer: a question, a plan to approve, or, in the Claude desktop app, a turn it ended saying its work cannot go on until you answer. A turn that ends on an offer, such as "Commit this?", is not one. |
| Check on Claude | Claude was mid-task but has written nothing for three minutes. It may be waiting for an approval. |
| Idle | The session is there to carry on, and nothing is going on in it: Claude finished its turn, you opened its first pass, it is a blank session, or it is a session of yours from elsewhere. Point at it to see which. |
| Stopped, Failed | Nothing is waiting. Click a failed one for why. |

A dot before the label means the session is running in a terminal here now. Beside the button
is what all the pull request's sessions have cost together: "$3.20" as Claude Code reported it,
"~$3.20" where some of it is estimated. A session on several pull requests counts toward each.

### Carrying a review on

Click a row's session button, bring its **Claude** panel to the front, or press `c`, and Claude Code
resumes that session in a terminal: the pull request's Claude panel in the desktop window, or
a window of its own from a browser. It is the same Claude Code you would get from `claude --resume` in a terminal
window, started in the notes folder with the model, effort and permissions of the first
pass. You can read what the first pass wrote, answer it, approve what it asks for, and
use slash commands and skills.

- **Claude works on the checkout's files, and takes nothing else from it.** The session can
  read, change and run what is in the checkout. It does not load skills, commands or
  agents that the pull request brings in a `.claude` folder, so Claude Code has no need to
  ask whether you trust the checkout, and does not. See "Things to know" below.
- **The row says when Claude is waiting on your answer.** While Claude waits for you to
  answer something it asked, the row says **Input needed**, wherever you carried the
  session on: in a terminal here or in the Claude desktop app. It stays so until you
  answer. A turn that simply ends turns the row from Claude working to **Idle**.
- **The session keeps running when you look elsewhere.** Switching to another row, or
  bringing another tab in front of the terminal, hides it and nothing more. Reloading it, or
  its pane being closed to make room, joins the same process again. It ends when you choose
  **End session** in its ⋯ menu, when Claude Code exits, or when the app does. In the desktop window the
  Claude tab stays, and says the session has ended there, with **Resume here** and **Open in
  desktop app**. After **Move to desktop app** it says the session has moved, with the same two.
- **A Claude panel in a place of its own resumes the session** when its pull request is opened
  again, if no terminal is running for it, because you can see it. One among the tabs waits
  until you bring it to the front. Keep it among the tabs if you do not want that.
- **A second review of the same pull request** takes the first one's place on the row and
  in the Claude panel, unless the first has a terminal open: then the panel stays with the
  one you are in. The panel's list of sessions has both. See
  [Several sessions on one pull request](#several-sessions-on-one-pull-request).
- **One place at a time.** **Move to desktop app**, in the session's ⋯ menu, ends the terminal
  and hands the session to the Claude desktop app, where it carries on. Do not have a session
  open in both at once: each would write to the same transcript.
- **Links Claude prints go where they belong.** In the desktop window, a link to the pull
  request or any page of it on GitHub (its files, its commits, one comment) brings its GitHub
  panel to the front, at that page; any other link, other pull requests and other GitHub pages
  included, opens in your usual browser. The links you can click are the ones Claude Code marks
  as links; an address that is only text is not one. In a browser, a link opens in a new tab.
- **Keys go to Claude Code.** While the terminal has the focus, every key is typed into
  it, Ctrl+W and F5 included. Shift+Enter starts a new line, Ctrl+Shift+C copies what is
  selected, and Ctrl+Shift+V pastes. Click the list to use its keys again.
- **Its zoom is its own.** Ctrl with + or − while a terminal is on show sizes the
  terminals only, and is remembered like the others.
- **Dark by default.** Claude Code colors its text for a dark or a light terminal, by its
  own `/theme` setting. If yours is a light theme, set `terminal_theme = "light"` under
  `[sessions]`.

### Several sessions on one pull request

A pull request can have as many Claude sessions as you like: reviews started here, blank
sessions, sessions GitHub names, and sessions you connect. Its Claude panel shows one at a
time. The bar over the terminal is one line: the list of them, as wide as the line allows,
then what the session on show has cost, and its ⋯ menu.

- **The list's button names the session on show**, and how many sessions the pull request
  has. Choose it for the list of them, newest first, each with what it is, when it was last
  worked in, and the start of its ID. Choose one and the panel shows it instead. In a browser,
  the terminal's window does the same. While another of the sessions is waiting on you, the
  count is in your theme's highlight color.
- **A session's state is named only when there is something to say**: Reviewing, Checking
  out, Claude working, Input needed, Review ready, Check on Claude, Failed or Stopped. An
  idle one says nothing; a dot before it means its terminal is running here.
- **What a session is**: for a review started here, how it was started ("Full review, with
  claude-fable-5-2 at high effort"). For a blank session, the name you gave it. For a session
  of yours from elsewhere, found on GitHub, connected or matched, the name Claude Code gives
  it: the one you gave it with `/rename`, else Claude's summary of it, else the first thing you
  asked. While sensitive pull requests are masked, a session on one, or whose folder, branch or
  name mentions an advisory (`ghsa`), says only how it was set up ("A session of yours").
- **The panel remembers the session you last had in front of you**, and shows it again when
  you come back to the pull request, the next day included. A session you start or connect
  counts as one you had in front of you. The row's button in the list still shows the session
  that matters most (see the table above), which can be another: click it and the panel shows
  that one, and remembers it.
- **Add another from the panel.** The list ends with **New review…**, **Blank session…** and
  **Connect a session you have…**. Each opens a dialog over the terminal: the same choices as
  the Claude panel has for a review, a name, model and effort for a blank session (see below), and the
  searchable list of your sessions for connecting one (see
  [Connecting a session you have](#connecting-a-session-you-have)). What you start or connect
  takes the panel's place at once. Esc, or Cancel, leaves the terminal as it was.
- **A session on other pull requests too is flagged.** Beside the button, an amber **⚠ Also on
  2 other PRs** opens the list of them. Choose one to carry the same session on in that pull
  request's Claude panel. It is one session in one terminal: what you type in one is in all.
- **The bar ends with what the session on show has cost, and its ⋯ menu.** The cost is
  "$1.84" as Claude Code reported it, or "~$2.10" where some of it is estimated; rest the
  pointer on it for how it was worked out. The menu opens with what is known of the session:
  where it stands, how it was set up, its cost worked out, why it failed or its review was not
  posted, and what Claude said at the end of its first pass. Under that are what you do with it
  now and then: **Post as a pending review** (for a review that drafted one), **Move to desktop
  app**, **End session**, and **Remove from this PR's list**. While a first pass runs, the bar
  has **Stop** instead. A review that never began is shown in the panel too, to say why.
- **Remove from this PR's list**, in the ⋯ menu, takes a session off that pull request's list only.
  Every other pull request it is on keeps it. Nothing that finds sessions brings it back to
  the one you took it off, neither GitHub naming it there nor `review-docket match`; connecting
  it there by hand does. A session taken off the last list it is on is forgotten, and its
  terminal ended. Take off a pull request's last session and its Claude panel is as it was
  before it had one, offering to start or connect one.

### Blank sessions

A blank session is Claude Code for a pull request with nothing asked of it: no profile, no
prompt, no first pass. Use one for anything that is not a review, such as having Claude draft
changes to a pull request you are reviewing. Start one from the Claude panel's list of
sessions, with **Blank session…**, or with the button of that name in the panel of a pull
request that has no session yet.

- **It has what a review has to work with.** The app checks the pull request out as it does for
  a review, and Claude Code starts in your notes folder with the checkout's files to read,
  change and run. As with a review, nothing else is taken from the checkout: not the hooks,
  skills or settings in its `.claude` folder.
- **It starts in the terminal, waiting for you**, once the checkout is ready. Claude Code asks
  before anything that needs your permission, as it always does; nothing runs unattended.
- **Its name** is the one you give it in the dialog, or "Work on widgets#7". It goes by that
  here and in Claude's own lists. Rename it with `/rename` in the session and the list follows.
- **Its model and effort** are the default profile's unless you choose others.
- **It is work on the pull request, not a review of it**, like a session `review-docket match`
  matched as work. It is no review in hand, and leaves the pull request in the lane the rules
  put it in.
- **It shares the review's checkout.** It cannot start while a review's first pass of the same
  pull request runs, and a later review leaves a checkout with changes in it as it found them,
  and says so. Changes Claude makes there are yours to commit and push, or to discard.
- **It cannot go to the desktop app** until you have asked it something here: until then
  Claude Code has no record of it to hand over.

### Sessions found on GitHub

A session need not start here to be on a pull request's list. When the description of a
pull request you open, or a review you post, has a line of its own naming the Claude Code
session that did the work, the app finds the session from that line:

```markdown
Session: `6db8e408-6e67-4b78-b1f3-04d3adb48dc6`
```

This app does not write that line. Claude does, when your own Claude Code setup asks it
to, and it can read the ID from `CLAUDE_CODE_SESSION_ID`, which Claude Code sets for every
command it runs. To have it, put something like this in `~/.claude/CLAUDE.md`:

```markdown
When you write the description of a pull request I open, or a review I will post, end it
with the Claude Code session's ID on a line of its own, in exactly this form:

    Session: `<session-id>`

Read the ID with `echo "$CLAUDE_CODE_SESSION_ID"`; if that is empty, leave the line out.
A pull request's description has only one Session line: when a later session pushes to
the pull request, put that session's ID in place of the old one.
```

The line can sit inside a collapsed `<details>` block, to keep it out of the way. Without
any of this, a session still gets on a pull request's list when it starts here, when you
connect it yourself, or when `review-docket match` finds it.

About every 30 seconds the app looks for that line in two places: the description of
each pull request you opened, and each review of yours, whether you have submitted it or
it is still pending. A session it names whose
transcript is on this machine joins that pull request's list, so
that you can carry it on in a terminal or the desktop app like any other. It runs where it
ran before, with the model its transcript names. A name copied from someone else's pull
request, or one for a session on another machine, finds nothing.

- **One session can belong to several pull requests.** A session that opened a whole stack
  is listed under each of them, as is a review started here that a later review names. Its
  Claude panel flags it: see [Several sessions on one pull request](#several-sessions-on-one-pull-request).
- **A found session is a session in hand**, as a review started here is, wherever it was
  named: in your own pull request's description, or in a review of yours, submitted or
  pending.
- **Its cost is an estimate** of its whole transcript, its helpers included, and grows as
  you carry it on.
- **Removing it from a pull request's list** keeps it off that one, though the pull request
  still names it.

### Connecting a session you have

In the desktop window, a pull request with no session to show still has a **Claude** panel.
It offers three things, as any pull request's Claude panel does in dialogs from its list of
sessions: a form to start a review with any profile, or with a model and effort you choose
(see [Profiles](#profiles)); **Blank session…**, which opens the same dialog as the list's to
start a [blank session](#blank-sessions); and a list of your Claude Code sessions on this
machine, the 20 most recently worked in, newest first, to connect one. What each is for shows when the pointer rests on its heading. The
list keeps itself current while you look at it: a session you start or work in elsewhere
comes to the top within a few seconds. The search box above it narrows the list as you type,
to the sessions with every word you give in their name, folder, branch or ID, and it looks
through all of your sessions, not only the 20 listed without a search, for the 20 latest
that match; `/` puts the keyboard in it, and `Esc` clears it. Each shows its name (the one you gave it
with `/rename`, else Claude's summary of it, else the first thing you asked), the folder
and git branch it works in, and when it was last worked in. One on the pull request's own
branch is marked, and so is one that is already another pull request's.

**Connect** makes the session one of this pull request's ("You connected it here", its
row's button says when you point at it), just as if its description named it: it counts as a review in hand,
and the panel carries it on in a terminal where it ran before, with the model it used.

- **It is read from Claude Code's own files**, the transcripts under `~/.claude/projects`
  (or `$CLAUDE_CONFIG_DIR/projects`), on this machine only. A helper's (subagent's)
  transcript is not listed, and nor are the app's own readings, which keep no transcript.
- **Sensitive ones are masked.** While sensitive pull requests are masked, a session on one,
  or one whose folder, branch or name mentions a security advisory (`ghsa`), shows only when
  it was last worked in, and a search finds it by its ID alone.
- **A session you removed** from a pull request's list comes back if you connect it: you
  asked for it by name.
- **Do not carry one session on in two places.** A session still open in another terminal
  or in the Claude desktop app should be ended there before you connect and resume it here.

### Matching the sessions you have

`review-docket match` connects your Claude Code sessions on this machine to the
tracked pull requests that have no session yet, where what a session did shows that it
belongs to one. It reads every session's transcript, once, a line at a time; for 170 sessions
that takes a few seconds. It means to be right when it connects one, and so it leaves out a
session that only mentions a pull request, in Claude's words or what a tool gave back. A
session matches a pull request by any one of three signs:

- **You named it**: its address (`https://github.com/owner/repo/pull/123`, or
  `owner/repo#123`) is in something you typed in the session, and nothing you typed there
  names another tracked pull request. A session about two of them is about neither one alone.
- **It opened it**: the session ran `gh pr create`, or a GitHub tool that creates pull
  requests, and what came back was the pull request's address. One that opened a stack
  matches each of its pull requests.
- **It worked on its branch**: the session was on the pull request's branch, in a folder named
  for its repository (a checkout of it, or a worktree inside one). Not the branch it merges
  into, nor `main` or `master`.

What Claude Code loads into every session alike, such as your `CLAUDE.md` and memory files,
and the notes, summaries and helpers' work it keeps beside the conversation, count as nothing
you typed and nothing the session did.

It connects what it matches at once, and says what it connected and why. `--dry-run` says
what it would connect and connects nothing. Sensitive pull requests are listed as
`(sensitive)`, with their sessions' titles hidden, unless you add `--show-sensitive`.

Each match is a review of the pull request or work on it, and the command says which:

- **Work on it**: the session opened the pull request, or the pull request is yours (you do
  not review your own). Work is not a review in hand: it leaves the pull request in the lane
  the rules put it in.
- **A review in hand**: any other match, a session about someone else's pull request. Like one
  you connect yourself, it moves the pull request from Not started or Stalled to Your turn
  while the session has been worked in lately. Being on the pull request's branch does not
  make a session work: a reviewer checks the branch out to try it.

A matched session's ⋯ menu, in the pull request's Claude panel, says it was "matched to this
pull request from what the session says", and, for work, "as work on it, not a review of it".
Each run judges the sessions it matched before again, and changes one whose kind it now judges
otherwise. To undo a wrong match, choose **Remove from this PR's list** there: a session you
took off a pull request's list is not matched to it again, by this or anything else but your
connecting it there by hand.

### Profiles

A profile is one way of starting a review: a prompt, a model, an effort level, the skills
to use, and how the unattended first pass treats permissions.
[`config.example.toml`](src/review_docket/config.example.toml), which `init` copies,
documents every setting. The Claude panel's review form lists your profiles, each with
its model and effort. For one review with another model and effort, choose **Other model and
effort…** and then both of them: it is your default profile's review, its prompt, skills and
permissions, with the model and effort you chose.

### Cost

The first pass reports its exact cost when it ends, as Claude Code computes it. While it
runs, and for any turns you take later, in a terminal or in the desktop app, the figure is an estimate from
token counts and list prices, and is marked with a "~". Prices for current models are built
in; add or correct one under `[prices]`. `max_budget_usd` on a profile stops a first pass
that reaches that amount.

### Things to know

- **The first pass is unattended.** Nobody is there to approve anything, so the profile's
  `permission_mode` decides what Claude may do. Running a pull request's tests means running
  its author's code on your machine.
- **Sessions start in your notes folder, not in the checkout.** Claude Code runs the hooks
  in a folder's own `.claude/settings.json` without asking when it is started there
  unattended. Starting beside the checkout instead means a pull request cannot bring its
  own hooks or instructions. (Checked with Claude Code 2.1.335.)
- **The checkout is given as files, not as a folder to trust.** Claude Code's `--add-dir`
  also loads the skills, commands and agents it finds in the folder it adds, and those can
  run commands. In a terminal it asks before it does, every time; unattended, it loads them
  without asking. A pull request's author decides what is in its checkout, so the app
  names the checkout under `permissions.additionalDirectories` instead, which gives the
  session the files and nothing else. If you want a repository's own skills in a review,
  start Claude Code in a checkout of it yourself and trust it there. (Checked with Claude
  Code 2.1.346.)
- **A terminal keeps the first pass's settings; the desktop app does not keep them all.**
  The model and name carry over to the desktop app, but effort and permission mode do not:
  turns you take there use its own settings.
- **Checkouts are never overwritten.** A checkout with uncommitted changes or commits of
  its own is left where it is, and the review is told so.
- **Checkouts take space.** Each one is a full working tree (about 150 MB for
  openedx-platform). Delete folders under `checkouts/` in `data_dir` when you are done with them;
  they are made again when needed.
- **Sessions belong to one machine.** The notes folder can be shared between machines; the
  list of sessions cannot.
- **Removing a session from the list** only forgets it here. The Claude session, its
  transcript and its notes stay, and a pull request that names it does not bring it back.

## How it finds things

- **Tracked pull requests**: open ones where a review is requested from you or a team you
  are on, ones you have reviewed or commented on, ones you wrote, and everything in the
  repositories and epics you watch.
- **Epics**: an epic is any issue that has sub-issues, whatever its labels. A pull request
  belongs to an epic when an issue it is linked to sits under that epic. Formal links
  ("Closes #12", the Development sidebar) are preferred; mentions in either direction are
  used when there is no formal link, and are marked as inferred.
- **Stacks**: GitHub's native stacks, pull requests that target another pull request's
  branch, "depends on #12" style phrases in descriptions, and cross-repository pairs that
  mention each other.
- **Security advisories**: GitHub gives an advisory a private fork to work out its fix in,
  and names the fork for the repository and the advisory (`owner/repo-ghsa-xxxx-xxxx-xxxx`).
  A pull request belongs to the advisory whose fork it is in. One that only names an
  advisory in its title or description does not.

**Group by**, above the lanes, gathers each lane's rows under any of these, or by label or
repository. Grouped by advisory, a fix and its backports sit together under the advisory's
ID and the repository it is for, and everything that is not security work comes after.

## Where things are kept

The configuration file is `~/.config/review-docket/config.toml`, or wherever `--config` or
`REVIEW_DOCKET_CONFIG` says. Everything else is in three folders, which `[paths]` and
`[sessions]` can move. Relative paths there are read from the configuration file's folder.

| Folder | Holds | Leaves this machine? |
|---|---|---|
| `data_dir`, by default `~/.local/share/review-docket/local/` | The cache of GitHub data, with Claude's readings; the app's clones and pull request checkouts; the list of Claude sessions and the logs of their first passes; the desktop window's browser profile, with its GitHub sign-in; and, for sensitive pull requests, your pins, lane changes and review notes | Never |
| `state_dir`, by default `~/.local/share/review-docket/shared/` | Your pins and lane changes for all other pull requests, one small file each | Meant to be shared between your machines (not automated yet) |
| `notes_dir` | Review notes and drafts for all other pull requests | Yours to share; a git repository works well |

When `XDG_DATA_HOME` is set, the two defaults are under `$XDG_DATA_HOME/review-docket/`
instead.

## Sensitive pull requests

Pull requests in private repositories (and any repositories you list under `[sensitive]`)
are treated as sensitive. Nothing about them is written to `state_dir`, not even their names.
The web app and `list` hide both the repository and the title unless you ask to see them,
because the name of an advisory fork is itself a disclosure. On the command line that is
`--show-sensitive`. In the web app it is the eye on the top bar, beside Sync now, which is
there while anything is masked: struck through while names are masked (rest the pointer on it
for how many), and open and outlined while they are shown. Click it to switch between the two. Set `track = false` under `[sensitive]` on a
machine that should not fetch them at all.

Grouping by advisory keeps to the same rule. While names are masked, each advisory's group
is headed "Security advisory 1", "Security advisory 2" and so on, and nothing in the page
carries the advisory's ID. An advisory has the same number in every lane.

A masked row's GitHub link still opens the pull request's own page. It goes by way of this
app (`/pr/<id>/github`), which sends the browser on, so that the address shown when the
pointer rests on the link does not name the repository either.

Claude reads the conversations of sensitive pull requests only when `sensitive = true` is
set under `[ai]`. The readings stay in `data_dir`, and while names are masked the page shows
where a reading put the pull request but not what it said.

A Claude review of a sensitive pull request works the same way, with three differences:
it starts in a notes folder inside `data_dir` (`sensitive_notes_dir`) rather than in the one
you share, its session name leaves out the pull request's title, and while names are
masked the page shows its state and cost but not what Claude is doing.

The web app listens on the loopback address only, refuses requests addressed to any other
host name, and refuses writes that come from another site.

## How the Claude integration works

Checked against Claude Code 2.1.335 on Linux. `claude.py` holds all of it.

- **Start**: `claude -p --session-id <uuid> --name ... --model ... --effort ...
  --settings '{"permissions": {"additionalDirectories": ["<checkout>"]}}'` starts a
  session under an ID the app chooses, using the Claude Code login on the machine. The
  prompt goes in on standard input. The process is detached, so a review keeps running if
  the web app is restarted, and is picked up again from its log.
- **Cost**: the run's JSON stream ends with `total_cost_usd`.
- **Post the review**: when a first pass ends, the app reads the file it wrote and posts it
  through GitHub's GraphQL API, signed in as the GitHub command-line tool is:
  `addPullRequestReview` with no `event`, which is what leaves a review pending, and then
  `addPullRequestReviewThread` for each comment (`pending.py`).
- **Carry on in a terminal**: `claude --resume <uuid> --model ... --effort ...
  --permission-mode ...`, with the same `--settings`, runs on a pseudo-terminal that the app's
  server holds (`terminal.py`). A page draws it with [xterm.js](https://xtermjs.org),
  which is shipped in `static/vendor/xterm/`, and a WebSocket carries the output one way
  and the typing the other. The socket is refused to any page that is not this app's own.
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

The link format and the transcript format are not documented, so they may change. Both are
read defensively: if either stops working, sessions still start and finish, and only the
jump back or the live state after hand-off is lost.

## Development

```bash
uv run pytest
uv run ruff check src tests icons
```

The tests point `XDG_CONFIG_HOME` and `XDG_DATA_HOME` at temporary folders
(`tests/conftest.py`), so they never read your configuration or write to your data. The
desktop window's tests are skipped unless the `desktop` extra is installed
(`uv sync --extra desktop`). Ruff checks a fixed set of rules, listed in
`pyproject.toml`, so that a newer ruff does not bring new ones with it.

Commit messages follow [OEP-51](https://docs.openedx.org/projects/openedx-proposals/en/latest/best-practices/oep-0051-bp-conventional-commits.html),
Open edX's conventional commits: `feat: …`, `fix: …`, `docs: …` and the rest. On GitHub,
CI runs ruff and the tests on Python 3.11 to 3.14 (`.github/workflows/ci.yml`), and checks
a pull request's commit messages with the workflow every Open edX repository uses
(`.github/workflows/commitlint.yml`).

| Module | Job |
|---|---|
| `sync.py`, `queries.py`, `github.py` | Fetch from GitHub into the cache (`db.py`) |
| `refs.py`, `grouping.py` | Find references in text; work out epics, stacks and security advisories |
| `status.py` | The lane rules, and how far a reading may change them |
| `ai.py` | What Claude is shown, how it is asked, and the pass that keeps readings current |
| `state.py` | Pins and lane changes, split between the shared and local stores |
| `checkout.py` | Check a pull request out without touching your own clones |
| `claude.py` | Run Claude Code, read its output and transcripts, estimate cost, hand over to the desktop app |
| `sessions.py` | The list of review sessions, and the manager that starts and watches them |
| `pending.py` | Read the review a first pass drafted, and post it to GitHub as a pending review |
| `terminal.py` | Claude Code on a pseudo-terminal, for the terminal beside the list |
| `views.py` | Shape all of that for display |
| `web.py`, `templates/`, `static/` | The web app |
| `desktop.py` | The desktop window: the list, with a pull request's panels beside it (GitHub, its review's terminal, its details) |
| `launcher.py` | The entry in the desktop's list of applications |
| `config.py`, `config.example.toml` | Find, read and check the configuration; the example `init` writes |
| `doctor.py` | Check this machine's setup for `review-docket doctor` |
| `cli.py` | The `review-docket` command |

`icons/` holds the drawings the app's icon is made from: a full one, and a simpler one for
48 pixels and under. The window, the launcher and the pages' favicon all use the files that
`icons/build_icons.py` makes from them in `src/review_docket/static/icons/`. After changing
a drawing, run `uv run --extra desktop python icons/build_icons.py` and commit what it
writes there. It also makes a Mac app-bundle icon in `icons/macos/`, which is not committed
because nothing uses it yet.

## License

Review Docket is licensed under the [Apache License, Version 2.0](LICENSE). It ships
[xterm.js](https://xtermjs.org) in `src/review_docket/static/vendor/xterm/`, which is under
the MIT license that comes with it there.
