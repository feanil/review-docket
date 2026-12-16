import json
from pathlib import Path

import pytest

from review_docket import db, grouping
from review_docket.config import parse_config
from review_docket.sync import Syncer

from .fakes import FakeGitHub, issue_node, pr_node, stub_of

CORE = "openedx/openedx-core"
PLATFORM = "openedx/openedx-platform"


def make_config(**sections):
    return parse_config(sections, base_dir=Path("/unused"))


@pytest.fixture
def conn():
    connection = db.connect_memory()
    yield connection
    connection.close()


def sync(conn, github, config=None, **options):
    return Syncer(config or make_config(), conn, github).run(**options)


def pr_row(conn, pr_id):
    return conn.execute("SELECT * FROM pull_requests WHERE id = ?", (pr_id,)).fetchone()


def relations(conn):
    return {tuple(row) for row in conn.execute("SELECT from_pr, to_pr, kind FROM pr_relations")}


def test_tracks_pull_requests_and_records_why(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1), "review-requested:@me", "commenter:@me")
    github.add_pr(pr_node("PR2", CORE, 2, viewerDidAuthor=True, author={"login": "me"}), "author:@me")

    stats = sync(conn, github)

    assert stats.tracked == 2 and stats.fetched == 2
    first, second = pr_row(conn, "PR1"), pr_row(conn, "PR2")
    assert json.loads(first["tracked_because"]) == ["engaged", "review_requested"]
    assert first["viewer_request"] == "team"  # requested, but not by name
    assert first["ci_state"] == "SUCCESS"
    assert json.loads(second["tracked_because"]) == ["authored"]
    assert second["viewer_is_author"] == 1


def test_direct_review_request_is_told_apart_from_a_team_request(conn):
    github = FakeGitHub(viewer="Me")
    request = {"requestedReviewer": {"__typename": "User", "login": "me"}}
    team = {"requestedReviewer": {"__typename": "Team", "slug": "core", "organization": {"login": "openedx"}}}
    github.add_pr(pr_node("PR1", CORE, 1, reviewRequests={"nodes": [request, team]}), "review-requested:@me")

    sync(conn, github)

    assert pr_row(conn, "PR1")["viewer_request"] == "direct"
    requested = {tuple(row) for row in conn.execute("SELECT reviewer, kind FROM pr_review_requests")}
    assert requested == {("me", "user"), ("openedx/core", "team")}


def test_unchanged_pull_requests_are_not_refetched(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)
    assert github.count("PrDetails") == 1

    stats = sync(conn, github)
    assert github.count("PrDetails") == 1
    assert stats.unchanged == 1 and stats.fetched == 0

    pr["updatedAt"] = "2026-12-03T00:00:00Z"
    pr["title"] = "Renamed"
    sync(conn, github)
    assert github.count("PrDetails") == 2
    assert pr_row(conn, "PR1")["title"] == "Renamed"


def test_ci_result_updates_without_a_detail_fetch(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)

    pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = {"state": "FAILURE"}
    sync(conn, github)

    assert github.count("PrDetails") == 1
    assert pr_row(conn, "PR1")["ci_state"] == "FAILURE"


def test_unsubmitted_review_is_noticed_without_a_detail_fetch(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1), "review-requested:@me")
    sync(conn, github)
    assert pr_row(conn, "PR1")["viewer_pending_at"] is None

    # Starting a review does not move the pull request's updatedAt.
    pr["pendingReviews"] = {"nodes": [{"createdAt": "2026-12-05T00:00:00Z", "body": "Draft so far."}]}
    sync(conn, github)
    assert github.count("PrDetails") == 1
    assert pr_row(conn, "PR1")["viewer_pending_at"] == "2026-12-05T00:00:00Z"
    assert pr_row(conn, "PR1")["viewer_pending_body"] == "Draft so far."      # it can name the session drafting it

    pr["pendingReviews"] = {"nodes": []}  # submitted or discarded
    sync(conn, github)
    assert pr_row(conn, "PR1")["viewer_pending_at"] is None and pr_row(conn, "PR1")["viewer_pending_body"] is None


