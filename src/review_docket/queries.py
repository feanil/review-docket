"""GraphQL documents.

Fields that share a name but differ in type across the members of a union (an
issue's `state` and a pull request's `state`, for instance) are aliased, because
GraphQL rejects a selection whose response shape depends on the member.
"""

from __future__ import annotations

RATE_LIMIT = "rateLimit { cost remaining resetAt }"

ISSUE_FIELDS = """
fragment IssueFields on Issue {
  id
  number
  title
  url
  issueState: state
  updatedAt
  repository { nameWithOwner isPrivate }
  issueType { name }
  labels(first: 20) { nodes { name } }
  parent { id }
  subIssuesSummary { total completed }
}
"""

PR_STUB_FIELDS = """
fragment PrStubFields on PullRequest {
  id
  number
  title
  url
  prState: state
  isDraft
  updatedAt
  baseRefName
  headRefName
  isCrossRepository
  author { __typename login }
  repository { nameWithOwner isPrivate defaultBranchRef { name } }
}
"""

VIEWER = f"""
query Viewer {{
  viewer {{ login }}
  {RATE_LIMIT}
}}
"""

# The cheap pass: which pull requests match, and the few fields that change
# without moving `updatedAt` (CI results, mostly).
SEARCH_PRS = f"""
query SearchPrs($query: String!, $after: String) {{
  search(query: $query, type: ISSUE, first: 100, after: $after) {{
    issueCount
    pageInfo {{ hasNextPage endCursor }}
    nodes {{
      ... on PullRequest {{
        id
        number
        updatedAt
        prState: state
        isDraft
        reviewDecision
        repository {{ nameWithOwner isPrivate }}
        commits(last: 1) {{ nodes {{ commit {{ oid statusCheckRollup {{ state }} }} }} }}
        pendingReviews: reviews(states: PENDING, first: 1) {{ nodes {{ createdAt body }} }}
      }}
    }}
  }}
  {RATE_LIMIT}
}}
"""

REVIEWER_FIELDS = """
        __typename
        ... on User { login }
        ... on Bot { login }
        ... on Mannequin { login }
        ... on Team { slug organization { login } }
"""

TIMELINE_TYPES = """[
      ISSUE_COMMENT, PULL_REQUEST_REVIEW, PULL_REQUEST_COMMIT,
      REVIEW_REQUESTED_EVENT, REVIEW_REQUEST_REMOVED_EVENT, REVIEW_DISMISSED_EVENT,
      READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT, HEAD_REF_FORCE_PUSHED_EVENT,
      LABELED_EVENT, UNLABELED_EVENT,
      MERGED_EVENT, CLOSED_EVENT, REOPENED_EVENT
    ]"""

PR_DETAIL_FIELDS = f"""
fragment PrDetailFields on PullRequest {{
  id
  number
  title
  url
  prState: state
  isDraft
  createdAt
  updatedAt
  closedAt
  mergedAt
  body
  author {{ __typename login }}
  repository {{ nameWithOwner isPrivate defaultBranchRef {{ name }} }}
  baseRefName
  headRefName
  headRefOid
  isCrossRepository
  additions
  deletions
  changedFiles
  reviewDecision
  mergeable
  viewerDidAuthor
  milestone {{ title }}
  labels(first: 40) {{ nodes {{ name color }} }}
  reviewRequests(first: 40) {{
    nodes {{ requestedReviewer {{ {REVIEWER_FIELDS} }} }}
  }}
  latestOpinionatedReviews(first: 40) {{
    nodes {{ author {{ __typename login }} reviewState: state submittedAt }}
  }}
  viewerLatestReview {{ reviewState: state submittedAt reviewCommit: commit {{ oid }} }}
  pendingReviews: reviews(states: PENDING, first: 1) {{ nodes {{ createdAt body }} }}
  commits(last: 1) {{
    totalCount
    nodes {{ commit {{ oid committedDate statusCheckRollup {{ state }} }} }}
  }}
  stack {{
    id
    number
    size
    entries(first: 50) {{
      nodes {{ position pullRequest {{ ...PrStubFields }} }}
    }}
  }}
  stackEntry {{ position }}
  closingIssuesReferences(first: 25) {{ nodes {{ ...IssueFields }} }}
  reviewThreads(first: 100) {{
    totalCount
    nodes {{
      id
      isResolved
      isOutdated
      path
      line
      opening: comments(first: 1) {{ nodes {{ author {{ __typename login }} createdAt }} }}
      recent: comments(last: 3) {{
        totalCount
        nodes {{ author {{ __typename login }} createdAt url body }}
      }}
    }}
  }}
  timelineItems(last: 100, itemTypes: {TIMELINE_TYPES}) {{
    totalCount
    nodes {{
      __typename
      ... on Node {{ id }}
      ... on IssueComment {{ author {{ __typename login }} createdAt url body }}
      ... on PullRequestReview {{
        author {{ __typename login }}
        reviewState: state
        submittedAt
        createdAt
        url
        body
        reviewCommit: commit {{ oid }}
        comments {{ totalCount }}
      }}
      ... on PullRequestCommit {{
        prCommit: commit {{
          oid
          committedDate
          messageHeadline
          author {{ name user {{ login }} }}
        }}
      }}
      ... on ReviewRequestedEvent {{
        actor {{ __typename login }} createdAt requestedReviewer {{ {REVIEWER_FIELDS} }}
      }}
      ... on ReviewRequestRemovedEvent {{
        actor {{ __typename login }} createdAt requestedReviewer {{ {REVIEWER_FIELDS} }}
      }}
      ... on ReviewDismissedEvent {{ actor {{ __typename login }} createdAt }}
      ... on ReadyForReviewEvent {{ actor {{ __typename login }} createdAt }}
      ... on ConvertToDraftEvent {{ actor {{ __typename login }} createdAt }}
      ... on HeadRefForcePushedEvent {{ actor {{ __typename login }} createdAt afterCommit {{ oid }} }}
      ... on LabeledEvent {{ actor {{ __typename login }} createdAt label {{ name }} }}
      ... on UnlabeledEvent {{ actor {{ __typename login }} createdAt label {{ name }} }}
      ... on MergedEvent {{ actor {{ __typename login }} createdAt }}
      ... on ClosedEvent {{ actor {{ __typename login }} createdAt }}
      ... on ReopenedEvent {{ actor {{ __typename login }} createdAt }}
    }}
  }}
  # Mentions of this pull request elsewhere. These get their own connection so
  # that a long timeline cannot push the early ones out of the window above.
  crossReferences: timelineItems(first: 60, itemTypes: [CROSS_REFERENCED_EVENT]) {{
    nodes {{
      __typename
      ... on CrossReferencedEvent {{
        id
        actor {{ __typename login }}
        createdAt
        willCloseTarget
        source {{
          __typename
          ... on Issue {{ ...IssueFields }}
          ... on PullRequest {{ ...PrStubFields }}
        }}
      }}
    }}
  }}
}}
"""

