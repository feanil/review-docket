from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from review_docket.config import StatusConfig
from review_docket.status import (
    Event,
    PrFacts,
    Review,
    Thread,
    apply_override,
    apply_session,
    apply_snooze,
    apply_verdict,
    blockers_in,
    compute_status,
    lane_for_move,
)

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
SETTINGS = StatusConfig()
ME = "me"


def day(number: int, hour: int = 12) -> str:
    """A timestamp in December 2026. NOW is noon on the 11th."""
    return f"2026-12-{number:02d}T{hour:02d}:00:00Z"


def row(**overrides) -> dict:
    base = {
        "id": "PR1",
        "author": "alice",
        "url": "https://github.com/openedx/openedx-core/pull/1",
        "is_draft": 0,
        "ci_state": "SUCCESS",
        "mergeable": "MERGEABLE",
        "review_decision": "REVIEW_REQUIRED",
        "viewer_is_author": 0,
        "viewer_request": None,
        "viewer_review_state": None,
        "viewer_review_at": None,
        "viewer_review_sha": None,
        "viewer_pending_at": None,
        "head_sha": "head",
        "tracked_because": '["review_requested"]',
        "created_at": day(1),
        "updated_at": day(10),
    }
    return {**base, **overrides}


def ev(kind: str, actor: str, at: str, **fields) -> Event:
    return Event(kind=kind, actor=actor, is_bot=fields.pop("is_bot", False), at=at, **fields)


def my_review(state: str, at: str) -> Event:
    return ev("review", ME, at, state=state, body="Some feedback")


def asked_me(at: str, actor: str = "alice") -> Event:
    return ev("review_requested", actor, at, extra={"reviewer": ME, "reviewer_kind": "user"})


def status_of(
    *events: Event, settings: StatusConfig = SETTINGS, stepped_back_at: str | None = None, stall: bool = True, **parts,
):
    facts = PrFacts(
        row=parts.pop("row", None) or row(),
        events=tuple(sorted(events, key=lambda event: event.at)),
        threads=tuple(parts.pop("threads", ())),
        reviews=parts.pop("reviews", {}),
        requests=tuple(parts.pop("requests", ())),
        labels=tuple(parts.pop("labels", ())),
    )
    assert not parts
    return compute_status(facts, ME, settings, NOW, stall=stall, stepped_back_at=stepped_back_at)


def reviewed(state: str, at: str, **extra) -> dict:
    """Row fields and review records for a pull request I have reviewed."""
    return {
        "row": row(viewer_review_state=state, viewer_review_at=at, viewer_review_sha="old", **extra),
        "reviews": {ME: Review(state, at)} if state in ("APPROVED", "CHANGES_REQUESTED") else {},
    }


# --------------------------------------------------------------- reviewer


def test_requested_but_not_started():
    status = status_of(asked_me(day(9)), row=row(viewer_request="direct"))
    assert (status.lane, status.role, status.waiting_on) == ("not_started", "reviewer", ("you",))
    assert status.reason == "@alice asked for your review 2 days ago; you have not started."


def test_stepping_back_from_a_review_asked_of_you_makes_it_one_you_watch():
    # GitHub has taken you off its reviewers, but the cache has not heard yet: it still has your review asked of you.
    status = status_of(
        asked_me(day(9)), row=row(viewer_request="direct"), requests=[("me", "user")], stepped_back_at=day(10)
    )
    assert (status.lane, status.role, status.waiting_on) == ("not_started", "watching", ())
    assert status.reason == "Open, but no reviewer has been asked."


def test_stepping_back_from_a_second_request_takes_it_out_of_your_turn():
    asked_again = status_of(
        my_review("COMMENTED", day(8)), asked_me(day(10)), **reviewed("COMMENTED", day(8), viewer_request="direct", head_sha="old"),
    )
    assert (asked_again.lane, asked_again.role) == ("your_turn", "reviewer")
    status = status_of(
        my_review("COMMENTED", day(8)), asked_me(day(10)), stepped_back_at=day(10, 14),
        **reviewed("COMMENTED", day(8), viewer_request="direct", head_sha="old"),
    )
    assert (status.lane, status.role) == ("their_turn", "watching")


def test_asked_again_after_stepping_back_you_are_a_reviewer_again():
    status = status_of(
        asked_me(day(8)), asked_me(day(10, 15), actor="bob"), row=row(viewer_request="direct"), stepped_back_at=day(10)
    )
    assert (status.lane, status.role, status.waiting_on) == ("not_started", "reviewer", ("you",))
    assert status.reason == "@bob asked for your review 21 hours ago; you have not started."


def test_reviewing_after_stepping_back_makes_you_a_reviewer_again():
    status = status_of(
        asked_me(day(8)), my_review("COMMENTED", day(10)), stepped_back_at=day(9),
        **reviewed("COMMENTED", day(10)),
    )
    assert status.role == "reviewer"


# --------------------------------------------------------------- watching


def watched(**overrides) -> dict:
    """A pull request you only watch: you track it by hand, and nobody asked you to review it."""
    return row(tracked_because='["followed"]', **overrides)


def asked(reviewer: str, at: str) -> Event:
    return ev("review_requested", "alice", at, extra={"reviewer": reviewer, "reviewer_kind": "user"})


def test_a_watched_pull_request_the_author_has_answered_is_their_turn():
    # As openedx/openedx-authz#705 stood: a reviewer weighed in, and the author pushed, asked again and replied.
    status = status_of(
        asked("bob", day(9, 13)),
        ev("review", "bob", day(10, 22), state="COMMENTED", body="A few thoughts"),
        ev("force_pushed", "alice", day(11, 9)),
        asked("bob", day(11, 9)),
        ev("comment", "alice", day(11, 10), body="Addressed, thanks"),
        row=watched(), requests=[("carol", "user"), ("dave", "user"), ("bob", "user")],
    )
    assert (status.lane, status.role, status.waiting_on) == ("their_turn", "watching", ("carol", "dave", "bob"))
    assert status.reason == "Waiting on carol, dave, and 1 more since @alice's update 2 hours ago."


