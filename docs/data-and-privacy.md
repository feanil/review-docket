# Data and privacy

## Where things are kept

The configuration file is `~/.config/review-docket/config.toml`, or wherever `--config` or
`REVIEW_DOCKET_CONFIG` says. Everything else is in three folders, which `[paths]` and
`[sessions]` can move. Relative paths there are read from the configuration file's folder.

| Folder | Holds | Leaves this machine? |
|---|---|---|
| `data_dir`, by default `~/.local/share/review-docket/local/` | The cache of GitHub data, with Claude's readings and the mentions of you found lately; the app's clones and pull request checkouts; the list of Claude sessions and the logs of their first passes; the desktop window's browser profile, with its GitHub sign-in, and its layout: its size, zoom, each pull request's arrangement of panels and the page its GitHub panel was left on, and the pull request it last had open; when you last opened the list of mentions on this machine; History, where your pull requests moved, day by day, and what Claude's readings cost each day; the figures behind the Claude usage meter, and the model each model's own limit belongs to, in `claude-usage.json`; the sockets of Claude sessions' terminals, in `terminals/`; which process serves the app over this data, and on which port, in `server.lock`; and, for sensitive pull requests, your pins, lane changes, snoozes, pull requests you chose to watch, review notes, and your own notes from the Notes panel (all of them, without `notes_dir`) | Never |
| `state_dir`, by default `~/.local/share/review-docket/shared/` | Your pins, lane changes, snoozes and pull requests you chose to watch, for all other pull requests, one small file each | Meant to be shared between your machines (not automated yet) |
| `notes_dir` | Review notes and drafts for all other pull requests, and your own notes on them from each one's Notes panel (`pr-<number>-my-notes.md`) | Yours to share; a git repository works well |

When `XDG_DATA_HOME` is set, the two defaults are under `$XDG_DATA_HOME/review-docket/`
instead.

Pull request checkouts can be moved out of `data_dir`: all of them with `checkouts_dir`
under `[sessions]`, or one repository's with `checkouts_by_repo`. Wherever they go, the app
never sends them anywhere.

A Claude session in a terminal is held by a small process of its own, which keeps running
when the app closes (see [Carrying a review on](claude.md#carrying-a-review-on)). It keeps
the latest megabyte of what Claude printed there in memory, never on disk, and listens on a
socket that only you can reach. The socket's name is made from the session's ID and says
nothing else. A socket's path can only be about 100 characters long, so when `data_dir` is
too deep for that, the sockets go in a folder of yours in the system's temporary folder
instead, `review-docket-<your user ID>/`.

## Sensitive pull requests

Pull requests in private repositories (and any repositories you list under `[sensitive]`)
are treated as sensitive. Nothing about them is written to `state_dir`, not even their names.
The web app and `list` hide both the repository and the title unless you ask to see them,
because the name of an advisory fork is itself a disclosure. On the command line that is
`--show-sensitive`. In the web app it is the eye at the right end of the top bar, which is
there while anything is masked: struck through while names are masked (rest the pointer on it
for how many), and open and outlined while they are shown. Click it to switch between the two. Set `track = false` under `[sensitive]` on a
machine that should not fetch them at all.

Grouping by advisory keeps to the same rule. While names are masked, each advisory's group
is headed "Security advisory 1", "Security advisory 2" and so on, and nothing in the page
carries the advisory's ID. An advisory has the same number in every lane.

A masked row's GitHub link still opens the pull request's own page. It goes by way of this
app (`/pr/<id>/github`), which sends the browser on, so that the address shown when the
pointer rests on the link does not name the repository either.

The list of mentions keeps to the same rule. A mention in a sensitive repository is kept
in the cache like the rest, but while names are masked its row says only "Sensitive pull
request, masked" (or issue): no repository, no title, no file, and none of what was said.
Its links go by way of this app (`/mentions/<id>/github`), as a masked row's do. With
`track = false` under `[sensitive]`, mentions there are not fetched at all.

History keeps to the same rule. It records sensitive pull requests like the rest, in
`data_dir`, but while names are masked their entries say only "Sensitive pull request,
masked", name no label, and leave out Claude's reasons. Their links go by way of this app
(`/history/<id>/github`), as a masked row's do.

Claude reads the conversations of sensitive pull requests only when `sensitive = true` is
set under `[ai]`. The readings stay in `data_dir`, and while names are masked the page shows
where a reading put the pull request but not what it said.

A Claude review of a sensitive pull request works the same way, with three differences:
it starts in a notes folder inside `data_dir` (`sensitive_notes_dir`) rather than in the one
you share, its session name leaves out the pull request's title, and while names are
masked the page shows its state and cost but not what Claude is doing.

Your own notes on a sensitive pull request, from its Notes panel, go in that same folder, and
while names are masked the panel shows none of them. A pull request that becomes sensitive
has its notes moved there from the folder you share. One that stops being sensitive leaves
them there: the app never moves notes into the folder you share.

The web app listens on the loopback address only, refuses requests addressed to any other
host name, and refuses writes that come from another site.
