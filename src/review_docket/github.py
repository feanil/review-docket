"""A small GitHub client: GraphQL, and the odd REST call GraphQL has no mutation for."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import httpx

GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"
RETRY_STATUSES = {500, 502, 503, 504}
MAX_ATTEMPTS = 4


class GitHubError(Exception):
    """GitHub refused a request or returned nothing usable."""


@dataclass
class QueryResult:
    data: dict
    errors: list[dict] = field(default_factory=list)


TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")


def find_token() -> str:
    """Return a GitHub token from the environment or from the gh command-line tool."""
    return token_and_source()[0]


def token_and_source(
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    run: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[str, str]:
    """Return a GitHub token, and where it came from: the variable that held it, or "gh"."""
    env = os.environ if environ is None else environ
    for name in TOKEN_VARIABLES:
        if env.get(name):
            return env[name], name
    if (which or shutil.which)("gh"):
        result = (run or subprocess.run)(["gh", "auth", "token"], capture_output=True, text=True, timeout=30, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip(), "gh"
    raise GitHubError(
        "No GitHub token found. Set GH_TOKEN, or sign in with the GitHub CLI (`gh auth login`)."
    )


class GitHubClient:
    """Runs GraphQL queries and keeps count of what they cost against the rate limit."""

    def __init__(self, token: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "review-docket",
            },
            timeout=httpx.Timeout(90.0, connect=15.0),
            transport=transport,
        )
        self.requests = 0
        self.received = 0                    # bytes of GitHub's answers
        self.cost = 0
        self.remaining: int | None = None
        self.limit: int | None = None        # rate-limit points in GitHub's hour
        self.reset_at: str | None = None     # when that hour ends
        self.warnings: list[str] = []

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def query(self, query: str, variables: dict | None = None) -> QueryResult:
        """Run one query. Partial failures come back in `errors` next to whatever data arrived."""
        payload = {"query": query, "variables": variables or {}}
        response = self._post_with_retries(payload)
        body = response.json()
        errors = body.get("errors") or []
        data = body.get("data")
        if data is None:
            messages = "; ".join(error.get("message", "?") for error in errors) or response.text[:300]
            raise GitHubError(f"GitHub returned no data: {messages}")
        rate = data.get("rateLimit")
        if rate:
            self.cost += rate.get("cost", 0)
            self.remaining = rate.get("remaining")
            self.limit = rate.get("limit", self.limit)
            self.reset_at = rate.get("resetAt", self.reset_at)
        return QueryResult(data=data, errors=errors)

    def mutate(self, mutation: str, variables: dict | None = None) -> dict:
        """Run one mutation. Unlike a query, any error at all is a failure: half a change is no change."""
        result = self.query(mutation, variables)
        if result.errors:
            raise GitHubError("; ".join(error.get("message", "?") for error in result.errors))
        return result.data

    def rest(self, method: str, path: str, body: dict | None = None) -> httpx.Response:
        """Make one REST call, for the few changes GraphQL has no mutation for. Not retried: it may change something."""
        self.requests += 1
        try:
            response = self._http.request(method, REST_URL + path, json=body)
        except httpx.TransportError as error:
            raise GitHubError(f"Could not reach GitHub: {error}") from error
        if response.status_code == 401:
            raise GitHubError("GitHub rejected the token (401). Sign in again with `gh auth login`.")
        if response.status_code >= 400:
            try:
                message = response.json().get("message") or response.text[:300]
            except ValueError:
                message = response.text[:300]
            raise GitHubError(f"GitHub returned {response.status_code}: {message}")
        return response

    def _post_with_retries(self, payload: dict) -> httpx.Response:
        delay = 2.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.requests += 1
            try:
                response = self._http.post(GRAPHQL_URL, json=payload)
            except httpx.TransportError as error:
                if attempt == MAX_ATTEMPTS:
                    raise GitHubError(f"Could not reach GitHub: {error}") from error
            else:
                self.received += len(response.content)
                if response.status_code == 200:
                    return response
                if response.status_code == 401:
                    raise GitHubError("GitHub rejected the token (401). Sign in again with `gh auth login`.")
                retry_after = response.headers.get("Retry-After")
                rate_limited = response.status_code in (403, 429) and (
                    retry_after or "rate limit" in response.text.lower()
                )
                if response.status_code not in RETRY_STATUSES and not rate_limited:
                    raise GitHubError(f"GitHub returned {response.status_code}: {response.text[:300]}")
                if attempt == MAX_ATTEMPTS:
                    raise GitHubError(
                        f"GitHub kept returning {response.status_code}: {response.text[:300]}"
                    )
                if retry_after and retry_after.isdigit():
                    delay = max(delay, min(float(retry_after), 120.0))
            time.sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")