def test_a_watched_pull_request_waiting_on_its_author_is_their_turn_too():
    status = status_of(
        ev("comment", "alice", day(8)), ev("review", "bob", day(10), state="CHANGES_REQUESTED", body="Please fix"),
        row=watched(), reviews={"bob": Review("CHANGES_REQUESTED", day(10))},
    )
    assert (status.lane, status.waiting_on) == ("their_turn", ("alice",))
    assert status.reason == "Waiting on @alice since @bob requested changes 1 day ago."


def test_a_watched_pull_request_waiting_for_its_first_review_is_their_turn():
    status = status_of(asked("bob", day(9)), row=watched(), requests=[("bob", "user")])
    assert (status.lane, status.waiting_on) == ("their_turn", ("bob",))
    assert status.reason == "Waiting for a first review from bob, asked 2 days ago."


def test_a_watched_pull_request_nobody_reviews_yet_is_not_started():
    assert status_of(row=watched()).reason == "Open, but no reviewer has been asked."
    draft = status_of(row=watched(is_draft=1))
    assert (draft.lane, draft.waiting_on, draft.reason) == ("not_started", (), "@alice's draft. It is not in review yet.")


def test_a_watched_pull_request_that_is_approved_is_ready_to_merge():
    status = status_of(
        ev("review", "bob", day(10), state="APPROVED"),
        row=watched(review_decision="APPROVED"), reviews={"bob": Review("APPROVED", day(10))},
    )
    assert (status.lane, status.role, status.reason) == ("ready", "watching", "Approved by @bob and nothing stands in the way.")


def test_a_reading_that_the_reviewers_move_next_is_their_turn_unless_you_are_one():
    assert lane_for_move("reviewers", "watching") == "their_turn"
    assert lane_for_move("reviewers", "author") == "their_turn"
    assert lane_for_move("reviewers", "reviewer") == "blocked"


def test_team_request_says_so():
    request = ev("review_requested", "alice", day(9), extra={"reviewer": "openedx/core", "reviewer_kind": "team"})
    status = status_of(request, row=row(viewer_request="team"))
    assert "through a team" in status.reason and status.lane == "not_started"


def test_waiting_on_the_author_after_my_review():
    status = status_of(my_review("CHANGES_REQUESTED", day(9)), **reviewed("CHANGES_REQUESTED", day(9), head_sha="old"))
    assert (status.lane, status.waiting_on) == ("their_turn", ("alice",))
    assert status.reason == "Waiting on @alice since you requested changes 2 days ago."


def test_author_pushed_and_replied_without_re_requesting():
    status = status_of(
        my_review("CHANGES_REQUESTED", day(8)),
        ev("commit", "alice", day(9), body="fix: feedback"),
        ev("commit", "alice", day(9, 13), body="fix: more"),
        ev("comment", "alice", day(10), body="Addressed everything, PTAL", url="https://example/c1"),
        **reviewed("CHANGES_REQUESTED", day(8)),
    )
    assert (status.lane, status.confidence, status.waiting_on) == ("your_turn", "high", ("you",))
    assert status.reason == (
        "@alice pushed 2 commits and replied once since you requested changes, without re-requesting review."
    )
    assert status.since == day(9)  # the ball has been with me since the first push
    assert status.evidence[0].text == "@alice: Addressed everything, PTAL"
    assert status.evidence[0].url == "https://example/c1"


def test_author_replied_without_pushing():
    status = status_of(
        my_review("COMMENTED", day(8)),
        ev("review", "alice", day(10), state="COMMENTED", body="I disagree, because..."),
        **reviewed("COMMENTED", day(8), head_sha="old"),
    )
    assert status.lane == "your_turn"
    assert status.reason == "@alice replied once since your last review; latest 1 day ago."


def test_push_alone_with_my_thread_unanswered_is_low_confidence():
    thread = Thread(is_resolved=False, started_by=ME, started_by_bot=False, last_author=ME, last_comment_at=day(8))
    status = status_of(
        my_review("CHANGES_REQUESTED", day(8)),
        ev("commit", "alice", day(10)),
        threads=[thread],
        **reviewed("CHANGES_REQUESTED", day(8)),
    )
    assert (status.lane, status.confidence) == ("your_turn", "low")
    assert "1 thread of yours still has no reply" in status.reason


def test_push_alone_with_nothing_open_is_medium_confidence():
    status = status_of(
        my_review("COMMENTED", day(8)), ev("commit", "alice", day(10)), **reviewed("COMMENTED", day(8))
    )
    assert (status.lane, status.confidence) == ("your_turn", "medium")


def test_head_moved_counts_as_a_push_even_when_the_commits_are_not_in_the_history():
    status = status_of(my_review("COMMENTED", day(8)), **reviewed("COMMENTED", day(8), head_sha="new"))
    assert status.lane == "your_turn" and "pushed new commits" in status.reason


def test_force_push_is_not_reported_as_a_commit_count():
    status = status_of(
        my_review("COMMENTED", day(8)),
        ev("force_pushed", "alice", day(9)),
        *[ev("commit", "alice", day(9, hour)) for hour in (13, 14, 15)],
        **reviewed("COMMENTED", day(8)),
    )
    assert "pushed a rebased branch" in status.reason and "3 commits" not in status.reason


def test_re_request_is_my_turn():
    status = status_of(
        my_review("CHANGES_REQUESTED", day(8)),
        ev("commit", "alice", day(9)),
        asked_me(day(10)),
        **reviewed("CHANGES_REQUESTED", day(8), viewer_request="direct"),
    )
    assert status.lane == "your_turn"
    assert status.reason == "@alice re-requested your review 1 day ago, having pushed 1 commit."


def test_bot_activity_does_not_pass_the_turn():
    status = status_of(
        my_review("CHANGES_REQUESTED", day(8)),
        ev("review", "coderabbitai", day(9), state="COMMENTED", body="Automated findings", is_bot=True),
        ev("comment", "build-helper", day(10), body="Coverage report"),
        settings=StatusConfig(bots=("Build-Helper",)),
        **reviewed("CHANGES_REQUESTED", day(8), head_sha="old"),
    )
    assert status.lane == "their_turn"
    assert status.last_activity_at == day(8)


def test_unsubmitted_review_is_my_turn():
    status = status_of(asked_me(day(8)), row=row(viewer_request="direct", viewer_pending_at=day(10)))
    assert status.lane == "your_turn"
    assert status.reason == "You started a review 1 day ago and have not submitted it."


