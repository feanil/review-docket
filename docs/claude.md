# Claude in Review Docket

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
- To take one out of Ready to merge, it must be fully sure that someone said to wait for
  another reviewer or for something outside the review, which moves it to Blocked, or that
  someone asked you something, which makes it your turn. Reviewers who are still asked are
  not by themselves a reason to wait. A reading that the author has the next move leaves it
  in Ready to merge, since merging is the author's move.
- It cannot undo a plain fact: a review you started and never submitted, failing checks
  or conflicts on your own pull request, a label that says blocked.
- It never starts a review for you. An unstarted pull request stays in Not started unless
  it is blocked; if the author says it is not ready, the row says so.
- A stalled pull request comes back to Your turn only when the reading says it is waiting
  on you, and is at least as sure of that as the rules were of where it stood. (It still
  says how long it has been quiet.) A review you never began comes back to Not started
  instead. One waiting on anyone else stays stalled, and the reading only says what it has
  been waiting on.
- A reading is of the pull request as it stood. Once the pull request changes, the old
  reading is dropped until Claude has read it again.

**Cost.** Each call runs Claude Code with no tools, in its safe mode, with the login already
on the machine. With `model = "sonnet"` a reading costs about one cent, so a first pass
over 60 pull requests is under a dollar, and later passes only read what changed.
`haiku` costs about a twentieth of that, but writes at more length and claims more
confidence than it should. `review-docket read` prints what a pass cost and the total so far,
and History says what each day's readings came to, beside the date.

