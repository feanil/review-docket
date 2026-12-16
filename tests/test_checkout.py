import shutil
import subprocess

import pytest

from review_docket.checkout import CheckoutError, prepare


def git(directory, *args):
    done = subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def upstream(tmp_path):
    """A stand-in for GitHub: a repository with a main branch and one pull request."""
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "--quiet", "--initial-branch=main")
    (work / "app.py").write_text("print('one')\n")
    git(work, "add", ".")
    git(work, "commit", "--quiet", "-m", "Start")
    git(work, "checkout", "--quiet", "-b", "feature")
    (work / "app.py").write_text("print('two')\n")
    git(work, "commit", "--quiet", "-am", "Change it")

    served = tmp_path / "served" / "acme" / "widgets.git"
    served.parent.mkdir(parents=True)
    git(tmp_path, "clone", "--quiet", "--bare", str(work), str(served))
    git(served, "update-ref", "refs/pull/7/head", "refs/heads/feature")
    git(served, "update-ref", "-d", "refs/heads/feature")

    def push(message, text, *, force=False):
        """Have the author add a commit to the pull request (or rewrite it)."""
        if force:
            git(work, "reset", "--quiet", "--hard", "main")
        (work / "app.py").write_text(text)
        git(work, "commit", "--quiet", "-am", message)
        git(work, "push", "--quiet", "--force", str(served), "feature:refs/pull/7/head")
        return git(work, "rev-parse", "HEAD")

    def check_out(number=7, base="main", checkout_dir=None):
        return prepare(
            repos_dir=tmp_path / "repos",
            checkouts_dir=tmp_path / "checkouts",
            clone_url="file://" + str(tmp_path / "served") + "/{repo}.git",
            repo="acme/widgets",
            number=number,
            base_ref=base,
            checkout_dir=checkout_dir,
        )

    return check_out, push, git(work, "rev-parse", "HEAD")


def test_checks_out_the_pull_request_beside_its_base(upstream):
    check_out, _, head = upstream
    result = check_out()
    assert result.head_sha == head
    assert result.note == ""
    assert (result.path / "app.py").read_text() == "print('two')\n"
    assert result.path.parts[-3:] == ("acme", "widgets", "pr-7")
    assert git(result.path, "rev-parse", "--abbrev-ref", "HEAD") == "pr-7"
    # The base branch is there to compare against.
    assert git(result.path, "diff", "--stat", "origin/main...HEAD").startswith("app.py")


def test_a_second_review_moves_to_the_newest_commit(upstream):
    check_out, push, _ = upstream
    check_out()
    newer = push("More", "print('three')\n")
    result = check_out()
    assert result.head_sha == newer
    assert (result.path / "app.py").read_text() == "print('three')\n"


def test_follows_a_force_push(upstream):
    check_out, push, _ = upstream
    check_out()
    rewritten = push("Start over", "print('rewritten')\n", force=True)
    result = check_out()
    assert result.head_sha == rewritten
    assert result.note == ""


def test_never_overwrites_uncommitted_work(upstream):
    check_out, push, head = upstream
    first = check_out()
    (first.path / "app.py").write_text("print('my experiment')\n")
    push("More", "print('three')\n")
    result = check_out()
    assert result.head_sha == head
    assert "uncommitted changes" in result.note
    assert (result.path / "app.py").read_text() == "print('my experiment')\n"


def test_never_discards_commits_made_in_the_checkout(upstream):
    check_out, push, _ = upstream
    first = check_out()
    (first.path / "probe.py").write_text("print('probe')\n")
    git(first.path, "add", ".")
    git(first.path, "commit", "--quiet", "-m", "A probe")
    mine = git(first.path, "rev-parse", "HEAD")
    push("More", "print('three')\n")
    result = check_out()
    assert result.head_sha == mine
    assert "commits of its own" in result.note


def test_keeps_untracked_files_when_it_moves(upstream):
    check_out, push, _ = upstream
    first = check_out()
    (first.path / "notes.txt").write_text("keep me\n")
    newer = push("More", "print('three')\n")
    result = check_out()
    assert result.head_sha == newer
    assert (result.path / "notes.txt").read_text() == "keep me\n"


def test_a_repository_with_a_folder_of_its_own_is_checked_out_there(upstream, tmp_path):
    check_out, push, head = upstream
    mounted = tmp_path / "my-clone" / ".claude" / "review-docket"
    result = check_out(checkout_dir=mounted)
    assert (result.path, result.head_sha, result.note) == (mounted / "pr-7", head, "")
    assert git(result.path, "rev-parse", "--abbrev-ref", "HEAD") == "pr-7"
    assert not (tmp_path / "checkouts").exists()
    newer = push("More", "print('three')\n")
    assert check_out(checkout_dir=mounted).head_sha == newer


def test_a_pull_request_checked_out_before_its_folder_was_set_stays_where_it_is(upstream, tmp_path):
    """git lets a branch be checked out in one working tree at a time, so the old one is used until it is gone."""
    check_out, push, _ = upstream
    old = check_out().path
    mounted = tmp_path / "my-clone" / "reviews"
    newer = push("More", "print('three')\n")
    result = check_out(checkout_dir=mounted)
    assert (result.path, result.head_sha) == (old, newer)              # still kept up to date
    assert f"already checked out at {old}" in result.note and str(mounted) in result.note

    (old / "app.py").write_text("print('my experiment')\n")
    push("Again", "print('four')\n")
    kept = check_out(checkout_dir=mounted)
    assert kept.path == old and "already checked out" in kept.note and "uncommitted changes" in kept.note

    shutil.rmtree(old)
    moved = check_out(checkout_dir=mounted)
    assert (moved.path, moved.note) == (mounted / "pr-7", "")
    assert (moved.path / "app.py").read_text() == "print('four')\n"


def test_reports_a_pull_request_that_does_not_exist(upstream):
    check_out, _, _ = upstream
    with pytest.raises(CheckoutError, match="git fetch"):
        check_out(number=99)


@pytest.mark.parametrize("repo, base", [("acme/../etc", "main"), ("acme/widgets", "--upload-pack=x"), ("acme/widgets", "a..b"), ("acme", "main")])
def test_refuses_names_that_could_escape(tmp_path, repo, base):
    with pytest.raises(CheckoutError):
        prepare(repos_dir=tmp_path / "r", checkouts_dir=tmp_path / "c", clone_url="file:///nowhere/{repo}.git",
                repo=repo, number=1, base_ref=base)
    assert not (tmp_path / "r").exists()