PR_DETAILS = f"""
query PrDetails($ids: [ID!]!) {{
  nodes(ids: $ids) {{
    __typename
    ... on PullRequest {{ ...PrDetailFields }}
  }}
  {RATE_LIMIT}
}}
{PR_DETAIL_FIELDS}
{PR_STUB_FIELDS}
{ISSUE_FIELDS}
"""

ISSUES_BY_ID = f"""
query IssuesById($ids: [ID!]!) {{
  nodes(ids: $ids) {{
    __typename
    ... on Issue {{ ...IssueFields }}
  }}
  {RATE_LIMIT}
}}
{ISSUE_FIELDS}
"""

# One level of a watched epic: the issue, the pull requests linked to it, and its sub-issues.
EPIC_LEVEL = f"""
query EpicLevel($ids: [ID!]!) {{
  nodes(ids: $ids) {{
    __typename
    ... on Issue {{
      ...IssueFields
      closedByPullRequestsReferences(first: 50, includeClosedPrs: false) {{
        nodes {{ id number updatedAt repository {{ nameWithOwner isPrivate }} }}
      }}
      subIssues(first: 100) {{
        totalCount
        nodes {{ id }}
      }}
    }}
  }}
  {RATE_LIMIT}
}}
{ISSUE_FIELDS}
"""


def issue_or_pr_lookup(refs: list[tuple[str, str, int]]) -> str:
    """Build a query that says, for each (owner, name, number), whether it is an issue or a pull request."""
    parts = []
    for index, (owner, name, number) in enumerate(refs):
        parts.append(
            f"""
  r{index}: repository(owner: {_quote(owner)}, name: {_quote(name)}) {{
    issueOrPullRequest(number: {int(number)}) {{
      __typename
      ... on Issue {{ ...IssueFields }}
      ... on PullRequest {{ ...PrStubFields }}
    }}
  }}"""
        )
    return f"query Lookup {{{''.join(parts)}\n  {RATE_LIMIT}\n}}\n{ISSUE_FIELDS}\n{PR_STUB_FIELDS}"


def branch_lookup(requests: list[tuple[str, str, str, str]]) -> str:
    """Build a query for pull requests by branch.

    Each request is (owner, name, direction, branch): direction 'head' finds the
    open pull requests opened from that branch, and 'base' finds the open pull
    requests that target it.
    """
    parts = []
    for index, (owner, name, direction, branch) in enumerate(requests):
        if direction == "head":
            arguments = f"headRefName: {_quote(branch)}, states: OPEN, first: 5"
        else:
            arguments = f"baseRefName: {_quote(branch)}, states: OPEN, first: 20"
        parts.append(
            f"""
  b{index}: repository(owner: {_quote(owner)}, name: {_quote(name)}) {{
    pullRequests({arguments}) {{ nodes {{ ...PrStubFields }} }}
  }}"""
        )
    return f"query Branches {{{''.join(parts)}\n  {RATE_LIMIT}\n}}\n{PR_STUB_FIELDS}"


def _quote(value: str) -> str:
    """Quote a string for inline use in a GraphQL document."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'
