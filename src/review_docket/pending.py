"""Put a drafted review on GitHub as a pending review: one that only you can see until you submit it.

Claude writes the review to a file, and this module reads that file and posts it.
The session that wrote it is given no way to post anything itself. It reads code
written by strangers, and whatever that code talks it into should not reach GitHub
under your name. Here the worst a draft can do is say something odd in a review
that nobody but you has seen.

What is sent never names an "event". That is the whole difference between a
pending review and a submitted one, so nothing in this module can submit a review.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .github import GitHubError

MOST_BYTES = 1_000_000         # a draft file larger than this is not a review
MOST_COMMENTS = 300
MOST_WORDS = 60_000            # characters in the summary or in any one comment; GitHub's own limit is 65,536
SIDES = ("LEFT", "RIGHT")


class DraftError(Exception):
    """The draft is not something this app can post. The message is for the user."""


@dataclass(frozen=True)
class Comment:
    path: str
    body: str
    line: int | None = None           # None: a comment on the file as a whole
    side: str = "RIGHT"               # LEFT is the file as it was: a line the pull request removes
    start_line: int | None = None     # where it starts, for a comment on several lines

    @property
    def place(self) -> str:
        """Where it belongs, in words: for the summary, when GitHub will not put it there."""
        if self.line is None:
            return self.path
        lines = f"{self.start_line}-{self.line}" if self.start_line else str(self.line)
        return f"{self.path}:{lines}" + (" (as it was)" if self.side == "LEFT" else "")


@dataclass(frozen=True)
class Draft:
    body: str
    comments: tuple[Comment, ...] = ()


@dataclass(frozen=True)
class Outcome:
    posted: bool          # whether a pending review is on GitHub because of this
    note: str             # what happened, for the user


def read_draft(path: Path) -> Draft:
    """Read the review Claude drafted. Raises DraftError, with a reason, if it cannot be posted as it is."""
    try:
        if path.stat().st_size > MOST_BYTES:
            raise DraftError("it is far too large to be a review")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DraftError(f"it could not be read ({error})") from error
    return parse_draft(text)


def parse_draft(text: str) -> Draft:
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise DraftError(f"it is not well-formed JSON ({error})") from error
    if not isinstance(raw, dict):
        raise DraftError('it should be an object with a "body" and a list of "comments"')
    body = raw.get("body", "")
    listed = raw.get("comments", [])
    if not isinstance(body, str):
        raise DraftError('its "body" should be text')
    if not isinstance(listed, list):
        raise DraftError('its "comments" should be a list')
    if len(listed) > MOST_COMMENTS:
        raise DraftError(f"it has {len(listed)} comments, and {MOST_COMMENTS} is the most this app will post")
    if len(body) > MOST_WORDS:
        raise DraftError("its summary is longer than GitHub allows")
    comments = tuple(_comment(item, number) for number, item in enumerate(listed, start=1))
    if not body.strip() and not comments:
        raise DraftError("it has neither a summary nor any comments")
    return Draft(body=body.strip(), comments=comments)


def _comment(item, number: int) -> Comment:
    which = f"comment {number}"
    if not isinstance(item, dict):
        raise DraftError(f"{which} should be an object")
    path, body = item.get("path"), item.get("body")
    if not isinstance(path, str) or not path.strip() or path.startswith("/") or ".." in path.split("/"):
        raise DraftError(f'{which} needs a "path": a file in the repository, written from its top folder')
    if not isinstance(body, str) or not body.strip():
        raise DraftError(f"{which} has nothing to say")
    if len(body) > MOST_WORDS:
        raise DraftError(f"{which} is longer than GitHub allows")
    line, start = item.get("line"), item.get("start_line")
    for name, value in (("line", line), ("start_line", start)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
            raise DraftError(f'{which} has a "{name}" that is not a line number')
    if start is not None and (line is None or start >= line):
        raise DraftError(f'{which} has a "start_line" that does not come before its "line"')
    side = item.get("side", "RIGHT")
    if side not in SIDES:
        raise DraftError(f'{which} has a "side" that is neither "LEFT" nor "RIGHT"')
    return Comment(path=path.strip(), body=body.strip(), line=line, side=side, start_line=start)


# ----------------------------------------------------------------- posting

FIND_PENDING = """
query($id: ID!) {
  node(id: $id) { ... on PullRequest { reviews(states: PENDING, first: 1) { nodes { id } } } }
}
"""
# No "event" is given, here or anywhere: that is what leaves the review pending.
START_REVIEW = """
mutation($pr: ID!, $body: String, $commit: GitObjectID) {
  addPullRequestReview(input: {pullRequestId: $pr, body: $body, commitOID: $commit}) { pullRequestReview { id } }
}
"""
ADD_COMMENT = """
mutation($input: AddPullRequestReviewThreadInput!) {
  addPullRequestReviewThread(input: $input) { thread { id } }
}
"""
SET_SUMMARY = """
mutation($review: ID!, $body: String!) {
  updatePullRequestReview(input: {pullRequestReviewId: $review, body: $body}) { pullRequestReview { id } }
}
"""


def post(client, pr_id: str, draft: Draft, commit: str | None = None) -> Outcome:
    """Post a draft to a pull request as a pending review, unless you already have one there.

    The comments go on one at a time. GitHub refuses a comment on a line the diff does
    not show, and refusing one must not lose the rest; a comment it refuses is added to
    the review's summary instead, with where it was meant for. `commit` is the commit the
    review was written against, so that its line numbers mean what Claude meant by them.

    Raises GitHubError if no pending review could be started at all.
    """
    found = client.query(FIND_PENDING, {"id": pr_id})
    pull = found.data.get("node")
    if not pull:
        raise GitHubError("GitHub does not show this pull request to the account the app is signed in with.")
    if (pull.get("reviews") or {}).get("nodes"):
        return Outcome(
            False,
            "You already have a pending review on this pull request, so the draft was not posted. "
            "Submit or discard that one on GitHub, then post this one.",
        )

    review = _start(client, pr_id, draft.body, commit)
    unplaced: list[tuple[Comment, str]] = []
    for comment in draft.comments:
        refused = _add(client, review, comment)
        if refused:
            unplaced.append((comment, refused))

    placed = len(draft.comments) - len(unplaced)
    note = "Posted to GitHub as a pending review" + (f", with {_count(placed, 'comment')} on the lines" if placed else "") + "."
    if unplaced:
        try:
            _checked(client.query(SET_SUMMARY, {"review": review, "body": _summary_with(draft.body, unplaced)}), "updatePullRequestReview")
            note += f" GitHub would not put {_count(len(unplaced), 'comment')} on a line, so {_they(len(unplaced))} in the review's summary instead."
        except GitHubError as error:
            note += f" {_count(len(unplaced), 'comment')} could not be added ({unplaced[0][1]}; {error})."
    return Outcome(True, note + " Nobody else can see it until you submit it.")


def _start(client, pr_id: str, body: str, commit: str | None) -> str:
    """Start a pending review and return its ID."""
    attempts = [commit, None] if commit else [None]
    for number, wanted in enumerate(attempts, start=1):
        try:
            data = _checked(client.query(START_REVIEW, {"pr": pr_id, "body": body or None, "commit": wanted}), "addPullRequestReview")
            return data["pullRequestReview"]["id"]
        except (GitHubError, KeyError, TypeError) as error:
            # The commit it was written against may have left the pull request since. Its newest will have to do.
            if number == len(attempts):
                raise GitHubError(str(error) or "GitHub would not start a review.") from error
    raise AssertionError("unreachable")


def _add(client, review: str, comment: Comment) -> str | None:
    """Add one comment to a pending review. Returns why not, if GitHub refuses it."""
    given = {"pullRequestReviewId": review, "path": comment.path, "body": comment.body}
    if comment.line is None:
        given["subjectType"] = "FILE"
    else:
        given.update(line=comment.line, side=comment.side)
        if comment.start_line:
            given.update(startLine=comment.start_line, startSide=comment.side)
    try:
        data = _checked(client.query(ADD_COMMENT, {"input": given}), "addPullRequestReviewThread")
    except GitHubError as error:
        return str(error)
    return None if data.get("thread") else "GitHub gave no reason"


def _checked(result, name: str) -> dict:
    """What a mutation returned, or a GitHubError saying why it returned nothing."""
    if result.errors:
        raise GitHubError("; ".join(str(error.get("message", "?")) for error in result.errors)[:400])
    data = result.data.get(name)
    if not isinstance(data, dict):
        raise GitHubError("GitHub gave no reason")
    return data


def _summary_with(body: str, unplaced: list[tuple[Comment, str]]) -> str:
    """The review's summary, followed by the comments GitHub would not attach to a line."""
    parts = [body] if body else []
    parts.append("---\n\nThese comments could not be placed on a line of the diff:")
    parts += [f"**`{comment.place}`**\n\n{comment.body}" for comment, _ in unplaced]
    return "\n\n".join(parts)[:MOST_WORDS]


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _they(number: int) -> str:
    return "it is" if number == 1 else "they are"
