"""Check a pull request out for review, without touching any clone the user works in.

The app keeps its own bare clone of each repository under the data directory and
gives every pull request its own working tree made from it. The clone is partial
(file contents arrive when first needed) and fetches only the branches a review
uses, so even a very large repository is quick to set up.

A working tree that someone has changed is never overwritten: it is left where it
is, and the caller is told so.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
BRANCH_NAME = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./+-]*")
FETCH_TIMEOUT = 900
QUICK_TIMEOUT = 120


class CheckoutError(Exception):
    """The pull request could not be checked out."""


@dataclass(frozen=True)
class Checkout:
    path: Path
    head_sha: str
    note: str = ""        # set when the working tree was left as it was found


def prepare(
    *,
    repos_dir: Path,
    checkouts_dir: Path,
    clone_url: str,
    repo: str,
    number: int,
    base_ref: str,
) -> Checkout:
    """Make sure pull request `number` of `repo` is checked out, at its newest commit if that is safe."""
    if not REPO_NAME.fullmatch(repo) or ".." in repo:
        raise CheckoutError(f"{repo!r} is not a repository name this app will check out.")
    if not BRANCH_NAME.fullmatch(base_ref or "") or ".." in base_ref:
        raise CheckoutError(f"The pull request targets a branch with an unusual name ({base_ref!r}).")
    owner, name = repo.split("/")
    clone = repos_dir / owner / f"{name}.git"
    tree = checkouts_dir / owner / name / f"pr-{number}"
    branch = f"pr-{number}"
    remote_head = f"refs/remotes/origin/pr/{number}"

    if not (clone / "HEAD").is_file():
        _create_clone(clone, clone_url.format(repo=repo))

    # Where this app last put the working tree. If it is somewhere else now, someone has
    # committed in it, and it is not ours to move.
    placed_ref = f"refs/review-docket/placed/{number}"
    _git(
        clone,
        "fetch", "--no-tags", "--filter=blob:none", "origin",
        f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}",
        f"+refs/pull/{number}/head:{remote_head}",
        timeout=FETCH_TIMEOUT,
    )
    newest = _rev(clone, remote_head)
    if newest is None:
        raise CheckoutError(f"GitHub has no commits for {repo}#{number}.")

    _git(clone, "worktree", "prune")
    if not (tree / ".git").exists():
        if tree.exists() and any(tree.iterdir()):
            raise CheckoutError(f"{tree} exists but is not a checkout this app made. Move it aside and try again.")
        tree.parent.mkdir(parents=True, exist_ok=True)
        _git(clone, "worktree", "add", "--force", "-B", branch, str(tree), remote_head, timeout=FETCH_TIMEOUT)
        _git(clone, "update-ref", placed_ref, newest)
        return Checkout(tree, newest)

    current = _rev(tree, "HEAD")
    if current == newest:
        return Checkout(tree, newest)
    if _git(tree, "status", "--porcelain", "--untracked-files=no").strip():
        return Checkout(tree, current or "", "The checkout has uncommitted changes, so it was left at the commit it was on.")
    if current != _rev(clone, placed_ref):
        return Checkout(tree, current or "", "The checkout has commits of its own, so it was left where it was.")
    _git(tree, "reset", "--hard", newest, timeout=FETCH_TIMEOUT)
    _git(clone, "update-ref", placed_ref, newest)
    return Checkout(tree, newest)


def _create_clone(clone: Path, url: str) -> None:
    clone.mkdir(parents=True, exist_ok=True)
    try:
        _git(clone, "init", "--bare", "--quiet")
        _git(clone, "remote", "add", "origin", url)
        # A partial clone: commits and trees now, file contents when something reads them.
        _git(clone, "config", "remote.origin.promisor", "true")
        _git(clone, "config", "remote.origin.partialclonefilter", "blob:none")
        if url.startswith("https://github.com/") and shutil.which("gh"):
            # The app already talks to GitHub with the GitHub CLI's login; let git use it too,
            # for this clone only, so that private repositories work without more setup.
            _git(clone, "config", "--add", "credential.https://github.com.helper", "!gh auth git-credential")
    except CheckoutError:
        shutil.rmtree(clone, ignore_errors=True)
        raise


def _rev(directory: Path, ref: str) -> str | None:
    done = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True, text=True, timeout=QUICK_TIMEOUT, env=_env(),
    )
    return done.stdout.strip() or None if done.returncode == 0 else None


def _git(directory: Path, *args: str, timeout: int = QUICK_TIMEOUT) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(directory), *args], capture_output=True, text=True, timeout=timeout, env=_env()
        )
    except FileNotFoundError as error:
        raise CheckoutError("git is not installed where this app can find it.") from error
    except subprocess.TimeoutExpired as error:
        raise CheckoutError(f"`git {args[0]}` took longer than {timeout} seconds and was stopped.") from error
    if done.returncode != 0:
        said = " ".join((done.stderr or done.stdout).split())[-400:]
        raise CheckoutError(f"`git {args[0]}` failed: {said or 'no explanation given'}")
    return done.stdout


def _env() -> dict[str, str]:
    """Never let git stop to ask a question: there is nobody at this terminal to answer."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return env