def test_timeline_rows_that_github_dropped_are_forgotten(conn):
    def commit(event_id, oid):
        return {"__typename": "PullRequestCommit", "id": event_id,
                "prCommit": {"oid": oid, "committedDate": "2026-12-02T09:00:00Z", "messageHeadline": oid,
                             "author": {"name": "Alice", "user": {"login": "alice"}}}}

    def note(event_id):
        return {"__typename": "IssueComment", "id": event_id, "author": {"__typename": "User", "login": "alice"},
                "createdAt": "2026-12-02T10:00:00Z", "url": "u", "body": "a comment"}

    pending = {"__typename": "PullRequestReview", "id": "R1", "author": {"__typename": "User", "login": "me"},
               "reviewState": "PENDING", "submittedAt": None, "createdAt": "2026-12-02T11:00:00Z", "url": "u",
               "body": "", "reviewCommit": {"oid": "a"}, "comments": {"totalCount": 2}}
    github = FakeGitHub()
    pr = github.add_pr(
        pr_node("PR1", CORE, 1, timelineItems={"totalCount": 4, "nodes": [commit("C1", "a"), commit("C2", "b"), note("N1"), pending]}),
        "author:@me",
    )
    sync(conn, github)
    assert sorted(row["id"] for row in conn.execute("SELECT id FROM pr_events")) == ["C1", "C2", "N1"]

    # A force-push replaces both commits, and the comment is deleted.
    pr["timelineItems"] = {"totalCount": 1, "nodes": [commit("C3", "c")]}
    pr["updatedAt"] = "2026-12-03T00:00:00Z"
    sync(conn, github)
    assert sorted(row["id"] for row in conn.execute("SELECT id FROM pr_events")) == ["C3"]


def test_full_sync_refetches_everything(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)
    sync(conn, github, full=True)
    assert github.count("PrDetails") == 2


def test_merged_pull_request_is_rechecked_and_untracked(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)

    pr.update(prState="MERGED", mergedAt="2026-12-04T00:00:00Z", updatedAt="2026-12-04T00:00:00Z")
    stats = sync(conn, github)

    row = pr_row(conn, "PR1")
    assert (row["state"], row["tracked"]) == ("MERGED", 0)
    assert stats.tracked == 0 and stats.no_longer_tracked == 1


def test_timeline_threads_and_labels_are_stored(conn):
    github = FakeGitHub()
    timeline = [
        {"__typename": "IssueComment", "id": "E1", "author": {"login": "alice"},
         "createdAt": "2026-12-02T10:00:00Z", "url": "u1", "body": "Addressed everything, PTAL"},
        {"__typename": "PullRequestReview", "id": "E2", "author": {"login": "me"}, "reviewState": "CHANGES_REQUESTED",
         "submittedAt": "2026-12-01T10:00:00Z", "createdAt": "2026-12-01T09:00:00Z", "url": "u2", "body": "A few things",
         "reviewCommit": {"oid": "old"}, "comments": {"totalCount": 3}},
        {"__typename": "PullRequestCommit", "id": "E3",
         "prCommit": {"oid": "new", "committedDate": "2026-12-02T09:00:00Z", "messageHeadline": "fix: review feedback",
                      "author": {"name": "Alice", "user": {"login": "alice"}}}},
        {"__typename": "ReviewRequestedEvent", "id": "E4", "actor": {"login": "alice"}, "createdAt": "2026-12-01T08:00:00Z",
         "requestedReviewer": {"__typename": "User", "login": "me"}},
        {"__typename": "SomethingNew", "id": "E5", "createdAt": "2026-12-01T08:00:00Z"},
    ]
    thread = {
        "id": "T1", "isResolved": False, "isOutdated": False, "path": "a.py", "line": 3,
        "opening": {"nodes": [{"author": {"login": "me"}, "createdAt": "2026-12-01T10:00:00Z"}]},
        "recent": {"totalCount": 2, "nodes": [
            {"author": {"login": "me"}, "createdAt": "2026-12-01T10:00:00Z", "url": "c1", "body": "Why?"},
            {"author": {"login": "alice"}, "createdAt": "2026-12-02T10:00:00Z", "url": "c2", "body": "Because."},
        ]},
    }
    github.add_pr(
        pr_node(
            "PR1", CORE, 1,
            labels={"nodes": [{"name": "bug", "color": "ff0000"}]},
            timelineItems={"totalCount": 5, "nodes": timeline},
            reviewThreads={"totalCount": 1, "nodes": [thread]},
            viewerLatestReview={"reviewState": "CHANGES_REQUESTED", "submittedAt": "2026-12-01T10:00:00Z",
                                "reviewCommit": {"oid": "old"}},
        ),
        "reviewed-by:@me",
    )

    sync(conn, github)

    events = {row["id"]: row for row in conn.execute("SELECT * FROM pr_events")}
    assert sorted(events) == ["E1", "E2", "E3", "E4"]
    assert events["E2"]["state"] == "CHANGES_REQUESTED" and events["E2"]["created_at"] == "2026-12-01T10:00:00Z"
    assert (events["E3"]["kind"], events["E3"]["actor"], events["E3"]["body"]) == ("commit", "alice", "fix: review feedback")
    assert json.loads(events["E4"]["extra"]) == {"reviewer": "me", "reviewer_kind": "user"}
    stored = conn.execute("SELECT * FROM pr_threads").fetchone()
    assert (stored["started_by"], stored["last_author"], stored["comment_count"]) == ("me", "alice", 2)
    assert [row["name"] for row in conn.execute("SELECT name FROM pr_labels")] == ["bug"]
    row = pr_row(conn, "PR1")
    assert (row["viewer_review_state"], row["viewer_review_sha"], row["head_sha"]) == ("CHANGES_REQUESTED", "old", "sha-1")


