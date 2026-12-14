# Using Review Docket

## The desktop window

`review-docket app` opens Review Docket as a window of its own. Choose a row's title (or
press `Enter` on the row) and that pull request opens on the right, and its row is selected.
Drag the divider to give either side more room; the window remembers its size and the
divider's place. The list keeps the width you left it at, so if the window opens narrower
than it was then (put back from maximized, say, or narrowed while the list had it to
itself), the first pull request you open widens it again, as far as the screen allows, to
give the panels their room. A maximized or full-screen window is left as it is. Choose the
cross at the top right of the panels, or press Ctrl+W, and the list has the window to itself
again.

**The window opens as you left it.** The pull request that was on the right when you last
closed the window is there again, with the same panel in front, the divider where it was,
and its row selected. Its pages load afresh, its GitHub panel on the page you left it on,
and the keyboard starts in the list, as it always does. The first time you open the
window, or if that pull request has left the list since (merged or closed, say), the
window opens with the list alone. Which pull request it was is kept with the window's
size, under `desktop/` in `data_dir`, on this machine only.

**Each pull request has four panels of its own** on the right, as tabs of one place to
begin with, in this order, with GitHub in front:

| Panel | What it shows |
|---|---|
| GitHub | The pull request's page on GitHub. |
| Claude | Its Claude review: the first pass as Claude works, then the session carried on in a terminal. See [Watching the first pass](claude.md#watching-the-first-pass) and [Carrying a review on](claude.md#carrying-a-review-on) below. Before it has one, the panel offers to start a review or a blank session, or to connect a session you already have: see [Connecting a session you have](claude.md#connecting-a-session-you-have). A pull request with several sessions has a list of them over the terminal, to switch between them or to start or connect another, or start a blank session: see [Several sessions on one pull request](claude.md#several-sessions-on-one-pull-request) and [Blank sessions](claude.md#blank-sessions). |
| Details | Where it stands and why, Claude's reading, and its recent activity. Its Claude sessions are the Claude panel's. |
| Notes | Your own notes on it, in plain text or Markdown, saved as you type: see [Your notes](#your-notes) below. |

No panel can be closed, and every pull request has all four. To read the code and talk to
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

**To put them back as they started**, choose **Reset tabs**, the button near the right end of the
strip, before the cross: a window with three tabs along its top and an arrow going round. The pull request's panels
become tabs of one place again, GitHub, Claude, Details and Notes, with GitHub in front, and the
arrangement you had for it is forgotten. Each panel's page stays as it was, and other pull
requests keep their own arrangements.

No panel can be dragged out of the window into one of its own. Let go of one outside the
window and it stays where it was. On Wayland the drag stops at the window's edge instead: the
docking library would otherwise turn a drag that leaves the window into a window of its own.

A pull request whose panels you arranged before the Notes panel was added gets it as the
last of the tabs in GitHub's place. The rest stay as you left them.

The button at the far left of the strip, a window with its side pane, hides the list to give
the panels its room, and brings it back; so does **F9**, as for a sidebar in GNOME's own apps
(⌃⌘S on a Mac: see [On a Mac](#on-a-mac)).
That one is for the whole window. The list is always on show when the window opens, and comes
back when you close the panels, since there would be nothing else to show.

**To give the list the whole window**, choose **Close panels**, the cross at the far right of
the strip, or press Ctrl+W. It puts the panels away, and the list comes back if you had hidden
it. Nothing is closed: the pull request keeps its pages and their arrangement, as when you
choose another row, so a half-written comment on GitHub is still there. Choose a row and the
panels come back, with the divider where it was. Put the panels away before you quit, and the
window opens next time with the list alone.

**The strip says where the pull request stands**, as its row in the list does, so you can
still see it with the list put away: in bold, why it is where it is ("You started a review
4 days ago and have not submitted it."), and then in words how long it has waited and when
anyone last acted ("Waiting on you for 4 days, last updated 3 days ago"). With little room
the first is cut short before the second; rest the pointer on either for all of it. A pull
request you only watch has binoculars before the first, as its row does. It asks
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
  `d` with its details in front, and `n` with your notes in front (and the keyboard in them).
  Moving up and down the list with `j` and `k` does not change what is on the right; `Enter`
  does, with the panel you were last in at the front.
- **Twenty pull requests keep their panes** (`keep_open` under `[desktop]`). Open a
  twenty-first and the panes of the one you have not looked at for longest are closed. Each
  GitHub page is live and takes a few hundred megabytes. A review in a terminal carries on
  without its pane.
- **Panes last as long as the window.** Quit the app and they are gone; what you had
  submitted to GitHub is of course kept there. The arrangements stay, and the pull request
  on show opens again next time, with fresh pages.
- **A GitHub panel opens again on the page you left it on** once its pane is gone: closed
  to make room for others, or gone with the window. Leave a pull request on its files, say,
  and that is where its GitHub panel opens next time, even after a restart. The page loads
  afresh, with nothing to go Back to, and Home still takes it to the pull request's own
  page. One left on that page has nothing to remember. The pages are kept with the
  arrangements, for the 400 pull requests you looked at last.
- **A link to one comment** (in a pull request's details) brings its GitHub panel to the front
  and takes it to the comment. Nothing else moves a GitHub page that is already open.
- **What you do in a GitHub panel shows in the list a few seconds later.** Review a pull
  request there, comment on it or merge it, and once the panel has sent GitHub nothing more
  for four seconds, the window has that one pull request fetched again, without waiting for
  the next sync. Its row moves to the lane it now belongs in, or leaves the list once it is
  merged or closed. The window notices only that the page sent GitHub a change, not what it
  was, so anything else that does, such as a reaction or previewing a comment, has it
  fetched again too. A pull request that is not in the list is not fetched: if what you did
  puts it there, the next sync adds it.
- **It needs an optional extra.** Qt's web view is about 700 MB, so it is not installed by
  default. Installing `review-docket[desktop]` brings it, with the docking library; in a
  clone, `uv run --extra desktop review-docket app` installs it the first time. That
  library's build is made for one release of Qt, so the extra holds Qt at that release
  (6.12.0 at present) until the library catches up.
- **The GitHub panels have their own sign-in.** Sign in to GitHub in one of them once. The
  sign-in is kept under `desktop/` in `data_dir`, on this machine only; delete that folder to
  sign out.
- **Back, forward, reload and home** for the GitHub panel are above it (Alt+Left, Alt+Right,
  F5 or Ctrl+R, Alt+Home), with its address. **Home** takes it back to its pull request's own page,
  wherever you have wandered from it. **Open in browser**, the box with an arrow going out of
  it, after the address, hands the page to your usual browser. The keys are the panel's only
  while you are not typing in a terminal, where every key is Claude Code's, or in your notes,
  or reading the details. Ctrl+W closes the panels from anywhere but a terminal.
- **The address can be typed in**, as in Chrome. Click it, or press Ctrl+L, and all of it is
  selected, ready to type over. Enter goes to what you typed (`https://` is added if you left
  it off), and Escape puts back the page's own address. Only web pages are opened from it:
  words that are not an address stay there for you to fix.
- **Ctrl+F finds in the GitHub page**, in a box at its top right. It finds as you type,
  ignoring case, and says which match you are on and how many there are. Enter and
  Shift+Enter (or the box's arrows) go to the next match and the one before, and Escape
  closes it. Ctrl+F and Ctrl+L belong to the GitHub panel only while the keyboard is in it, so
  they do nothing in the list, a terminal or the details. Moving to another pull request
  closes the find box.
- **Zoom is remembered.** Ctrl with `+` or `-` (or Ctrl and the mouse wheel) zooms the side
  you last clicked in, and Ctrl+0 puts it back. A pinch on a touchpad zooms the side it is
  over the same way, rather than magnifying the page until its next load. The list has one
  zoom, and the GitHub panels, the terminals, the details and the notes each share another. All are
  saved as you change them and are there the next time you open the window.
- **It serves itself, and only while it is open.** The window runs the web app on a thread
  of its own, and quitting stops it, and any reading Claude is doing, which picks up again
  in a later pass. Claude sessions carry on: a review whose first pass is still running, and
  a session in a terminal, mid-turn or waiting for you. The window takes them up again the
  next time it opens.
- **It takes over from `serve`.** A `review-docket serve` left running over the same data,
  on the window's port or any other, is asked to stop, and the window serves in its place.
  Two servers over the same data would each sync, have Claude read, and watch the reviews,
  and two a version apart would each take the other's readings for out of date and have
  Claude read every pull request again on every sync. If the one serving cannot be asked
  (a Review Docket from before this was added), or something else has the port, the window
  says so and does not open.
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

On a Mac, `review-docket launcher` makes an app, `Review Docket.app` in the Applications
folder of your home, which Spotlight, Launchpad and the Finder find, and which you can keep
in the Dock. It starts the window as the Linux launcher does, from this checkout with your
configuration file and your terminal's `PATH`, so run it again in the same cases.
`review-docket launcher --remove` takes it away; neither touches an app of that name it did
not write.

It has to be a window of its own because GitHub does not allow its pages to be shown
inside another page. In this window each GitHub panel is a browser view of its own, with
GitHub as its whole page, so that rule does not apply.

### On a Mac

On a Mac the window has a Mac's keys, menu bar and look. (Review Docket is made and tested
on Linux; see [Setup](../README.md#setup).)

- **Its Ctrl keys are ⌘ keys**: ⌘W, ⌘F, ⌘L, ⌘R, ⌘+, ⌘− and ⌘0, and ⌘S in your notes.
- **Back and forward are ⌘[ and ⌘]**, as in Safari, since the Option arrows move a word at
  a time in what you type. Home is ⇧⌘H, and ⌃⌘S shows and hides the list, as Finder does its
  sidebar, since a Mac's F keys need fn.
- **It has a menu bar**, at the top of the screen: File, Edit, View, Go, Window and Help,
  with the window's commands and their keys. An item is greyed while its command cannot be
  used, as its button is. Find and Open Location show their keys only while the keyboard is
  in the GitHub panel, where those keys work.
- **Settings… (⌘,)**, in the Review Docket menu, opens your configuration file in your text
  editor. Review Docket reads it as it starts, so what you change takes effect when you next
  open the window.
- **In a terminal**, ⌘C copies and ⌘V pastes, and keys with Control are Claude Code's,
  Control+C included. ⌘W still closes the panels there, since a terminal has no use
  for ⌘.
- **It is Review Docket to the Mac** when you open it from the app that
  `review-docket launcher` makes (see [In your list of applications](#the-desktop-window)
  above): its name and icon are in the Dock and the app switcher. Started from a terminal,
  those say "python", though the menu bar still says Review Docket.
- **Finding is a Mac's.** In the GitHub panel, ⌘G and ⇧⌘G go to the next match and the one
  before, opening the find box again with its words if it was closed, and ⌘E looks for what
  you picked out on the page.
- **The GitHub panel's strip is Safari's.** Its address leaves out `https://` until you click
  in it or press ⌘L, and a page loading is a line in your accent colour along the hairline
  under the strip.
- **It looks like a Mac app.** The title bar has the colour of the list's top bar, so the
  two read as one band; the buttons over GitHub are the Mac's own symbols; the dividers
  between the list and the panels are lines; and a place's tabs are drawn as Safari's, sharing
  the width of their bar, the one in front a lighter pill. They are still tabs to drag a
  panel by.
- **Your accent colour is the highlight**: of your turn, the row you are on, the box you
  are typing in and the Claude tab's mark, in place of the indigo it has elsewhere. Where words are
  written in it, it is made a little darker or lighter, if it has to be, to read plainly.
  A new accent takes effect when you next open the window.
- **A swipe goes back and forward** in a GitHub panel, if your trackpad is set to swipe
  between pages with three fingers (System Settings, Trackpad, More Gestures). A swipe with
  two fingers only scrolls: the window cannot tell it from scrolling a page sideways.

### Your notes

A pull request's **Notes** panel is a box for whatever you want to remember as you review it:
questions for the author, things to check, a comment half worded. Plain text or Markdown, as
you like: it is kept as you typed it.

- **Markdown is colored as you type**, not drawn: headings, code and code blocks, links and
  web addresses, quotes, list markers and ticked `- [x]` boxes, and the `@names` and `#123`
  references a review is full of. The marks themselves (`#`, `**`, `>`) are dimmed. Only
  colors change, never a character's size or place, so what you see is exactly what is in
  the file. Code in a block is one color, whatever its language.

- **It saves as you type**, a moment after you stop, and again whenever you click away or
  switch to another tab or pull request. Ctrl+S saves at once. The line over the box says
  **Saving…** or **Saved**. Closing the panels (Ctrl+W), or the window, saves anything not yet
  saved first.
- **It is a file of yours.** Each pull request's notes are `pr-<number>-my-notes.md` in the
  folder Claude's notes for it go in, `<notes_dir>/<repository>/`; the panel says where under
  the box. Open it in your own editor if you like, or keep it in git with the rest of your
  notes folder. Notes you empty are no file at all.
- **Sensitive pull requests' notes stay on this machine**, in `sensitive_notes_dir` (by default
  `notes/` in `data_dir`), as Claude's notes for them do. While sensitive pull requests are
  masked, their notes are not shown. A pull request that becomes sensitive has its notes moved
  there; one that stops being sensitive leaves them there. Without `notes_dir`, every pull
  request's notes go there, and setting `notes_dir` later leaves those where they are.
- **Claude can read them, and is told not to change them.** Every review's prompt ends by
  saying where your notes are, so you can say "see my notes" in its terminal: see
  [Your notes in a review](claude.md#your-notes-in-a-review).
- **Nothing written elsewhere is written over.** If the file changes while the panel has it
  open (in your editor, by Claude, or from another machine your notes folder is shared with),
  the panel shows the change when you next come back to it. If you had typed in the meantime,
  it stops saving and asks: **Save mine over them**, or **Load the saved notes**, which puts
  your version on the clipboard first.

## In a browser

`review-docket serve` is the same list as a web page. Only one Review Docket serves over a
data folder at a time: a second `serve` over the same one says which is already serving and
stops. A browser has no panels to put beside
it, so the views arrive differently. A row's title opens its details in a panel over
the list. Each row has a **GitHub** link, and every GitHub link loads into one separate
window, which opens to the right of the list and is reused from one pull request to the
next. A review's terminal gets a second window of the same kind, and `n` opens your notes on
the selected row in a third. Hold Ctrl (Cmd on a Mac)
as you click to get a browser tab instead.

The search box narrows the list as you type. It only looks through the local cache, so
it costs nothing and never calls GitHub.

**Types**, in the filters on the left, narrows the list to one type of change, read from
the start of each title as from a conventional commit's: `feat`, `fix`, `refactor` and the
rest of the types Open edX uses. `feat(api):` and `feat!:` are both `feat`, and the title
GitHub gives a revert, `Revert "…"`, is `revert`. A title that starts with anything else,
`WIP:` say, has no type. Neither does a masked row, whose title says nothing, until you
show names.

In either, `j` and `k` move between pull requests, `Enter` opens the selected one, `g`
shows it on GitHub, `c` shows its Claude review (or, with none, the ways to start one: its
Claude panel in the desktop window, the Review button's list in a browser),
`d` shows its details, `n` shows your notes on it, `p` pins it, `s` snoozes it (or wakes a snoozed one), `m` opens
the list of lanes to move it to, `@` opens the list of mentions, `h` opens History, and `/`
jumps to the search box. In a browser `Esc` closes the details panel. Press `?` for the full
list on screen.

Pin and snooze are small pictures on each row, not words: a pushpin, and a "Zz". Each is
a switch that is outlined when off and colored when on, and says what it does when the
pointer rests on it.

**To move a row to another lane**, click its lane marker, the two little cells left of its
title (or press `m` on the selected row). A list of the other lanes opens from it, each
with its marker; the lane it is in is marked "where it is". Choose one and the row moves
there. A lane you choose holds until someone next acts on the pull request, or until it has
been quiet for `stalled_after_days` since you chose it. While it holds, the row has a
**moved by you** tag beside its title, and its sentence names the lane the rules would put
it in ("You moved this here from Your turn 2 days ago"). The list marks the lane it is in
"you put it here", and offers that other lane only as the way back: **Back to Your turn**.
If the rules put it where you did, the lane it is in is marked "you and the rules", and
there is nothing to go back to. `Esc` closes the list.

**To take off a pull request you chose to watch** (with Watch, from the list of mentions),
choose **Stop watching** at the foot of the same list. The row goes at once, and the notice
under the top bar offers **Undo** for a few seconds. If something else also puts the pull request on
your list (you have commented on it, say), the list says so under **Stop watching**, and the
row stays. A pull request on your list only because you watch its
repository or epic is taken off in the configuration file, not here.

**To watch a pull request instead of reviewing it**, when someone asked for your review
and others have the review in hand, choose **Watch instead of reviewing** at the foot of
the same list. It takes you off the pull request's reviewers on GitHub, as the Reviewers
box on its page would, so everyone on the pull request can see that you did. The pull
request stays on your list as one you watch: the row has binoculars at
once, and the notice under the top bar offers **Undo** for a few seconds, which asks GitHub
for your review again. It stays one you watch until someone asks for your review again,
or you review it after all. The list offers this only when your review was asked of you
by name. GitHub cannot take one person off a request made to a team, so a review asked of
a team you are in does not have it. If GitHub refuses (you may not change who reviews
pull requests in that repository, say), the notice says why, and nothing changes.

**To review a pull request you only watch**, choose **Review instead of watching** at the
foot of the same list. It adds you to the pull request's reviewers on GitHub, as **I'll
review** in the list of mentions does, and the sync that starts brings it back as a review
asked of you. The notice under the top bar offers **Undo** for a few seconds, which takes
you off its reviewers again. If you had stepped back from reviewing it, that is over. If
you watch it by hand, you still do: **Stop watching** is in the same list. If GitHub
refuses, the notice says why, and nothing changes.

**Binoculars before a row's sentence** mean you only watch it: you are neither its author
nor one of its reviewers, and it is on your list because you stepped back from reviewing
it, chose to watch it from the list of mentions, or watch its repository or an epic it is under. Rest the pointer on
them to see which. They are there
whatever the sentence says, so a lane can be scanned for them, and the rail's **Watching**,
under "Your part", lists just those rows.

## Syncing

The app syncs with GitHub every ten minutes while it is open (`sync_minutes` under
`[server]`), and the arrows on the top bar sync at once. They turn while a sync runs, and
while Claude reads what it brought.

Before them, the top bar says how old the list is, in a word: "now" for the first minute
after a sync, then "4m", "2h". It says more only when something needs you:

- **"Last synced 3h ago"**, in amber, once the list is older than two syncs' worth of time
  (an hour, if the app does not sync by itself), as after the computer has been asleep.
  The arrows turn amber too.
- **"Sync failed"**, in red, with red arrows, until a sync works.
- **"Reading failed"**, in red, when Claude could not read, or **"Reading stopped"**, in
  amber, once the day's readings have cost their budget.

While a sync runs it says only the age.

Choose the age for the rest. The panel says when the last sync was and what started it, how
many pull requests it found and fetched again, how long it took, and how much it fetched
from GitHub. After a failure, it says why, and when the list is from. Under that is what
Claude read after it, and how much of GitHub's hourly rate limit is left, with when it
resets. Then the ten attempts before it, newest first: syncs, pull requests fetched again
after a change on GitHub, and readings that read something or failed. The top right says
what is under way, or when the next sync is. Esc, or a click anywhere else, puts it away.

The log behind it keeps the latest 50 attempts, in the cache. It names no pull request.
`review-docket sync` adds to it too.

## Mentions of you

The lanes are for the review cycle, so they leave out much of where people ask for you: an
issue, a pull request nobody asked you to review, one that has merged since. The **@** at
the right end of the list's top bar opens a list of those places, over the list (press `@`
for it too). It covers the last 30 days (`days` under `[mentions]`), newest first, with one
row for each issue or pull request, by its latest mention.

**The count on the @** is how many issues and pull requests have a mention that this
machine found since you last opened the list. Opening it clears the count, and each row
that was new keeps a dot for as long as the list is up. A pull request already on your
list counts as well: the mention may be what moved it to Your turn. Nothing is marked read
on GitHub, and reading a notification there clears nothing here.

**Each row says** what it is and where it stands (an open, draft, merged or closed pull
request, or an open or closed issue), its title, who mentioned you and where (in the
description, a comment, a review, or a comment on a line of a file), how long ago, and how
many earlier mentions it has. Below that are three lines of what was said, from a little
before your name, with your name in bold. A mention of a team you are on says which team
(`teams` under `[mentions]` turns those off). Mentions by bots (and by anyone under `bots`
in `[status]`), your own, and mentions inside a quoted reply or a block of code are left
out, so a reply that quotes an old mention does not count it again.

**Where its links go**:

- **A pull request on your list**: its title, or **Show in list**, closes the list of
  mentions, selects its row and opens it, as a click on its title does: beside the list in
  the desktop window, with the panel you were last in at the front, and in the details
  drawer in a browser. The lane, group or fold it is in is opened, and a search or filter
  that hides it is cleared. What was said goes to that comment in its GitHub panel, beside
  the list (in a browser, the window kept for GitHub), and the list stays up.
- **Anything else**: its title, **GitHub**, or what was said opens it on GitHub, at the
  comment for the last. From the desktop window that is your usual browser, since the
  panels beside the list are for pull requests on it. In a browser it is the window kept
  for GitHub.

**An open pull request that is not on your list** has two more buttons:

- **Watch** keeps it on your list, as one you watch, without telling GitHub anything. It
  joins the list with a sync that starts at once, in whatever lane the rules give a pull
  request you watch, and stays while it is open. **Stop watching**, on its row in the list
  of mentions or in its lane marker's list, takes it off again, unless something else puts
  it there.
- **I'll review** asks GitHub to add you as a reviewer, as the Reviewers box on its
  page would. The author can see that you did, and it joins your list as a request for
  your review. It is offered only where you may ask for reviews (triage access or more),
  and not on your own pull requests. While the app runs, the row offers **Won't
  review** to take it back.

Each sync looks for mentions with one search: you, and your teams, with `OR`. A search can
only say that a thread changed lately, not when it mentioned you, so the app reads the
conversation of each one that changed since it last looked, and no other. Looking for
mentions of your teams needs the `read:org` scope, which `gh` has by default. If the search
fails, the sync says so and the rest of it goes on.

## History

**History** is a record of what happened to the pull requests on your list, one day at a
time. It is for finding out quickly what has changed, and for getting back to a pull request
that merged or closed and so dropped off your list. The clock with an arrow going back round
it, on the list's top bar between the @ and the eye, opens it over the list (press `h` for it
too).

It opens on today. The arrows either side of the date, or the `←` and `→` keys, go to the
day before and after that anything moved: days when nothing did are skipped.

On a day Claude read conversations, the far end of the date's line says how many times it
was asked and what Claude Code said that cost: "23 readings by Claude, for $0.14. 2 failed."
A reading that failed is counted too, since Claude Code reports a cost for an answer that
came back in the wrong shape. It counts readings from the app and from
`review-docket read` alike, on this machine. Days before History began keeping count say
nothing about it. The same sum is what `daily_budget_usd` under `[ai]` holds the day's
readings to: see [Claude's readings](claude.md#claudes-readings).

At the head of the day, two rows of counts say how it went. The first:

- **Everything**: how many pull requests moved that day.
- **Merged**, **Closed** and **Dropped**: how many pull requests the day took off your list
  each way. Dropped is one that left it without being merged or closed: your review request
  was withdrawn, say, or you stopped watching it.

The second has **each lane**, in the list's order, with how many pull requests stood in it
as the day began and as it ended: "Your turn 12 → 9". Today's say how many stand there now.
A lane whose count did not change shows the count alone, dimmed. On the day History began,
which it saw only part of, the lanes show only how the day ended.

Apart from Everything, a count shows only its marker and its number; resting the pointer on
one says what it counts. Each count is also a link that shows only what it counts, one at a
time. A lane shows the
pull requests that ended the day in it, and under them the ones that started the day there
and left it, so that together they explain the change. Merged, Closed and Dropped show the
pull requests the day ended that way, under a line that says so: "Merged today". Choose the count again, or **Everything**, to see the
whole day.

The search box beside History's name narrows the day on show as you type, along with the
count you chose, to the pull requests whose entry has every word you type: in the title, the
repository and number, or what happened and who did it. The counts stay the day's. `/` goes
to the box, and `↓` goes from it to the first pull request it found. What you choose and
what you search for stay as you go from day to day, until you close History.

Under the counts, each pull request that moved that day has one entry, the latest to move
first: its title, with its repository and number under it, then what happened to it that
day, in order and with the time of each. An entry with four moves or more shows the day's
first and last, with the ones in between folded away under a line such as **▸ 3 more**: click
it to open them out where they happened. They stay open while History is up, and are folded
again the next time you open it. An entry with three moves or fewer shows them all, since a
line to open one move would save no room. History writes down:

- **A move from one lane to another**, with who did what to cause it: "Their turn → Your
  turn · @alice pushed 3 commits and commented". A move Claude made by reading the
  conversation says so, with Claude's reason. One you made with the lane marker says "you
  moved it".
- **A pull request joining your list**, and why: "@carol asked for your review".
- **One leaving it**: merged or closed, and by whom, or no longer one you track.
- **One reopened**, back on your list.
- **A row going stalled**, when nobody has done anything on it for `stalled_after_days`:
  "Their turn → Stalled · quiet for 28 days". It is dated when the time ran out, whenever
  the app noticed.

Snoozing a row, waking it, and a snooze running out are not written down: a snoozed row
stays in its lane anyway. Nor is a Claude review going stale. When someone acts on such a
row later, where that moves it is written down. When the rules for lanes change, as when
Stalled came to mean four weeks in any lane, History's next look catches up quietly: a row
that went stalled is written down when it did, and one that stands elsewhere only because
the rules changed says so.

History looks after every sync, after Claude reads conversations, and when you move a row or
start, connect, stop or remove a Claude session. It sees only what the app sees, so while
the app is closed it sees nothing: a pull request that moved twice in that time shows one
move, from where it was to where it is. Each move is dated by what caused it, as near as
GitHub's record can say (the comment, the push, the review), not by when the app noticed.
History begins with the first sync after you install it, and does not go back before that.

A pull request on your list opens from its title as its row's title does, as from the list
of mentions. One that has left your list opens on GitHub: in your usual browser from the
desktop window, and in the window kept for GitHub from a browser.

Each machine keeps a History of its own, in `data_dir`, and none of it is synced. Sensitive
pull requests are masked in it as everywhere else: see
[Sensitive pull requests](data-and-privacy.md#sensitive-pull-requests).

## Lanes

Every tracked pull request is in one lane, decided by rules over GitHub's record of who
did what and when:

| Lane | Meaning |
|---|---|
| Your turn | Someone is waiting on you: the author replied or pushed since your review, re-requested it, or you have a review you started and never submitted. On your own pull requests: a reviewer responded, or checks are failing. |
| Ready to merge | Approved, checks passing, and no one has requested changes. One approval is enough: review still asked of others does not keep it out, unless GitHub needs another approval before it will merge. |
| Their turn | You are waiting on the author, or (on yours) on reviewers. On one you only watch: the author or a reviewer has the next move. |
| Blocked | Waiting on someone outside the exchange: you approved but GitHub needs another approval, someone said to wait for another reviewer or for something outside the review (see [Claude's readings](claude.md#claudes-readings)), or it carries a label matching `blocked_labels`. |
| Not started | Review has not begun: a request you have not picked up, your own draft, or one you only watch that is a draft or has no reviewer asked. |
| Stalled | Nobody has acted on it for `stalled_after_days` (four weeks), whatever lane it was in. |

The marker beside each row has two cells: the left is you, the right is them, and a
filled cell has the next move.

Nothing in a pull request you only watch (it has binoculars) waits on you by the rules. It
stands as it would for its author, except that what waits on the author is their turn
too: Their turn while the author or any reviewer has the next move, including a first
review that reviewers have been asked for, and Ready to merge once it is approved.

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

Your turn puts the longest wait first. The other lanes put the most recent activity first.

Every lane opens and closes from its heading, and each row in Blocked starts with the
names of who or what it waits on, set apart so that you can run an eye down the lane.
Beside **Group by** are two chevron buttons. Expand all (chevrons pointing apart) opens every
lane and group, but leaves snoozed rows folded away. Collapse all (chevrons pointing
together) closes every lane, group and fold. Which lanes and folds you left open is
remembered in the browser.

A pull request nobody has acted on for four weeks (`stalled_after_days`) moves to Stalled,
whatever lane it was in, Not started too. A few things keep it out:

- **A pin.** A pinned row stays at the top of its lane however quiet it is.
- **A Claude session you touched in that time**, which keeps it in Your turn (see below).
- **Claude's reading**, when it is sure the pull request is waiting on you: it comes back
  to Your turn, or to Not started if it is a review you never began. See
  [Claude's readings](claude.md#claudes-readings).

A lane you chose by hand holds until someone acts, or until four weeks after you chose it
with nobody acting, when the row stalls like any other. You can also move a row to Stalled
yourself.

The rules cannot read meaning. When an author pushes commits without replying, the rules
cannot tell "done" from "still working", so that status is marked **unsure**. Activity by
bots (accounts GitHub marks as bots, plus any listed under `bots`) never passes the turn.
Reading meaning is what the next section adds.

You can pin a pull request to the top of its lane, and move one to a different lane by
hand. A lane you choose holds until someone next acts on the pull request.

**Snooze**, the "Zz" on every row, sets a row aside without moving it: it stays in its lane,
folded away at the foot of it behind a line such as **▸ 2 snoozed**, and the lane's count
still includes it. A lane you chose for it by hand stays as it was. It wakes when someone
next acts on the pull request or after a week (`snooze_days`), whichever is first, and
sooner if you choose the "Zz" again. A row whose snooze ran out is marked "snooze ended"
until something else happens to it. While a search is typed in, snoozed rows are shown with
the rest.

A pull request with a Claude session in hand counts as begun: it moves from Not started
(or Stalled) to Your turn, and stays there for as long as the session has been touched
within `stalled_after_days`. A session in hand is a review started here, a session of
yours that GitHub names: in one of your reviews, or in the description of a pull request
you opened (see [Sessions found on GitHub](claude.md#sessions-found-on-github)), a
session you connected to it yourself (see
[Connecting a session you have](claude.md#connecting-a-session-you-have)), or one
`review-docket match` matched to it as a review. One it matched as work on the pull
request, such as the session that opened it, is not a review in hand, and leaves the lane
as it was (see [Matching the sessions you have](claude.md#matching-the-sessions-you-have)).
A row that a session moves says what its session is doing ("Claude finished a first pass
10m ago"), except when the session is the one your own pull request's description names.
That row keeps the status the rules give it, such as "Your draft. It is not in review yet."


## For a script

`review-docket list --json` prints what the lanes hold as JSON, for a script to read. It
takes the filters `list` takes (`--lane`, `--role`, `--repo`, `--label`, `--author`), and
reads only the local cache, as `list` does.

```json
{
  "viewer": "you",
  "last_sync": "2026-12-11T12:00:00Z",
  "total": 61,
  "masked": 2,
  "pull_requests": [
    {
      "id": "PR_kwDO...",
      "repo": "openedx/openedx-core",
      "number": 978,
      "url": "https://github.com/openedx/openedx-core/pull/978",
      "title": "Fix the parser",
      "masked": false,
      "author": "alice",
      "draft": false,
      "labels": [],
      "ci": "pass",
      "pinned": false,
      "snoozed": false,
      "role": "reviewer",
      "lane": "your_turn",
      "reason": "Claude finished a first pass 10m ago.",
      "confidence": "high",
      "waiting_on": ["you"],
      "blockers": [],
      "notes": [],
      "moved_by_you": false,
      "reading": null,
      "was": "not_started",
      "since": "2026-12-09T00:00:00Z",
      "last_activity_at": "2026-12-10T00:10:00Z",
      "sessions": 1,
      "session": {"id": "6db8e408-...", "state": "ready", "needs_you": true, "is_review": true,
                  "touched_at": "2026-12-10T00:10:00Z"}
    }
  ]
}
```

- **Each pull request is there once**, in the order of the lanes, whatever `--group-by` says.
  Rows you snoozed, which the page folds away at the foot of their lane, are there like any
  other, in that lane, with `snoozed` true.
- **`lane`** is one of `your_turn`, `ready`, `their_turn`, `blocked`, `stalled` and
  `not_started`.
- **`ci`** is `pass`, `fail` or `running`, or `null` where the pull request has no checks.
- **What put it in its lane**: `moved_by_you` for a lane you chose by hand, and
  `reading` for Claude's reading, which `moved` it, `settled` it or only `noted` something.
  `was` is the lane it would otherwise be in, when a move of yours, a reading, a Claude
  session in hand or a stall took it out of one.
- **Times are as GitHub gave them**: `since` is when the wait began, and is `null` where that
  cannot be told; `last_activity_at` is when a person last acted.
- **`session`** is the one session the row shows, of the `sessions` it has, or `null`. Its
  `state` is `preparing`, `running`, `ready`, `working`, `asking`, `quiet`, `done`, `open`,
  `failed` or `stopped`. Sessions are as the app last recorded them.
- **A masked pull request** has `null` for its `repo`, `number`, `url` and `title`, unless
  you add `--show-sensitive`.
- **Before a first sync** it prints nothing on standard output, says so on standard error,
  and exits with 1.

## How it finds things

- **Tracked pull requests**: open ones where a review is requested from you or a team you
  are on, ones you have reviewed or commented on, ones you wrote, everything in the
  repositories and epics you watch, and the ones you chose to watch from the list of
  mentions.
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
  advisory in its title or description does not. GitHub runs no status checks in such a
  fork, so its rows say "checks disabled" rather than nothing, and Claude is told the same
  when it reads them. Run the tests yourself.

**Group by**, above the lanes, gathers each lane's rows under any of these, or by label or
repository. Grouped by advisory, a fix and its backports sit together under the advisory's
ID and the repository it is for, and everything that is not security work comes after.
