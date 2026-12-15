"""A stand-in for GitHub that answers the sync's queries from data held in memory."""

from __future__ import annotations

import re

from review_docket.github import QueryResult

RATE_LIMIT = {"cost": 1, "remaining": 4999, "resetAt": "2030-01-01T00:00:00Z"}


def issue_node(issue_id: str, repo: str, number: int, *, title: str = "", parent: str | None = None,
               total: int = 0, completed: int = 0, private: bool = False) -> dict:
    return {
        "__typename": "Issue",
        "id": issue_id,
        "number": number,
        "title": title or f"Issue {number}",
        "url": f"https://github.com/{repo}/issues/{number}",
        "issueState": "OPEN",
        "updatedAt": "2026-12-01T00:00:00Z",
        "repository": {"nameWithOwner": repo, "isPrivate": private},
        "issueType": None,
        "labels": {"nodes": []},
        "parent": {"id": parent} if parent else None,
        "subIssuesSummary": {"total": total, "completed": completed},
    }


def pr_node(pr_id: str, repo: str, number: int, **overrides) -> dict:
    """Build a pull request with every field the detail query returns."""
    node = {
        "__typename": "PullRequest",
        "id": pr_id,
        "number": number,
        "title": f"Pull request {number}",
        "url": f"https://github.com/{repo}/pull/{number}",
        "prState": "OPEN",
        "isDraft": False,
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": "2026-12-02T00:00:00Z",
        "closedAt": None,
        "mergedAt": None,
        "body": "",
        "author": {"login": "alice"},
        "repository": {"nameWithOwner": repo, "isPrivate": False, "defaultBranchRef": {"name": "main"}},
        "baseRefName": "main",
        "headRefName": f"feature-{number}",
        "headRefOid": f"sha-{number}",
        "isCrossRepository": False,
        "additions": 10,
        "deletions": 2,
        "changedFiles": 3,
        "reviewDecision": "REVIEW_REQUIRED",
        "mergeable": "MERGEABLE",
        "viewerDidAuthor": False,
        "milestone": None,
        "labels": {"nodes": []},
        "reviewRequests": {"nodes": []},
        "latestOpinionatedReviews": {"nodes": []},
        "viewerLatestReview": None,
        "pendingReviews": {"nodes": []},
        "commits": {
            "totalCount": 1,
            "nodes": [{"commit": {"oid": f"sha-{number}", "committedDate": "2026-12-01T00:00:00Z",
                                  "statusCheckRollup": {"state": "SUCCESS"}}}],
        },
        "stack": None,
        "stackEntry": None,
        "closingIssuesReferences": {"nodes": []},
        "reviewThreads": {"totalCount": 0, "nodes": []},
        "timelineItems": {"totalCount": 0, "nodes": []},
        "crossReferences": {"nodes": []},
    }
    private = overrides.pop("private", None)
    if private is not None:
        node["repository"]["isPrivate"] = private
    node.update(overrides)
    return node


def comment_node(comment_id: str, author: str, body: str, at: str = "2026-12-10T09:00:00Z", *, bot: bool = False,
                 path: str | None = None) -> dict:
    """A comment as the mentions query returns it: on an issue or pull request, or on a line of a review."""
    node = {
        "id": comment_id,
        "author": {"__typename": "Bot" if bot else "User", "login": author},
        "createdAt": at,
        "url": f"https://github.com/openedx/openedx-core/pull/1#issuecomment-{comment_id}",
        "body": body,
    }
    if path is not None:
        node["path"] = path
    return node