def test_starting_a_review_does_not_restart_the_wait():
    """Nobody else can see a review I have not submitted. Whoever was waiting on me still is."""
    # Alice asked on the 8th. To her, I have done nothing since.
    asked = status_of(asked_me(day(8)), row=row(viewer_request="direct", viewer_pending_at=day(10)))
    assert asked.since == day(8)
    # Alice answered my review on the 9th, and I began another on the 10th.
    answered = status_of(
        my_review("CHANGES_REQUESTED", day(7)),
        ev("comment", "alice", day(9), body="Fixed, PTAL"),
        **reviewed("CHANGES_REQUESTED", day(7), head_sha="old", viewer_pending_at=day(10)),
    )
    assert (answered.lane, answered.since) == ("your_turn", day(9))
    assert answered.reason == "You started a review 1 day ago and have not submitted it."
    # Nobody was waiting on me: it was Alice's turn. The wait runs from when I began.
    unasked = status_of(my_review("COMMENTED", day(7)), **reviewed("COMMENTED", day(7), head_sha="old", viewer_pending_at=day(10)))
    assert (unasked.lane, unasked.since) == ("your_turn", day(10))
    # Asked, but the request has gone from the history: nobody can say how long she has waited.
    forgotten = status_of(row=row(viewer_request="direct", viewer_pending_at=day(10)))
    assert (forgotten.lane, forgotten.since) == ("your_turn", None)


def test_draft_goes_back_to_the_author_once_i_have_weighed_in():
    status = status_of(my_review("COMMENTED", day(9)), **reviewed("COMMENTED", day(9), is_draft=1))
    assert status.lane == "their_turn" and "in draft" in status.reason and "draft" in status.notes


def test_draft_i_have_not_looked_at_is_not_started():
    status = status_of(asked_me(day(9)), row=row(viewer_request="direct", is_draft=1))
    assert status.lane == "not_started" and status.reason.endswith("It is still a draft.")


def test_watching_without_a_request():
    status = status_of(row=row(tracked_because='["watched_repo"]'))
    assert (status.lane, status.role) == ("not_started", "watching")


def test_my_approval_with_nothing_in_the_way_is_ready():
    status = status_of(
        my_review("APPROVED", day(10)), **reviewed("APPROVED", day(10), head_sha="old", review_decision="APPROVED")
    )
    assert status.lane == "ready"
    assert status.reason == "You approved 1 day ago and nothing stands in the way."


def test_my_approval_is_enough_whoever_else_is_still_asked():
    # openedx/openedx-platform#39533: one approval, checks passing, and three other reviewers still asked.
    for decision in ("APPROVED", None):      # None: a repository that needs no approval at all
        status = status_of(
            my_review("APPROVED", day(10)),
            requests=[("bob", "user"), ("carol", "user"), ("openedx/core", "team")],
            **reviewed("APPROVED", day(10), head_sha="old", review_decision=decision),
        )
        assert (status.lane, status.waiting_on, status.blockers) == ("ready", ("alice",), ())
        assert status.reason == "You approved 1 day ago and nothing stands in the way."


def test_my_approval_is_blocked_where_github_needs_another():
    status = status_of(
        my_review("APPROVED", day(10)),
        requests=[("bob", "user"), ("openedx/core", "team")],
        **reviewed("APPROVED", day(10), head_sha="old", review_decision="REVIEW_REQUIRED"),
    )
    assert (status.lane, status.waiting_on) == ("blocked", ("bob", "openedx/core"))
    assert status.reason == "You approved, but GitHub needs another approval. It is waiting on review from bob and openedx/core."

    alone = status_of(
        my_review("APPROVED", day(10)), **reviewed("APPROVED", day(10), head_sha="old", review_decision="REVIEW_REQUIRED")
    )
    assert (alone.lane, alone.confidence) == ("blocked", "medium")
    assert alone.reason == "You approved, but GitHub needs another approval and no one else is asked."


def test_my_approval_with_failing_checks_goes_to_the_author_whatever_github_needs():
    for decision in ("APPROVED", "REVIEW_REQUIRED"):
        failing = status_of(
            my_review("APPROVED", day(10)), requests=[("bob", "user")],
            **reviewed("APPROVED", day(10), head_sha="old", ci_state="FAILURE", review_decision=decision),
        )
        assert (failing.lane, failing.waiting_on) == ("their_turn", ("alice",))


def test_my_approval_with_failing_checks_or_another_objection_goes_to_the_author():
    failing = status_of(
        my_review("APPROVED", day(10)), **reviewed("APPROVED", day(10), head_sha="old", ci_state="FAILURE")
    )
    assert (failing.lane, failing.reason) == ("their_turn", "You approved, but checks are failing.")

    approved = reviewed("APPROVED", day(10), head_sha="old")
    approved["reviews"]["bob"] = Review("CHANGES_REQUESTED", day(10))
    objected = status_of(my_review("APPROVED", day(10)), **approved)
    assert (objected.lane, objected.reason) == ("their_turn", "You approved, but @bob requested changes.")


def test_push_after_my_approval_is_a_note_not_my_turn():
    status = status_of(
        my_review("APPROVED", day(9)),
        ev("commit", "alice", day(10)),
        **reviewed("APPROVED", day(9), review_decision="APPROVED"),
    )
    assert status.lane == "ready" and "1 commit pushed since your approval" in status.notes


def test_mention_after_my_approval_is_my_turn():
    status = status_of(
        my_review("APPROVED", day(9)),
        ev("comment", "alice", day(10), body="@Me could you merge this?"),
        **reviewed("APPROVED", day(9), head_sha="old", review_decision="APPROVED"),
    )
    assert (status.lane, status.confidence) == ("your_turn", "medium")


def test_quiet_for_too_long_is_stalled_and_remembers_whose_turn_it_was():
    status = status_of(
        my_review("CHANGES_REQUESTED", "2026-11-01T12:00:00Z"),
        **reviewed("CHANGES_REQUESTED", "2026-11-01T12:00:00Z", head_sha="old"),
    )
    assert (status.lane, status.was, status.waiting_on) == ("stalled", "their_turn", ("alice",))
    assert status.reason.startswith("Quiet for 5 weeks. Before that: waiting on @alice")