def test_formal_link_places_a_pull_request_under_its_epic(conn):
    github = FakeGitHub()
    github.add_issue(issue_node("EPIC", CORE, 100, title="The epic", total=2, completed=1))
    story = issue_node("STORY", CORE, 101, parent="EPIC")
    github.add_pr(pr_node("PR1", CORE, 1, closingIssuesReferences={"nodes": [story]}), "author:@me")

    sync(conn, github)

    (link,) = grouping.epics_by_pr(conn)["PR1"]
    assert link.epic.ref == f"{CORE}#100" and link.epic.sub_issues_total == 2
    assert [issue.id for issue in link.chain] == ["STORY", "EPIC"]
    assert link.inferred is False


def test_mention_is_used_for_the_epic_only_without_a_formal_link(conn):
    github = FakeGitHub()
    github.add_issue(issue_node("EPIC_A", CORE, 100, total=3))
    github.add_issue(issue_node("EPIC_B", CORE, 200, total=3))
    plain = issue_node("PLAIN", CORE, 50)
    in_epic_a = issue_node("STORY", CORE, 101, parent="EPIC_A")
    github.add_pr(pr_node("PR1", CORE, 1, body="Part of #200."), "author:@me")
    github.add_pr(pr_node("PR2", CORE, 2, body="Part of #200.", closingIssuesReferences={"nodes": [in_epic_a]}), "author:@me")
    github.add_pr(pr_node("PR3", CORE, 3, body="Part of #200.", closingIssuesReferences={"nodes": [plain]}), "author:@me")

    sync(conn, github)

    epics = grouping.epics_by_pr(conn)
    assert [(link.epic.id, link.inferred) for link in epics["PR1"]] == [("EPIC_B", True)]
    assert [(link.epic.id, link.inferred) for link in epics["PR2"]] == [("EPIC_A", False)]
    # A formal link to an issue outside any epic does not block the inferred one.
    assert [(link.epic.id, link.inferred) for link in epics["PR3"]] == [("EPIC_B", True)]


def test_issue_that_mentions_the_pull_request_can_supply_the_epic(conn):
    github = FakeGitHub()
    tracker = issue_node("TRACKER", CORE, 300, title="Tracking issue", total=4)
    crossref = {"__typename": "CrossReferencedEvent", "id": "X1", "actor": {"login": "bob"},
                "createdAt": "2026-11-01T00:00:00Z", "willCloseTarget": False, "source": tracker}
    github.add_pr(pr_node("PR1", CORE, 1, crossReferences={"nodes": [crossref]}), "author:@me")

    sync(conn, github)

    (link,) = grouping.epics_by_pr(conn)["PR1"]
    assert (link.epic.id, link.inferred) == ("TRACKER", True)


def test_watched_epic_tracks_pull_requests_under_its_sub_issues(conn):
    github = FakeGitHub()
    github.add_issue(issue_node("EPIC", CORE, 100, total=1))
    story = github.add_issue(issue_node("STORY", CORE, 101, parent="EPIC"))
    github.add_pr(pr_node("PR1", PLATFORM, 1, closingIssuesReferences={"nodes": [story]}))

    sync(conn, github, make_config(track={"watch_epics": [f"{CORE}#100"]}))

    row = pr_row(conn, "PR1")
    assert row["tracked"] == 1 and json.loads(row["tracked_because"]) == ["watched_epic"]
    assert grouping.epics_by_pr(conn)["PR1"][0].epic.id == "EPIC"