def thread_node(thread_id: str, repo: str, number: int, *, kind: str = "PullRequest", comments=(), reviews=(),
                state: str = "OPEN", body: str = "", author: str = "alice", private: bool = False,
                permission: str = "WRITE", updated: str = "2026-12-10T09:00:00Z", **overrides) -> dict:
    """An issue or pull request as the mentions query returns it."""
    noun = "pull" if kind == "PullRequest" else "issues"
    node = {
        "__typename": kind,
        "id": thread_id,
        "number": number,
        "title": f"{'Pull request' if kind == 'PullRequest' else 'Issue'} {number}",
        "url": f"https://github.com/{repo}/{noun}/{number}",
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": updated,
        "body": body,
        "author": {"__typename": "User", "login": author},
        "repository": {"nameWithOwner": repo, "isPrivate": private},
        "comments": {"nodes": list(comments)},
    }
    if kind == "PullRequest":
        node.update(prState=state, isDraft=False, viewerDidAuthor=author == "me", reviews={"nodes": list(reviews)})
        node["repository"]["viewerPermission"] = permission
    else:
        node["issueState"] = state
    node.update(overrides)
    return node


def stub_of(pr: dict) -> dict:
    keys = ["__typename", "id", "number", "title", "url", "prState", "isDraft", "updatedAt",
            "baseRefName", "headRefName", "isCrossRepository", "author", "repository"]
    return {key: pr[key] for key in keys}