def test_not_started_goes_stalled_like_any_other_lane():
    status = status_of(asked_me("2026-10-01T12:00:00Z"), row=row(viewer_request="direct"))
    assert (status.lane, status.was, status.stalled_at) == ("stalled", "not_started", "2026-10-29T12:00:00Z")
    assert status.reason.startswith("Quiet for 10 weeks. Before that: @alice asked for your review")
    # Asked for in the last four weeks, it waits in Not started.
    assert status_of(asked_me(day(1)), row=row(viewer_request="direct")).lane == "not_started"


def test_a_pin_keeps_a_pull_request_out_of_stalled():
    pinned = status_of(asked_me("2026-10-01T12:00:00Z"), row=row(viewer_request="direct"), stall=False)
    assert (pinned.lane, pinned.stalled_at) == ("not_started", None)


def test_how_long_it_takes_to_stall_is_a_setting():
    asked = asked_me(day(1))
    assert status_of(asked, row=row(viewer_request="direct"), settings=StatusConfig(stalled_after_days=7)).lane == "stalled"
    assert status_of(asked, row=row(viewer_request="direct"), settings=StatusConfig(stalled_after_days=14)).lane == "not_started"


def test_blocked_label_wins():
    status = status_of(
        my_review("COMMENTED", day(8)),
        ev("comment", "alice", day(10), body="done"),
        labels=["Blocked by other work"],
        **reviewed("COMMENTED", day(8), head_sha="old"),
    )
    assert (status.lane, status.was) == ("blocked", "your_turn")
    assert status.reason.startswith("Labeled “Blocked by other work”. Otherwise: @alice replied")


# ----------------------------------------------------------------- author


def mine(**overrides) -> dict:
    return row(author=ME, viewer_is_author=1, tracked_because='["authored"]', **overrides)


def test_my_draft_is_not_started():
    status = status_of(row=mine(is_draft=1, ci_state="FAILURE"))
    assert (status.lane, status.role, status.reason) == ("not_started", "author", "Your draft. It is not in review yet.")


def test_my_pull_request_with_no_reviewer_asked():
    assert status_of(row=mine()).reason == "Open, but no reviewer has been asked."


def test_waiting_for_a_first_review():
    status = status_of(
        ev("review_requested", ME, day(9), extra={"reviewer": "bob", "reviewer_kind": "user"}),
        requests=[("bob", "user")],
        row=mine(),
    )
    assert (status.lane, status.waiting_on) == ("their_turn", ("bob",))
    assert status.reason == "Waiting for a first review from bob, asked 2 days ago."


def test_failing_checks_before_any_review_are_mine_to_fix():
    status = status_of(requests=[("bob", "user")], row=mine(ci_state="FAILURE"))
    assert (status.lane, status.confidence) == ("your_turn", "medium")


def test_feedback_after_my_last_push_is_my_turn():
    status = status_of(
        ev("commit", ME, day(8)),
        ev("review", "bob", day(10), state="CHANGES_REQUESTED", body="Please rename this"),
        threads=[Thread(False, "bob", False, "bob", day(10))],
        reviews={"bob": Review("CHANGES_REQUESTED", day(10))},
        row=mine(),
    )
    assert status.lane == "your_turn"
    assert status.reason == "@bob requested changes 1 day ago. 1 thread still open."


def test_after_i_respond_it_is_the_reviewers_turn():
    status = status_of(
        ev("review", "bob", day(8), state="CHANGES_REQUESTED", body="Please rename this"),
        ev("commit", ME, day(10)),
        reviews={"bob": Review("CHANGES_REQUESTED", day(8))},
        row=mine(),
    )
    assert (status.lane, status.waiting_on) == ("their_turn", ("bob",))
    assert status.reason == "Waiting on @bob to look again since your update 1 day ago."


def test_my_approved_pull_request_is_ready_unless_checks_fail():
    events = (ev("commit", ME, day(8)), ev("review", "bob", day(10), state="APPROVED", body="LGTM"))
    reviews = {"bob": Review("APPROVED", day(10))}
    ready = status_of(*events, reviews=reviews, row=mine(review_decision="APPROVED"))
    assert (ready.lane, ready.reason) == ("ready", "Approved by @bob and nothing stands in the way.")

    failing = status_of(*events, reviews=reviews, row=mine(review_decision="APPROVED", ci_state="FAILURE"))
    assert (failing.lane, failing.reason) == ("your_turn", "Checks are failing.")


def test_bot_review_on_my_pull_request_does_not_count_as_review():
    status = status_of(
        ev("review", "coderabbitai", day(10), state="COMMENTED", body="Automated findings", is_bot=True),
        reviews={"coderabbitai": Review("CHANGES_REQUESTED", day(10), is_bot=True)},
        row=mine(),
    )
    assert status.reason == "Open, but no reviewer has been asked."


# --------------------------------------------------------------- override


def test_override_holds_until_there_is_new_activity():
    waiting = status_of(my_review("CHANGES_REQUESTED", day(9)), **reviewed("CHANGES_REQUESTED", day(9), head_sha="old"))
    moved = apply_override(waiting, "blocked", day(10), NOW)
    assert (moved.lane, moved.was, moved.rules_lane, moved.overridden) == ("blocked", "their_turn", "their_turn", True)
    assert moved.reason.startswith("You moved this here from Their turn 1 day ago. The rules say: waiting on @alice")

    # Where the rules put it where you did, there is no other lane to name, and that is the one it goes back to.
    same = apply_override(waiting, "their_turn", day(10), NOW)
    assert (same.lane, same.rules_lane, same.overridden) == ("their_turn", "their_turn", True)
    assert same.reason.startswith("You moved this here 1 day ago. The rules say: waiting on @alice")

    earlier = apply_override(waiting, "blocked", day(8), NOW)  # set before the last activity
    assert (earlier.lane, earlier.overridden) == ("their_turn", False)


def test_override_ignores_unknown_lanes():
    waiting = status_of(my_review("COMMENTED", day(9)), **reviewed("COMMENTED", day(9), head_sha="old"))
    assert apply_override(waiting, "nonsense", day(10), NOW) == waiting
    assert apply_override(waiting, None, None, NOW) == waiting


# ------------------------------------------------------- Claude sessions