def test_depends_on_phrase_builds_a_stack(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1))  # not tracked: only reachable through the reference
    github.add_pr(pr_node("PR2", CORE, 2, body="Depends on #1."), "author:@me")
    github.add_pr(pr_node("PR3", CORE, 3, body="Stacked on #2. See also #1."), "author:@me")

    sync(conn, github)

    assert relations(conn) == {("PR2", "PR1", "depends_on"), ("PR3", "PR2", "depends_on"), ("PR3", "PR1", "mention")}
    assert pr_row(conn, "PR1")["tracked"] == 0
    (group,) = grouping.related_groups(conn)
    assert (group.kind, group.members) == ("stack", ("PR1", "PR2", "PR3"))


def test_branch_on_branch_stack_is_found_in_both_directions(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1, headRefName="part-1"))
    github.add_pr(pr_node("PR2", CORE, 2, headRefName="part-2", baseRefName="part-1"), "review-requested:@me")
    github.add_pr(pr_node("PR3", CORE, 3, headRefName="part-3", baseRefName="part-2"))
    github.add_pr(pr_node("PR4", CORE, 4, headRefName="part-4", baseRefName="part-3"))

    sync(conn, github)

    assert relations(conn) == {
        ("PR2", "PR1", "base_branch"), ("PR3", "PR2", "base_branch"), ("PR4", "PR3", "base_branch"),
    }
    (group,) = grouping.related_groups(conn)
    assert (group.kind, group.members) == ("stack", ("PR1", "PR2", "PR3", "PR4"))

    before = github.count("Branches")
    sync(conn, github)
    assert github.count("Branches") == before  # answers are remembered for a while


def test_native_stack_records_every_member(conn):
    github = FakeGitHub()
    bottom = pr_node("PR1", CORE, 1)
    top = pr_node("PR2", CORE, 2)
    stack = {"id": "S1", "number": 7, "size": 2, "entries": {"nodes": [
        {"position": 2, "pullRequest": stub_of(top)}, {"position": 1, "pullRequest": stub_of(bottom)},
    ]}}
    top.update(stack=stack, stackEntry={"position": 2})
    github.add_pr(bottom)
    github.add_pr(top, "review-requested:@me")

    sync(conn, github)

    assert ("PR2", "PR1", "stack_native") in relations(conn)
    assert (pr_row(conn, "PR1")["stack_position"], pr_row(conn, "PR2")["stack_position"]) == (1, 2)
    (group,) = grouping.related_groups(conn)
    assert group.members == ("PR1", "PR2") and "stack_native" in group.edge_kinds


def test_cross_repository_mention_makes_a_set_but_same_repository_mention_does_not(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1, body=f"Needs the change in {PLATFORM}#5 too, and see #2."), "author:@me")
    github.add_pr(pr_node("PR2", CORE, 2), "author:@me")
    github.add_pr(pr_node("PR5", PLATFORM, 5, body="Counterpart of the core change."), "author:@me")

    sync(conn, github)

    groups = grouping.related_groups(conn)
    assert [set(group.members) for group in groups] == [{"PR1", "PR5"}]


def test_mention_attaches_to_a_stack_without_taking_a_position_in_it(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1, headRefName="part-1"), "author:@me")
    github.add_pr(pr_node("PR2", CORE, 2, baseRefName="part-1", body=f"Uses {PLATFORM}#9."), "author:@me")
    github.add_pr(pr_node("PR9", PLATFORM, 9), "author:@me")

    sync(conn, github)

    (group,) = grouping.related_groups(conn)
    assert (group.kind, group.members, group.loose) == ("stack", ("PR1", "PR2"), ("PR9",))
    assert group.everyone == ("PR1", "PR2", "PR9")


