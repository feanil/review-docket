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
        operation = re.search(r"query (\w+)", document).group(1)
        self.calls.append(operation)
        self.requests += 1
        self.cost += 1
        data = getattr(self, f"_{operation}")(document, variables)
        data["rateLimit"] = RATE_LIMIT
        return QueryResult(data=data)

    def _Viewer(self, document, variables):
        return {"viewer": {"login": self.viewer}}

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