def test_a_claude_review_in_hand_means_the_review_has_begun():
    not_started = status_of(asked_me(day(9)), row=row(viewer_request="direct"))
    sentence = "Claude finished a first pass 10m ago. You have not opened it yet."
    status = apply_session(not_started, "ready", sentence, day(11, 11), SETTINGS, NOW, began_at=day(10))
    assert (status.lane, status.was, status.waiting_on) == ("your_turn", "not_started", ("you",))
    assert status.reason == sentence
    # Alice has waited since she asked. A review she cannot see yet does not restart that.
    assert status.since == day(9)


def test_a_session_with_no_sentence_moves_the_row_but_keeps_the_rules_words():
    not_started = status_of(asked_me(day(9)), row=row(viewer_request="direct"))
    status = apply_session(not_started, "open", None, day(11, 11), SETTINGS, NOW)
    assert (status.lane, status.was, status.waiting_on) == ("your_turn", "not_started", ("you",))
    assert status.reason == not_started.reason


def test_a_session_leaves_lanes_the_rules_are_sure_of_alone():
    theirs = status_of(
        asked_me(day(8)), my_review("CHANGES_REQUESTED", day(9)), **reviewed("CHANGES_REQUESTED", day(9), head_sha="old")
    )
    assert theirs.lane == "their_turn"
    assert apply_session(theirs, "waiting", "Claude is waiting for you.", day(11, 11), SETTINGS, NOW) is theirs


def test_a_failed_or_forgotten_session_does_not_count():
    not_started = status_of(asked_me(day(9)), row=row(viewer_request="direct"))
    for kind in ("failed", "stopped", None):
        assert apply_session(not_started, kind, "It did not finish.", day(11, 11), SETTINGS, NOW) is not_started
    # Untouched for as long as it takes a pull request to stall: no longer "in hand".
    old = "2026-11-01T12:00:00Z"
    assert apply_session(not_started, "open", "You opened it.", old, SETTINGS, NOW) is not_started


def test_a_new_session_revives_a_stalled_review_and_a_manual_lane_still_wins():
    stalled = status_of(
        my_review("CHANGES_REQUESTED", "2026-11-01T12:00:00Z"),
        **reviewed("CHANGES_REQUESTED", "2026-11-01T12:00:00Z", head_sha="old"),
    )
    assert stalled.lane == "stalled"
    revived = apply_session(stalled, "running", "Claude started a first pass 2m ago.", day(11, 11), SETTINGS, NOW, began_at=day(11, 10))
    assert (revived.lane, revived.was) == ("your_turn", "their_turn")
    # It was the author's turn, so nobody was waiting on me. The wait runs from when I asked for the review.
    assert revived.since == day(11, 10)
    moved = apply_override(revived, "blocked", day(11, 11), NOW)
    assert moved.lane == "blocked" and moved.overridden


# ------------------------------------------------------ Claude's readings


@dataclass
class Reading:
    """Stands in for ai.Verdict: only what apply_verdict looks at."""

    next_move: str
    confidence: str = "high"
    reason: str = "Alice says it is ready for another look."
    waiting_on: str = ""


def waiting_on_author():
    return status_of(asked_me(day(8)), my_review("CHANGES_REQUESTED", day(9)), **reviewed("CHANGES_REQUESTED", day(9), head_sha="old"))


def author_replied():
    return status_of(
        my_review("CHANGES_REQUESTED", day(8)), ev("comment", "alice", day(9), body="Thanks, will do"),
        **reviewed("CHANGES_REQUESTED", day(8), head_sha="old"),
    )


def pushed_without_a_word():
    mine = Thread(is_resolved=False, started_by=ME, started_by_bot=False, last_author=ME, last_comment_at=day(8))
    return status_of(
        my_review("CHANGES_REQUESTED", day(8)), ev("commit", "alice", day(9), body="wip"),
        threads=[mine], **reviewed("CHANGES_REQUESTED", day(8)),
    )


def test_a_reading_moves_a_pull_request_between_your_turn_and_theirs():
    theirs = waiting_on_author()
    assert theirs.lane == "their_turn"
    moved = apply_verdict(theirs, Reading("you", "medium"))
    assert (moved.lane, moved.was, moved.read, moved.waiting_on) == ("your_turn", "their_turn", "moved", ("you",))
    assert moved.reason == "Alice says it is ready for another look."
    assert moved.rules_reason == theirs.reason


def test_leaving_your_turn_takes_a_reading_as_sure_as_the_rules():
    yours = author_replied()
    assert (yours.lane, yours.confidence) == ("your_turn", "high")
    not_yet = Reading("author", "medium", "Alice says she will get to it next week.", "@alice")
    assert apply_verdict(yours, not_yet) is yours
    sure = apply_verdict(yours, Reading("author", "high", "Alice says she will get to it next week.", "@alice"))
    assert (sure.lane, sure.read, sure.waiting_on) == ("their_turn", "moved", ("@alice",))


def test_a_reading_settles_what_the_rules_were_unsure_of():
    unsure = pushed_without_a_word()
    assert (unsure.lane, unsure.confidence) == ("your_turn", "low")
    settled = apply_verdict(unsure, Reading("you", "medium", "Alice replied 'Done' on every thread."))
    assert (settled.lane, settled.confidence, settled.read) == ("your_turn", "medium", "settled")
    assert settled.reason == "Alice replied 'Done' on every thread."
    # And when the rules were only guessing, a fairly sure reading may also take it out of Your turn.
    moved = apply_verdict(unsure, Reading("author", "medium", "The commit is marked work in progress."))
    assert (moved.lane, moved.read) == ("their_turn", "moved")


def test_a_reading_that_agrees_with_confident_rules_changes_nothing():
    theirs = waiting_on_author()
    assert apply_verdict(theirs, Reading("author", "high")) is theirs


def nudged_reviewer():
    """As openedx/openedx-authz#704 stood: Bob approved with nits, Alice answered and asked him again, and you,
    who only watch it, asked Bob to merge. The rules take your comment for feedback to the author."""
    return status_of(
        asked("bob", day(8)),
        ev("review", "bob", day(8, 22), state="APPROVED", body="Approving, with a couple of nits"),
        ev("force_pushed", "alice", day(10, 7)),
        asked("bob", day(10, 8)),
        ev("comment", ME, day(11, 10), body="@bob: If this is good to merge, could you please do so?"),
        row=watched(review_decision="APPROVED"), reviews={"bob": Review("APPROVED", day(8, 22))},
        requests=[("bob", "user")],
    )