class FakeGitHub:
    """Holds pull requests and issues, and answers queries the way GitHub would."""

    def __init__(self, viewer: str = "me") -> None:
        self.viewer = viewer
        self.prs: dict[str, dict] = {}
        self.issues: dict[str, dict] = {}
        self.searches: dict[str, list[str]] = {}  # a qualifier in the query -> matching PR IDs
        self.calls: list[str] = []
        self.requests = 0
        self.cost = 0
        self.remaining = 5000
        self.mention_threads: dict[str, dict] = {}   # what mentions you, as the mentions query returns it
        self.teams: list[str] = []
        self.searched: list[str] = []                # every search for mentions, as asked
        self.review_requests: list[tuple[str, str]] = []   # (pull request, user) asked for by the app
        self.rest_calls: list[tuple[str, str, dict | None]] = []
        self.refuse: str | None = None               # a message to refuse every mutation with

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        pass

    def add_mention_thread(self, thread: dict) -> dict:
        self.mention_threads[thread["id"]] = thread
        return thread

    def add_pr(self, pr: dict, *found_by: str) -> dict:
        self.prs[pr["id"]] = pr
        for qualifier in found_by:
            self.searches.setdefault(qualifier, []).append(pr["id"])
        return pr

    def add_issue(self, issue: dict) -> dict:
        self.issues[issue["id"]] = issue
        return issue

    def count(self, operation: str) -> int:
        return self.calls.count(operation)

    def query(self, document: str, variables: dict | None = None) -> QueryResult:
        variables = variables or {}
        operation = re.search(r"(?:query|mutation) (\w+)", document).group(1)
        self.calls.append(operation)
        self.requests += 1
        self.cost += 1
        data = getattr(self, f"_{operation}")(document, variables)
        data["rateLimit"] = RATE_LIMIT
        return QueryResult(data=data)

    def mutate(self, document: str, variables: dict | None = None) -> dict:
        from review_docket.github import GitHubError

        if self.refuse:
            self.calls.append("refused")
            raise GitHubError(self.refuse)
        return self.query(document, variables).data

    def rest(self, method: str, path: str, body: dict | None = None):
        from review_docket.github import GitHubError

        if self.refuse:
            self.calls.append("refused")
            raise GitHubError(self.refuse)
        self.rest_calls.append((method, path, body))
        return None

    def _Viewer(self, document, variables):
        return {"viewer": {"login": self.viewer}}

    def _ViewerId(self, document, variables):
        return {"viewer": {"id": f"U_{self.viewer}", "login": self.viewer}}

    def _ViewerTeams(self, document, variables):
        return {"viewer": {"organizations": {"nodes": [{"teams": {"nodes": [{"combinedSlug": team} for team in self.teams]}}]}}}

    def _SearchMentions(self, document, variables):
        query = variables["query"]
        self.searched.append(query)
        since = re.search(r"updated:>=(\S+)", query).group(1)
        nodes = [
            {"__typename": thread["__typename"], "id": thread["id"], "updatedAt": thread["updatedAt"],
             "repository": {key: thread["repository"][key] for key in ("nameWithOwner", "isPrivate")}}
            for thread in self.mention_threads.values()
            if thread["updatedAt"][:10] >= since
        ]
        return {"search": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}

    def _MentionThreads(self, document, variables):
        return {"nodes": [self.mention_threads.get(thread_id) for thread_id in variables["ids"]]}

    def _RequestMyReview(self, document, variables):
        self.review_requests.append((variables["pr"], variables["me"]))
        return {"requestReviews": {"pullRequest": {"id": variables["pr"]}}}

    def _SearchPrs(self, document, variables):
        ids: list[str] = []
        for qualifier, matching in self.searches.items():
            if qualifier in variables["query"]:
                ids.extend(matching)
        nodes = []
        for pr_id in dict.fromkeys(ids):
            pr = self.prs[pr_id]
            if pr["prState"] != "OPEN":
                continue
            nodes.append({
                "id": pr["id"], "number": pr["number"], "updatedAt": pr["updatedAt"],
                "prState": pr["prState"], "isDraft": pr["isDraft"], "reviewDecision": pr["reviewDecision"],
                "repository": {key: pr["repository"][key] for key in ("nameWithOwner", "isPrivate")},
                "commits": pr["commits"],
                "pendingReviews": pr["pendingReviews"],
            })
        return {"search": {"issueCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}

    def _PrDetails(self, document, variables):
        return {"nodes": [self.prs.get(pr_id) for pr_id in variables["ids"]]}

    def _IssuesById(self, document, variables):
        return {"nodes": [self.issues.get(issue_id) for issue_id in variables["ids"]]}

    def _EpicLevel(self, document, variables):
        nodes = []
        for issue_id in variables["ids"]:
            issue = self.issues.get(issue_id)
            if issue is None:
                nodes.append(None)
                continue
            children = [other["id"] for other in self.issues.values() if (other["parent"] or {}).get("id") == issue_id]
            closing = [
                {"id": pr["id"], "number": pr["number"], "updatedAt": pr["updatedAt"],
                 "repository": {key: pr["repository"][key] for key in ("nameWithOwner", "isPrivate")}}
                for pr in self.prs.values()
                if pr["prState"] == "OPEN" and any(i["id"] == issue_id for i in pr["closingIssuesReferences"]["nodes"])
            ]
            nodes.append({
                **issue,
                "closedByPullRequestsReferences": {"nodes": closing},
                "subIssues": {"totalCount": len(children), "nodes": [{"id": child} for child in children]},
            })
        return {"nodes": nodes}

    def _Lookup(self, document, variables):
        data = {}
        pattern = r'r(\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\) \{\s*issueOrPullRequest\(number: (\d+)\)'
        for index, owner, name, number in re.findall(pattern, document):
            repo = f"{owner}/{name}".lower()
            match = None
            for issue in self.issues.values():
                if issue["repository"]["nameWithOwner"].lower() == repo and issue["number"] == int(number):
                    match = issue
            for pr in self.prs.values():
                if pr["repository"]["nameWithOwner"].lower() == repo and pr["number"] == int(number):
                    match = stub_of(pr)
            data[f"r{index}"] = {"issueOrPullRequest": match}
        return data

    def _Branches(self, document, variables):
        data = {}
        pattern = r'b(\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\) \{\s*pullRequests\((head|base)RefName: "([^"]+)"'
        for index, owner, name, direction, branch in re.findall(pattern, document):
            repo = f"{owner}/{name}"
            key = "headRefName" if direction == "head" else "baseRefName"
            nodes = [
                stub_of(pr) for pr in self.prs.values()
                if pr["repository"]["nameWithOwner"] == repo and pr[key] == branch and pr["prState"] == "OPEN"
            ]
            data[f"b{index}"] = {"pullRequests": {"nodes": nodes}}
        return data