**A daily budget.** Once a day's readings have cost `daily_budget_usd` under `[ai]` ($5 by
default), Claude stops reading until the next day, where you are, and the list's top bar
says "Reading stopped" in amber. The panel it opens says why: "Claude could not read:
today's readings have cost $5.01, and the daily budget is $5.00." Pull requests that changed meanwhile are read the next day. A
reading's cost is known only once it answers, so the readings already under way finish,
and the day can go over by what at most `parallel` readings cost. Failed readings count, as
they do in History. `review-docket read` keeps to the same budget, and
`review-docket read --dry-run` says what the day has cost so far. Set it to 0 for no limit.
The setting is read when Review Docket starts, so raising it takes effect when you start
the window or `serve` again.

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
request's Claude panel, where you can choose a model and effort yourself. Above them, a box
for each environment you have set up gives the review that environment as well (see
[Environments](#environments-your-own-clones-and-development-environment)). Choosing one:

1. checks the pull request out, in a clone of the app's own in `data_dir`;
2. starts a Claude Code session in your notes folder, with the checkout's files to work on,
   and gives it the prompt from the profile;
3. runs that first pass in the background, with the model and effort the profile names;
4. posts the review that first pass wrote to the pull request, as a pending review.

The row shows what is happening, and in the desktop window the pull request's **Claude**
panel shows it at once. Click the row's session button, or bring the panel to the front, to
watch the first pass as Claude works. When it ends, the row turns to **Review ready**, and the same
panel carries the session on in a terminal beside the list. The row stays **Review ready** until
you look at it (see [What counts as looking](#what-counts-as-looking)).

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
| Review ready | The first pass finished, and you have not looked at it yet. |
| Working | You carried the session on, and Claude is mid-turn. |
| Input needed | Claude asked you something and is waiting for your answer: a question, a plan to approve, or, in the Claude desktop app, a turn it ended saying its work cannot go on until you answer. A turn that ends on an offer, such as "Commit this?", is not one. |
| Stuck? | Claude was mid-task but has written nothing for three minutes. It may be waiting for an approval. If you know it is not (it finished, or you closed it), **Not stuck** in the Claude panel's bar sets it back to Idle until Claude next writes. Claude Code compacting a session while it sits idle does not count as Claude writing. |
| Finished | You carried the session on, and Claude has finished a turn you have not looked at since. A turn taken in the Claude desktop app never shows this: the desktop app marks what you have not read there itself. |
| Idle | The session is there to carry on, nothing is going on in it, and there is nothing new to look at: you have looked at what Claude last finished, it is a blank session, it is a session of yours from elsewhere, or you said one that read Stuck? was not. Point at it to see which. |
| Stopped, Failed | Nothing is waiting. Click a failed one for why. |

Review ready, Input needed and Finished are in your theme's highlight color, and count
toward "ready for you" over the list. When a pull request has several sessions, the row shows one
that is in motion first, then one that is waiting on you or that you have not looked at, then the
newest.

A dot before the label means the session is running in a terminal here now. Beside the button
is what all the pull request's sessions have cost together: "$3.20" as Claude Code reported it,
"~$3.20" where some of it is estimated. A session on several pull requests counts toward each.

**In the desktop window, the Claude tab says it too,** for the session the row shows, so you can
tell from GitHub or the details when to switch. A mark before the tab's name pulses while Claude
is at work (Checking out, Reviewing, Working). It is a dot in the row's highlight color for
Review ready, Input needed and Finished, an amber ring for Stuck?, and a red dot for Failed. Idle
and Stopped have none. While you can see the Claude panel, it does not pulse, since the terminal
shows Claude at work. Point at the tab for the row's words. The tab hears of a change within a
few seconds while a session is at work, and within 15 seconds otherwise.

### Your notes in a review

The notes you keep in a pull request's Notes panel (see
[Your notes](using.md#your-notes)) are a file in the same folder as Claude's own notes for it,
`pr-<number>-my-notes.md`, with a name like the ones Claude is asked to give its own. So
every review's prompt ends, after the profile's prompt and before what any environment adds,
with a line that says where they are, that Claude may read them, and that it must not change
them. Ask in the terminal, "what do you make of my notes?", and it knows where to look. A
profile's prompt can name the file itself as `{notes_file}`.

The line is a request, not a lock: a session in the notes folder can still write to the file.
If it does while the Notes panel is open, the panel shows its version when you next come
back to it, or, if you had typed since, asks which to keep.

### What counts as looking

Review ready and Finished say that Claude has finished something you have not seen.
They clear once you look at the session, which means one of these:

- **Its terminal here has the keyboard**: you click into it or type in it, or click the row's
  session button or press `c`, which shows the session and puts the keyboard there. In a browser,
  the terminal's window has to be the one in front.
- **You open it in the Claude desktop app**, with **Open in desktop app** or **Move to desktop
  app**. A turn taken there clears by itself as it ends, since you are there to see it.

A terminal that is only on screen does not count. The Claude panel starts the terminal by itself
when a first pass ends, if the panel is on show then, and that can be beside the GitHub panel you
are reading, or in a window behind another app, with nobody looking at it. A turn that ends while
you are in its terminal is seen as it ends.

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
  answer. A turn that simply ends turns the row from Working to **Finished**,
  or to **Idle** if you are in its terminal as it ends, or took the turn in the desktop app.
- **The session keeps running when you look elsewhere.** Switching to another row, or
  bringing another tab in front of the terminal, hides it and nothing more. Reloading it, or
  its pane being closed to make room, joins the same process again. It ends when you choose
  **End session** in its ⋯ menu, or when Claude Code exits.
- **It keeps running when you close the app.** Claude carries on, mid-turn or waiting for
  you, and when the app starts again the session is still in its terminal, with what it
  printed while the app was closed. A session you leave that way runs until you end it, so
  end the ones you are done with. Logging out or shutting the computer down does end it; the
  session itself is kept, to resume. In the desktop window the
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
  it, Ctrl+W, F5 and Ctrl+R included. Shift+Enter starts a new line, Ctrl+Shift+C copies what is
  selected, and Ctrl+Shift+V pastes. Click the list to use its keys again. On a Mac, ⌘C
  copies, ⌘V pastes, keys with Control are Claude Code's, and ⌘W still closes the
  panels: see [On a Mac](using.md#on-a-mac).
- **Its zoom is its own.** Ctrl with + or − while a terminal is on show sizes the
  terminals only, and is remembered like the others.
- **Light or dark, as the desktop is.** The terminal follows the desktop from light to dark
  and back, and so does Claude Code, which colors its text for one or the other: a session
  opened in a terminal here starts with Claude Code's own theme set to `auto`, for that
  session alone. What Claude Code printed before a change may keep the colors it was printed
  in. A terminal that was running before you updated the app goes light with the desktop,
  but Claude Code in it keeps your own theme, which may be hard to read on light, until you
  end the session and open it again. To keep the terminal dark or light whatever the
  desktop, set `terminal_theme = "dark"` or `"light"` under `[sessions]`; Claude Code then
  uses your own `/theme`, so match it.

### Several sessions on one pull request

A pull request can have as many Claude sessions as you like: reviews started here, blank
sessions, sessions GitHub names, and sessions you connect. Its Claude panel shows one at a
time. The bar over the terminal is one line: the list of them, as wide as the line allows,
then what the session on show has cost, and its ⋯ menu. While the session on show reads
Stuck?, a **Not stuck** button comes before the cost: rest the pointer on it for how long
Claude has been silent, and click it to set the session back to Idle. It shows Working again
as soon as Claude writes in it.

- **The list's button names the session on show**, and how many sessions the pull request
  has. Choose it for the list of them, newest first, each with what it is, when it was last
  worked in, and the start of its ID. Choose one and the panel shows it instead. In a browser,
  the terminal's window does the same. While another of the sessions is waiting on you, the
  count is in your theme's highlight color.
- **A session's state is named only when there is something to say**: Reviewing, Checking
  out, Working, Input needed, Review ready, Finished, Stuck?, Failed or
  Stopped. An idle one says nothing; a dot before it means its terminal is running here.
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
  the Claude panel has for a review, a name, model, effort and environments for a blank
  session (see below), and the searchable list of your sessions for connecting one (see
  [Connecting a session you have](#connecting-a-session-you-have)). What you start or connect
  takes the panel's place at once. Esc, or Cancel, leaves the terminal as it was.
- **A session on other pull requests too is flagged.** Beside the button, an amber **⚠ Also on
  2 other PRs** opens the list of them. Choose one to carry the same session on in that pull
  request's Claude panel. It is one session in one terminal: what you type in one is in all.
- **The bar ends with what the session on show has cost, and its ⋯ menu.** The cost is
  "$1.84" as Claude Code reported it, or "~$2.10" where some of it is estimated; rest the
  pointer on it for how it was worked out. The menu opens with what is known of the session:
  where it stands, how it was set up, when it started, its cost worked out, and why it failed
  or its review was not posted. Under that are what you do with it now and then: **Post as a
  pending review** (for a review that drafted one), **Move to desktop app**, **End session**,
  and **Remove from this PR's list**. While a first pass runs, the bar has **Stop** instead. A
  review that never began is shown in the panel too, to say why.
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
- **It can be given environments**, as a review can: the same boxes under **Using**, none ticked
  to begin with (see [Environments](#environments-your-own-clones-and-development-environment)).
  It gets their folders and their tools, and since it has no prompt, what an environment's
  `prompt` says goes on the end of Claude Code's system prompt instead, filled in the same way.
  The app gives it again each time the session's terminal starts, as the environment is set
  up then.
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
  pending. One named in your own description moves the row but leaves its status as the
  rules give it, since where the session was found says nothing about where the pull
  request stands.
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
[`config.example.toml`](../src/review_docket/config.example.toml), which `init` copies,
documents every setting. The Claude panel's review form lists your profiles, each with
its model and effort. For one review with another model and effort, choose **Other model and
effort…** and then both of them: it is your default profile's review, its prompt, skills and
permissions, with the model and effort you chose. Whichever you choose, the form's
environment boxes add what they give on top.

### Environments: your own clones and development environment

A review sees two folders: your notes folder, where it starts, and its pull request's
checkout. Two settings let it see and run more:

- **An environment**, under `[environments.<name>]`, is something a review can be given on
  top of its profile, whichever profile that is. It names folders to work on (`add_dirs`),
  tools to use without asking (`allowed_tools`), and a `prompt` that is added after the
  profile's, with the same placeholders. Each environment is a box under **Using**, in a
  row's **Review ▾** list and in the Claude panel's review form. None is ticked to begin
  with, and you can tick more than one. A [blank session](#blank-sessions) can be given
  them too. The app knows nothing about any environment but what you write there.
- **`checkouts_by_repo` under `[sessions]`** gives a repository's checkouts a folder of their
  own, with each pull request in `pr-<number>` inside it. Put it where a development
  environment can see it. The checkout is still made from the app's own clone, and the
  clone of yours that holds the folder is not touched. That clone must ignore the folder,
  though, or the pull request's files show there as yours to commit. `review-docket doctor`
  checks that it does. This setting is about where checkouts go, so it holds for every
  review of the repository, given an environment or not.

An environment's folders are given the way the checkout is: Claude can read, change and
run what is in them, and Claude Code loads nothing from them, no skills, hooks or
settings. A review does not start if one of them is missing. A terminal that carries the
session on has the same folders and tools, as the environment is set up then, and the
session's menu says which environments it was given.

A pull request checked out before its repository had a folder of its own stays where it
was, because git checks a branch out in one place at a time, and the session is told so.
Delete the old checkout, and the next review makes a new one in the folder.

For example, a Tutor development environment's LMS and CMS containers mount your
openedx-platform clone at `/openedx/edx-platform`, and openedx-platform's `.gitignore`
already ignores `.claude/`. With the clone in `~/src/edx-platform`:

```toml
[sessions]
notes_dir = "~/reviews"
checkouts_by_repo = { "openedx/openedx-platform" = "~/src/edx-platform/.claude/review-docket" }

[environments.tutor]
label = "Tutor"
add_dirs = ["~/src"]
allowed_tools = ["Bash(docker ps *)", "Bash(docker exec *)"]
prompt = """
A Tutor development environment is running here. Its LMS and CMS containers,
tutor_dev-lms-1 and tutor_dev-cms-1, mount my openedx-platform clone at
/openedx/edx-platform. When this pull request is to openedx/openedx-platform
(this one is to {repo}), its code is at
/openedx/edx-platform/.claude/review-docket/pr-{number} inside them. To try it
against the courses loaded there, run it from that folder, as in
docker exec -w /openedx/edx-platform/.claude/review-docket/pr-{number} tutor_dev-lms-1 ...:
its tests, a Django shell, or Django's test Client with force_login, which sends
requests through the pull request's views. The servers at local.openedx.io run my
clone's code, not the pull request's. Do not run migrations: the database is the
one I work with. Change nothing under ~/src but this checkout.
"""
```

Then tick **Tutor** as you start a review with any profile, or with another model and
effort. Each review has a folder of its own in the containers, so reviews of different
pull requests can use the environment at once. Some things to know about it:

- **Tick it only for code you would run yourself.** Running a pull request in Tutor runs
  its author's code in containers that can write to your clone, `.git/hooks` included, and
  a hook put there runs on your machine the next time you use git in that clone.
- **The running servers still run your clone.** Requests to the LMS and Studio at
  `local.openedx.io` go through your clone's code. Django's test Client, run from the pull
  request's folder, goes through the pull request's code, against the same courses.
- **What the pull request needs installed is not installed.** One that changes requirements
  or adds entry points, such as a new XBlock, needs those in the containers before its code
  runs as it will once merged.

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
  openedx-platform). Delete folders under `checkouts/` in `data_dir`, or in a repository's own
  folder from `checkouts_by_repo`, when you are done with them; they are made again when needed.
- **Sessions belong to one machine.** The notes folder can be shared between machines; the
  list of sessions cannot.
- **Removing a session from the list** only forgets it here. The Claude session, its
  transcript and its notes stay, and a pull request that names it does not bring it back.

## Your Claude usage

With Claude on, for readings or for reviews, the list's top bar has a dial after Sync now:
how close you are to the limits of your Claude plan. Closed, it gives no figures. While every
limit is under 75% it keeps out of the way, as the buttons beside it do. From 75%, where
Claude Code first warns you, the dial and its outline turn amber, and at a limit they turn
red. A screen reader hears the same in words: "Claude usage, close to a limit".

Choose the dial for the figures. Each limit has a line: the 5-hour window, the week across
all models, and a model's own weekly limit, such as Fable's. Each says how much of it is
spent and when it resets: "Resets 2:10 pm, in 1 h 12 min". Under them it says whether extra
usage is allowed and in use. A spinner at the panel's top right turns while a check is under
way. If a check fails, the panel says why and when the figures it shows are from. Esc, or a
click anywhere else, puts it away.

**Where the figures come from.** Claude Code gives them after each answer in a headless
run, and the app takes them from two:

- **A review's first pass**, whose output the app reads anyway, brings them for nothing.
- **A check**, made each time you open the dial: one tiny run on Haiku, with no tools, none
  of your settings and a one-word answer. It costs about 870 tokens, $0.0002 at list
  prices, too little to move the figures. The dial shows the figures it has at once, and the
  check's a second or two later. A check made less than a minute before stands, so opening
  the dial again soon after makes no other. While the app syncs in the background, a check
  also follows a sync when the newest figures are more than five minutes old: at most one
  every ten minutes with the default `sync_minutes`, and only while the app is open.

**What brings no figures.** Sessions in a terminal beside the list, sessions in the desktop
app, and Claude used anywhere else all count against your limits, and the next figures
include them. But they bring none themselves: only the next first pass or check here does,
and opening the dial makes a check.

**A model's own limit is named by the runs that use it.** Claude Code gives that limit an
id, not a model's name. A run on the model it belongs to, such as a first pass on Fable,
gives the name. When the app starts with a limit that has no name, it looks through the logs
of earlier first passes, newest first, for one that used it. It does so in the background,
so the app starts at once and the limit shows as "Week, one model" until a name is found.
A name found is kept in `claude-usage.json`, and the logs are not looked through for it
again.

**Things to know**

- When no 5-hour window is running, a check starts one, as any message to Claude would.
- Signed in with an API key, there are no plan limits. A check that gives no figures says
  so, and checks stop following syncs.
- The figures, and the names learned for each model's limit, are kept in
  `claude-usage.json` in `data_dir`, so the dial has its color as soon as the app starts.
- How Claude Code gives the figures is not documented. See
  [How the Claude integration works](claude-integration.md).