def test_a_reading_in_the_same_lane_names_who_it_waits_on_when_the_rules_name_someone_else():
    rules = nudged_reviewer()
    assert (rules.lane, rules.role, rules.waiting_on) == ("their_turn", "watching", ("alice",))
    assert rules.reason == "Waiting on @alice since @me commented 2 hours ago."
    read = apply_verdict(rules, Reading("reviewers", "medium", "Bob approved, and you asked him to merge.", "@bob to merge"))
    assert (read.lane, read.read, read.waiting_on) == ("their_turn", "noted", ("@bob to merge",))
    assert (read.reason, read.rules_reason) == ("Bob approved, and you asked him to merge.", rules.reason)


def test_a_reading_in_the_same_lane_keeps_the_rules_when_it_names_anyone_they_wait_on():
    # As openedx/openedx-authz#705 stood: the rules wait on three reviewers, the reading on one of them.
    three = status_of(
        asked("bob", day(9, 13)), ev("review", "bob", day(10, 22), state="COMMENTED", body="A few thoughts"),
        ev("force_pushed", "alice", day(11, 9)), asked("bob", day(11, 9)),
        row=watched(), requests=[("carol", "user"), ("dave", "user"), ("bob", "user")],
    )
    assert apply_verdict(three, Reading("reviewers", "medium", "Bob still has to look again.", "@Bob")) is three
    theirs = waiting_on_author()
    assert apply_verdict(theirs, Reading("author", "high", "Alice has not pushed yet.", "@alice and @bob's nits")) is theirs
    # A reading that names nobody has no one to put in the rules' place.
    rules = nudged_reviewer()
    assert apply_verdict(rules, Reading("reviewers", "high", "The reviewers have the next move.", "the reviewers")) is rules
    # In Your turn the one waited on is you, whatever name the reading gives you.
    mine = status_of(ev("review", "bob", day(9), state="CHANGES_REQUESTED", body="Please fix"),
                     row=row(author=ME, viewer_is_author=1), reviews={"bob": Review("CHANGES_REQUESTED", day(9))})
    assert apply_verdict(mine, Reading("author", "high", "Bob asked for changes.", "@me")) is mine


def test_a_masked_reading_in_the_same_lane_gives_only_the_names():
    read = apply_verdict(nudged_reviewer(), Reading("reviewers", "medium", "Bob approved; merge it.", "@bob to merge"), hide_words=True)
    assert (read.lane, read.read) == ("their_turn", "noted")
    assert read.reason == "Claude reads it as waiting on @bob. Its reasons are hidden while masked."


def test_low_confidence_and_unclear_readings_are_ignored():
    theirs = waiting_on_author()
    assert apply_verdict(theirs, Reading("you", "low")) is theirs
    assert apply_verdict(theirs, Reading("unclear", "high")) is theirs
    assert apply_verdict(theirs, None) is theirs


def test_waiting_on_others_is_blocked_for_a_reviewer_and_their_turn_for_an_author():
    theirs = waiting_on_author()
    blocked = apply_verdict(theirs, Reading("reviewers", "medium", "Alice is waiting for Bob to reply first.", "@bob"))
    assert (blocked.lane, blocked.waiting_on) == ("blocked", ("@bob",))
    outside = apply_verdict(theirs, Reading("outside", "medium", "It waits on the 4.2 release.", "the 4.2 release"))
    assert (outside.lane, outside.waiting_on) == ("blocked", ("the 4.2 release",))

    mine = status_of(ev("review", "bob", day(9), state="CHANGES_REQUESTED", body="Please fix"),
                     row=row(author=ME, viewer_is_author=1), reviews={"bob": Review("CHANGES_REQUESTED", day(9))})
    assert (mine.lane, mine.role) == ("your_turn", "author")
    waiting = apply_verdict(mine, Reading("reviewers", "high", "You answered Bob; he has not replied.", "@bob"))
    assert waiting.lane == "their_turn"
    # "author" should never come back for your own pull request, but if it does it means you.
    assert apply_verdict(mine, Reading("author", "high")) is mine


def test_facts_outrank_any_reading():
    pending = status_of(asked_me(day(9)), row=row(viewer_request="direct", viewer_pending_at=day(10)))
    assert pending.firm and pending.lane == "your_turn"
    assert apply_verdict(pending, Reading("author", "high")) is pending

    failing = status_of(row=row(author=ME, viewer_is_author=1, ci_state="FAILURE"), requests=[("bob", "user")])
    assert failing.firm and failing.lane == "your_turn"
    assert apply_verdict(failing, Reading("reviewers", "high")) is failing

    labeled = status_of(asked_me(day(8)), my_review("CHANGES_REQUESTED", day(9)), labels=["blocked by legal"],
                        **reviewed("CHANGES_REQUESTED", day(9), head_sha="old"))
    assert labeled.lane == "blocked"
    assert apply_verdict(labeled, Reading("you", "high")) is labeled


def test_a_reading_never_starts_a_review_for_you():
    unstarted = status_of(asked_me(day(9)), row=row(viewer_request="direct"))
    assert apply_verdict(unstarted, Reading("you", "high")) is unstarted
    # But it can say the author is not ready, or that the whole thing is blocked.
    noted = apply_verdict(unstarted, Reading("author", "medium", "Alice says not to review it yet."))
    assert (noted.lane, noted.read, noted.notes[-1]) == ("not_started", "noted", "not ready yet")
    assert noted.reason == "Alice says not to review it yet."
    blocked = apply_verdict(unstarted, Reading("outside", "medium", "It waits on a product decision.", "the product team"))
    assert (blocked.lane, blocked.was, blocked.read) == ("blocked", "not_started", "moved")


def a_stalled_review(**changes):
    return status_of(
        my_review("CHANGES_REQUESTED", "2026-11-01T12:00:00Z"),
        **reviewed("CHANGES_REQUESTED", "2026-11-01T12:00:00Z", head_sha="old", **changes),
    )


def test_a_stalled_pull_request_that_waits_on_you_comes_back():
    stalled = a_stalled_review()
    assert (stalled.lane, stalled.confidence) == ("stalled", "high")
    back = apply_verdict(stalled, Reading("you", "high", "Alice asked you to look again."))
    assert (back.lane, back.was, back.read, back.waiting_on) == ("your_turn", "stalled", "moved", ("you",))
    assert back.reason == "Quiet for 5 weeks. Alice asked you to look again."       # it still says how long it has sat
    assert back.rules_reason == stalled.reason
    assert back.since == stalled.since                                              # and sorts by how long you have been awaited