def test_private_repositories_are_marked_sensitive(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", "openedx/core-ghsa-1234", 1, private=True), "review-requested:@me")
    github.add_pr(pr_node("PR2", CORE, 2), "review-requested:@me")

    sync(conn, github)

    assert (pr_row(conn, "PR1")["is_sensitive"], pr_row(conn, "PR2")["is_sensitive"]) == (1, 0)


def test_sensitive_pull_requests_are_skipped_and_purged_when_tracking_is_off(conn):
    github = FakeGitHub()
    private_issue = issue_node("SECRET", "openedx/core-ghsa-1234", 9, private=True)
    github.add_pr(
        pr_node("PR1", "openedx/core-ghsa-1234", 1, private=True, closingIssuesReferences={"nodes": [private_issue]}),
        "review-requested:@me",
    )
    github.add_pr(pr_node("PR2", CORE, 2), "review-requested:@me")
    sync(conn, github)
    assert pr_row(conn, "PR1") is not None

    stats = sync(conn, github, make_config(sensitive={"track": False}))

    assert pr_row(conn, "PR1") is None
    assert conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pr_issue_links").fetchone()[0] == 0
    assert stats.skipped_sensitive == 1 and stats.tracked == 1
    assert github.calls.count("PrDetails") == 1  # the sensitive one was never fetched again


def test_extra_sensitive_patterns_and_excluded_repositories(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", "openedx/public-but-delicate", 1), "author:@me")
    github.add_pr(pr_node("PR2", "someone/noise", 2), "author:@me")
    config = make_config(sensitive={"repos": ["openedx/*-delicate"]}, track={"exclude_repos": ["someone/*"]})

    sync(conn, github, config)

    assert pr_row(conn, "PR1")["is_sensitive"] == 1
    assert pr_row(conn, "PR2") is None


# ----------------------------------------------- one pull request fetched again

ME = {"requestedReviewer": {"__typename": "User", "login": "me"}}
CORE_TEAM = {"requestedReviewer": {"__typename": "Team", "slug": "core", "organization": {"login": "openedx"}}}
DOCS_TEAM = {"requestedReviewer": {"__typename": "Team", "slug": "docs", "organization": {"login": "openedx"}}}
MY_REVIEW = {"reviewState": "APPROVED", "submittedAt": "2026-12-05T00:00:00Z", "reviewCommit": {"oid": "sha-1"}}


def refresh(conn, github, pr_id, config=None):
    return Syncer(config or make_config(), conn, github).refresh(pr_id)


def reasons(conn, pr_id):
    return json.loads(pr_row(conn, pr_id)["tracked_because"])


def test_a_pull_request_you_reviewed_is_fetched_again_on_its_own_and_the_next_sync_agrees(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1, reviewRequests={"nodes": [ME]}), "review-requested:@me")
    github.add_pr(pr_node("PR2", CORE, 2), "author:@me")
    sync(conn, github)
    assert pr_row(conn, "PR1")["viewer_request"] == "direct"
    github.calls.clear()

    # GitHub takes you off the reviewers once you review. Its search may not have caught up: the fetch does not ask it.
    pr.update(reviewRequests={"nodes": []}, viewerLatestReview=MY_REVIEW, updatedAt="2026-12-05T00:00:00Z")
    assert refresh(conn, github, "PR1")

    assert github.calls == ["PrDetails"]           # nothing else: not even who you are, which the sync noted
    row = pr_row(conn, "PR1")
    assert (row["tracked"], row["viewer_request"], row["viewer_review_state"]) == (1, None, "APPROVED")
    assert reasons(conn, "PR1") == ["engaged"]
    assert db.get_meta(conn, "last_sync") is not None

    # Once search has caught up, the next sync finds it for the same reason, and nothing more to fetch.
    github.searches["review-requested:@me"].remove("PR1")
    github.searches["reviewed-by:@me"] = ["PR1"]
    github.calls.clear()
    stats = sync(conn, github)
    assert reasons(conn, "PR1") == ["engaged"] and stats.fetched == 0 and "PrDetails" not in github.calls


def test_fetching_again_a_pull_request_that_has_not_changed_says_so(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)
    assert not refresh(conn, github, "PR1")

    # With no sync behind it to say who you are, it asks.
    conn.execute("DELETE FROM meta WHERE key = 'viewer'")
    github.calls.clear()
    assert not refresh(conn, github, "PR1")
    assert github.calls == ["Viewer", "PrDetails"] and db.get_meta(conn, "viewer") == "me"


def test_a_pull_request_merged_or_closed_leaves_your_list_unless_a_watched_epic_keeps_it(conn):
    github = FakeGitHub()
    github.add_issue(issue_node("EPIC", CORE, 100, total=1))
    story = github.add_issue(issue_node("STORY", CORE, 101, parent="EPIC"))
    mine = github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    linked = github.add_pr(pr_node("PR2", PLATFORM, 2, closingIssuesReferences={"nodes": [story]}), "commenter:@me")
    config = make_config(track={"watch_epics": [f"{CORE}#100"]})
    sync(conn, github, config)
    assert reasons(conn, "PR2") == ["engaged", "watched_epic"]

    mine.update(prState="MERGED", mergedAt="2026-12-05T00:00:00Z", updatedAt="2026-12-05T00:00:00Z")
    linked.update(prState="CLOSED", closedAt="2026-12-05T00:00:00Z", updatedAt="2026-12-05T00:00:00Z")
    assert refresh(conn, github, "PR1", config) and refresh(conn, github, "PR2", config)

    first, second = pr_row(conn, "PR1"), pr_row(conn, "PR2")
    assert (first["state"], first["tracked"]) == ("MERGED", 0)
    assert (second["state"], second["tracked"]) == ("CLOSED", 1) and reasons(conn, "PR2") == ["watched_epic"]


def test_a_review_asked_of_a_team_stays_a_reason_while_a_team_you_are_in_is_still_asked(conn):
    github = FakeGitHub()
    github.teams = ["openedx/core"]
    pr = github.add_pr(pr_node("PR1", CORE, 1, reviewRequests={"nodes": [CORE_TEAM, DOCS_TEAM]}), "review-requested:@me")
    sync(conn, github)
    assert pr_row(conn, "PR1")["viewer_request"] == "team"

    pr.update(labels={"nodes": [{"name": "bug", "color": "ff0000"}]}, updatedAt="2026-12-05T00:00:00Z")
    assert refresh(conn, github, "PR1")
    assert pr_row(conn, "PR1")["viewer_request"] == "team" and reasons(conn, "PR1") == ["review_requested"]

    # Your review answers your team's request. A team you are not in is still asked, which is not asking you.
    pr.update(reviewRequests={"nodes": [DOCS_TEAM]}, viewerLatestReview=MY_REVIEW, updatedAt="2026-12-06T00:00:00Z")
    assert refresh(conn, github, "PR1")
    assert pr_row(conn, "PR1")["viewer_request"] is None and reasons(conn, "PR1") == ["engaged"]


def test_taking_part_is_a_reason_only_where_a_sync_would_search_for_it(conn):
    github = FakeGitHub()
    ours = github.add_pr(pr_node("PR1", CORE, 1), f"repo:{CORE}")
    theirs = github.add_pr(pr_node("PR2", "someone/else", 2), "repo:someone/else")
    config = make_config(track={"owners": ["openedx"], "watch_repos": [CORE, "someone/else"]})
    sync(conn, github, config)

    comment = {"__typename": "IssueComment", "id": "C1", "author": {"__typename": "User", "login": "Me"},
               "createdAt": "2026-12-05T00:00:00Z", "url": f"https://github.com/{CORE}/pull/1#c1", "body": "Looks good"}
    for pr in (ours, theirs):
        pr.update(timelineItems={"totalCount": 1, "nodes": [comment]}, updatedAt="2026-12-05T00:00:00Z")
    unsearched = make_config(track={"owners": ["openedx"], "watch_repos": [CORE, "someone/else"], "engaged": False})
    refresh(conn, github, "PR1", unsearched)
    assert reasons(conn, "PR1") == ["watched_repo"]       # set not to look for what you took part in
    refresh(conn, github, "PR1", config)
    refresh(conn, github, "PR2", config)

    assert reasons(conn, "PR1") == ["engaged", "watched_repo"]
    assert reasons(conn, "PR2") == ["watched_repo"]       # outside your owners, what you do there is not searched for


def test_only_a_pull_request_still_on_your_list_is_fetched_again(conn):
    github = FakeGitHub()
    pr = github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)
    pr.update(prState="CLOSED", closedAt="2026-12-05T00:00:00Z", updatedAt="2026-12-05T00:00:00Z")
    sync(conn, github)
    assert pr_row(conn, "PR1")["tracked"] == 0
    github.calls.clear()

    assert not refresh(conn, github, "PR1") and not refresh(conn, github, "PR9")
    assert github.calls == []


def test_a_pull_request_this_machine_is_set_not_to_track_leaves_the_list_when_fetched_again(conn):
    github = FakeGitHub()
    github.add_pr(pr_node("PR1", CORE, 1), "author:@me")
    sync(conn, github)

    assert refresh(conn, github, "PR1", make_config(track={"exclude_repos": [CORE]}))
    assert pr_row(conn, "PR1")["tracked"] == 0