def test_a_stalled_review_you_never_began_comes_back_to_not_started():
    stalled = status_of(asked_me("2026-10-01T12:00:00Z"), row=row(viewer_request="direct"))
    back = apply_verdict(stalled, Reading("you", "high", "Alice still wants your review."))
    # Waiting on you, it is back in view, but Claude never starts a review for you.
    assert (back.lane, back.was, back.stalled_at) == ("not_started", "stalled", None)


def test_a_stalled_pull_request_needs_a_reading_as_sure_as_the_rules_to_come_back():
    stalled = a_stalled_review()
    noted = apply_verdict(stalled, Reading("you", "medium", "Alice may be waiting on you."))
    assert (noted.lane, noted.was, noted.read) == ("stalled", "your_turn", "noted")
    assert noted.reason == "Quiet for 5 weeks. Alice may be waiting on you."

    # Where the rules were only fairly sure before it went quiet, a fairly sure reading is enough.
    pushed = status_of(
        my_review("CHANGES_REQUESTED", "2026-11-01T12:00:00Z"), ev("commit", "alice", "2026-11-02T12:00:00Z", body="Fix it"),
        **reviewed("CHANGES_REQUESTED", "2026-11-01T12:00:00Z"),
    )
    assert (pushed.lane, pushed.confidence) == ("stalled", "medium")
    assert apply_verdict(pushed, Reading("you", "medium", "Alice pushed the fix you asked for.")).lane == "your_turn"


def test_a_stalled_pull_request_waiting_on_someone_else_stays_stalled():
    stalled = a_stalled_review()
    for move in ("author", "reviewers"):
        noted = apply_verdict(stalled, Reading(move, "high", "Alice has not replied."))
        assert (noted.lane, noted.read) == ("stalled", "noted")
        assert noted.reason == "Quiet for 5 weeks. Alice has not replied."
    assert apply_verdict(stalled, Reading("outside", "medium", "It waits on the 4.2 release.")).lane == "blocked"

    # A fact still outranks the reading: failing checks on your own stalled pull request are yours either way.
    mine = status_of(row=row(author=ME, viewer_is_author=1, ci_state="FAILURE", updated_at="2026-11-01T12:00:00Z"), requests=[("bob", "user")])
    assert (mine.lane, mine.firm) == ("stalled", True)
    assert apply_verdict(mine, Reading("you", "high")) is mine


def test_an_approval_is_only_disturbed_by_a_sure_reading():
    approved = status_of(
        asked_me(day(8)), my_review("APPROVED", day(9)),
        row=row(viewer_review_state="APPROVED", viewer_review_at=day(9), viewer_review_sha="head", review_decision="APPROVED"),
        reviews={ME: Review("APPROVED", day(9))},
    )
    assert approved.lane == "ready"
    for move in ("reviewers", "outside", "you"):
        assert apply_verdict(approved, Reading(move, "medium", "Perhaps someone wants a word first.")) is approved
    waiting = apply_verdict(approved, Reading("reviewers", "high", "Alice said to wait for Bob's review.", "@bob"))
    assert (waiting.lane, waiting.was, waiting.read, waiting.blockers) == ("blocked", "ready", "moved", ("@bob",))
    frozen = apply_verdict(approved, Reading("outside", "high", "Merging waits on the code freeze.", "the code freeze"))
    assert (frozen.lane, frozen.blockers) == ("blocked", ("the code freeze",))
    asked = apply_verdict(approved, Reading("you", "high", "Alice asked whether you want the flag renamed."))
    assert (asked.lane, asked.waiting_on) == ("your_turn", ("you",))


def test_an_author_reading_leaves_an_approval_in_ready():
    """Claude answers "author" when the author only has to merge, as it did on openedx/openedx-platform#39533."""
    approved = status_of(
        asked_me(day(8)), my_review("APPROVED", day(9)),
        row=row(viewer_review_state="APPROVED", viewer_review_at=day(9), viewer_review_sha="head", review_decision="APPROVED"),
        reviews={ME: Review("APPROVED", day(9))}, requests=[("bob", "user")],
    )
    assert approved.lane == "ready"
    for confidence in ("medium", "high"):
        assert apply_verdict(approved, Reading("author", confidence, "Merging is Alice's move.", "@alice")) is approved


def test_an_explicit_wait_takes_any_approved_pull_request_to_blocked():
    """Yours, or one you only watch, waits on other reviewers in Their turn until it is approved; after that, Blocked."""
    approval = {"reviews": {"bob": Review("APPROVED", day(10))}, "requests": [("carol", "user")]}
    yours = status_of(ev("commit", ME, day(8)), ev("review", "bob", day(10), state="APPROVED"),
                      row=mine(review_decision="APPROVED"), **approval)
    watching = status_of(ev("review", "bob", day(10), state="APPROVED"), row=watched(review_decision="APPROVED"), **approval)
    for status, role in ((yours, "author"), (watching, "watching")):
        assert (status.lane, status.role) == ("ready", role)
        wait = Reading("reviewers", "high", "Bob asked for Carol's sign-off before merging.", "@carol")
        assert (apply_verdict(status, wait).lane, apply_verdict(status, wait).blockers) == ("blocked", ("@carol",))
        assert apply_verdict(status, Reading("reviewers", "medium", "Carol may still look.", "@carol")) is status
        assert apply_verdict(status, Reading("author", "high", "Merging is next.")) is status


def test_a_thank_you_mention_falls_back_to_what_the_rules_know():
    thanks = ev("comment", "alice", day(10), body="Thanks @me!")
    mentioned = status_of(
        asked_me(day(8)), my_review("APPROVED", day(9)), thanks,
        row=row(viewer_review_state="APPROVED", viewer_review_at=day(9), viewer_review_sha="head", review_decision="APPROVED"),
        reviews={ME: Review("APPROVED", day(9))},
    )
    assert (mentioned.lane, mentioned.confidence) == ("your_turn", "medium")
    assert mentioned.otherwise.lane == "ready"
    # Claude may say "author" or "outside"; either way the pull request lands where the rules would put it.
    for move in ("author", "outside", "reviewers"):
        settled = apply_verdict(mentioned, Reading(move, "medium", "Alice only thanked you."))
        assert (settled.lane, settled.read, settled.was) == ("ready", "moved", "your_turn")
        assert settled.reason.startswith("You approved") and settled.rules_reason.startswith("@alice mentioned you")
    assert apply_verdict(mentioned, Reading("you", "high")) is mentioned
    assert apply_verdict(mentioned, Reading("author", "low")) is mentioned
    # Unless the reading is sure that it waits on someone else. Then it goes where it would have gone from Ready.
    waiting = apply_verdict(mentioned, Reading("reviewers", "high", "Alice said to wait for Bob.", "@bob"))
    assert (waiting.lane, waiting.was, waiting.read, waiting.otherwise) == ("blocked", "your_turn", "moved", None)
    assert (waiting.reason, waiting.blockers) == ("Alice said to wait for Bob.", ("@bob",))
    assert waiting.rules_reason.startswith("@alice mentioned you")


def test_a_masked_pull_request_keeps_claudes_words_off_the_page():
    theirs = waiting_on_author()
    moved = apply_verdict(theirs, Reading("you", "high", "Alice fixed the SQL injection in search."), hide_words=True)
    assert moved.lane == "your_turn"
    assert "SQL" not in moved.reason and "hidden while masked" in moved.reason


def test_a_manual_lane_still_wins_and_says_whose_reading_it_overrides():
    moved = apply_verdict(waiting_on_author(), Reading("you", "high"))
    by_hand = apply_override(moved, "blocked", day(11), NOW)
    assert by_hand.lane == "blocked" and by_hand.overridden
    assert "Claude reads it as: alice says it is ready" in by_hand.reason


# ------------------------------------------------------------- who is blocking


def test_the_rules_name_who_a_blocked_pull_request_waits_on():
    approved = status_of(
        asked_me(day(8)), my_review("APPROVED", day(9)),
        row=row(viewer_review_state="APPROVED", viewer_review_at=day(9), viewer_review_sha="head"),
        reviews={ME: Review("APPROVED", day(9))}, requests=[("bob", "user"), ("openedx/core", "team"), (ME, "user")],
    )
    assert (approved.lane, approved.blockers) == ("blocked", ("@bob", "openedx/core"))

    alone = status_of(
        asked_me(day(8)), my_review("APPROVED", day(9)),
        row=row(viewer_review_state="APPROVED", viewer_review_at=day(9), viewer_review_sha="head"), reviews={ME: Review("APPROVED", day(9))},
    )
    assert (alone.lane, alone.blockers) == ("blocked", ("another approval",))

    labeled = status_of(asked_me(day(9)), row=row(viewer_request="direct"), labels=["blocked by legal"])
    assert (labeled.lane, labeled.blockers) == ("blocked", ("the “blocked by legal” label",))
    assert waiting_on_author().blockers == ()


def test_people_are_picked_out_of_what_claude_says_it_waits_on():
    assert blockers_in("@alice and @bob-2's replies, then the author") == ("@alice", "@bob-2")
    assert blockers_in("@openedx/core-team, and @alice again; cc @alice") == ("@openedx/core-team", "@alice")
    assert blockers_in("the 4.2 release of  django-waffle") == ("the 4.2 release of django-waffle",)
    assert blockers_in("mail to someone@example.com") == ("mail to someone@example.com",)      # an address is not a person here
    assert blockers_in("") == () and blockers_in(None) == ()
    # For a masked pull request only names survive: the phrase could give its subject away.
    assert blockers_in("the embargo date", names_only=True) == ()
    assert blockers_in("@erin, about the embargo", names_only=True) == ("@erin",)

    blocked = apply_verdict(waiting_on_author(), Reading("reviewers", "medium", "Alice waits for Bob.", "@bob and @carol"))
    assert (blocked.lane, blocked.blockers) == ("blocked", ("@bob", "@carol"))
    moved = apply_verdict(waiting_on_author(), Reading("you", "medium", "Alice says ready.", "@bob"))
    assert (moved.lane, moved.blockers) == ("your_turn", ())


# ----------------------------------------------------------------- snooze


def test_snoozing_keeps_a_row_in_its_lane_until_someone_next_acts():
    yours = author_replied()
    snoozed = apply_snooze(yours, day(10), NOW)
    assert (snoozed.lane, snoozed.snoozed, snoozed.overridden) == ("your_turn", True, False)
    assert snoozed.reason.startswith(
        "Snoozed 1 day ago. It wakes in 6 days, or sooner if someone acts on it. Before that: @alice replied once"
    )
    # Snoozed before the latest activity: the snooze is spent.
    assert apply_snooze(yours, day(8, 13), NOW) is yours
    # A lane you chose by hand stays as it was.
    blocked = apply_snooze(apply_override(yours, "blocked", day(10), NOW), day(11), NOW)
    assert (blocked.lane, blocked.overridden, blocked.snoozed) == ("blocked", True, True)


def test_a_snooze_runs_out_after_a_week():
    yours = author_replied()
    just_set = apply_snooze(yours, day(11), NOW + timedelta(minutes=1))
    assert "It wakes in 7 days" in just_set.reason              # time left is rounded up, not down
    assert "wakes in 3 hours" in apply_snooze(yours, day(11), NOW + timedelta(days=6, hours=21, minutes=30)).reason
    last_hour = apply_snooze(yours, day(11), NOW + timedelta(days=6, hours=23, minutes=30))
    assert last_hour.snoozed and "wakes in under an hour" in last_hour.reason

    ended = apply_snooze(yours, day(11), NOW + timedelta(days=7))
    assert (ended.lane, ended.snoozed, ended.reason) == ("your_turn", False, yours.reason)
    assert ended.notes[-1] == "snooze ended"                    # so the row says why it is back


def test_a_snooze_can_be_left_without_a_time_limit_and_a_lane_you_chose_never_runs_out_by_itself():
    yours = author_replied()
    much_later = NOW + timedelta(days=400)
    forever = apply_snooze(yours, day(11), much_later, snooze_days=0)
    assert forever.snoozed and "until someone next acts on it" in forever.reason
    assert not apply_snooze(yours, day(11), NOW + timedelta(days=3), snooze_days=2).snoozed
    assert apply_override(yours, "blocked", day(11), much_later).lane == "blocked"
