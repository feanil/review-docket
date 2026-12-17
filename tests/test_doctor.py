"""`review-docket doctor`: what it checks, what it says, and the fixes it gives."""

import subprocess
from pathlib import Path

import httpx
import pytest

from review_docket import cli, doctor
from review_docket.doctor import FAIL, GH_INSTALL, NOTE, OK, WARN, Finding, Machine, diagnose, report


def on_path(*missing):
    """A PATH with git, gh and claude on it, less any named."""
    found = {name: f"/usr/bin/{name}" for name in ("git", "gh", "claude") if name not in missing}
    return found.get


def runner(*, claude="2.1.346 (Claude Code)", gh_signed_in=True):
    """Stands in for the commands doctor runs, and notes how each was run."""
    def run(command, **options):
        run.calls.append((command, options))
        if command[1:] == ["auth", "token"]:
            return subprocess.CompletedProcess(command, 0 if gh_signed_in else 1, stdout="gho_fromgh\n" if gh_signed_in else "")
        if command[1:] == ["--version"]:
            said = {"git": "git version 2.53.0", "claude": claude}[Path(command[0]).name]
            return subprocess.CompletedProcess(command, 0, stdout=said + "\n")
        raise AssertionError(f"doctor ran something unexpected: {command}")
    run.calls = []
    return run


def github(status=200, scopes="repo, read:org, gist", login="someone"):
    """Stands in for GitHub's API, and keeps the requests it was sent."""
    def answer(request):
        answer.seen.append(request)
        headers = {} if scopes is None else {"X-OAuth-Scopes": scopes}
        return httpx.Response(status, json={"login": login}, headers=headers)
    answer.seen = []
    return answer


@pytest.fixture
def env(xdg_dirs):
    """The environment doctor sees: the test's own base directories, and no token in it."""
    return {"XDG_CONFIG_HOME": str(xdg_dirs.config), "XDG_DATA_HOME": str(xdg_dirs.data)}


@pytest.fixture
def configure(xdg_dirs):
    """Write a configuration file where doctor looks for one."""
    def write(text=""):
        path = xdg_dirs.config / "review-docket" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path
    return write


def a_machine(env, *, api=None, **overrides):
    values = dict(
        environ=env, which=on_path(), run=runner(), transport=httpx.MockTransport(api or github()),
        has_module=lambda name: True, bundled_claudes=lambda: [], platform="linux", from_checkout=True,
    )
    values.update(overrides)
    return Machine(**values)


def by_topic(findings):
    return {finding.topic: finding for finding in findings}


def test_a_machine_with_everything_is_all_set(env, configure, tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    configure(f'[sessions]\nnotes_dir = "{notes}"\n[ai]\nenabled = true\n')
    api = github()
    findings = diagnose(machine=a_machine(env, api=api))

    assert [finding.status for finding in findings if finding.topic != "Claude sign-in"] == [OK] * (len(findings) - 1)
    found = by_topic(findings)
    assert found["GitHub"].said == "Signed in as someone, with the token from the GitHub CLI's sign-in."
    assert found["Claude Code"].said == "2.1.346, at /usr/bin/claude"
    assert found["Claude sign-in"].status == NOTE           # never checked: that would cost a request to Claude
    assert found["Data"].said.endswith("(made when first needed)")
    # The one request doctor sends: GitHub's, asking whose the token is.
    assert [str(request.url) for request in api.seen] == ["https://api.github.com/user"]
    assert api.seen[0].headers["authorization"] == "Bearer gho_fromgh"
    assert report(findings).endswith("All set.")


def test_with_no_configuration_it_says_to_run_init_and_checks_the_rest(env):
    findings = diagnose(machine=a_machine(env))
    assert findings[0].status == FAIL and findings[0].topic == "Configuration"
    assert findings[0].fix == "review-docket init"
    found = by_topic(findings)
    assert found["git"].status == OK and found["GitHub"].status == OK
    # With no configuration, nothing is known to need Claude Code, so finding it is only worth saying.
    assert "Claude sign-in" not in found

    named = diagnose("/elsewhere/docket.toml", machine=a_machine(env))
    assert named[0].fix == "review-docket --config /elsewhere/docket.toml init"


def test_a_configuration_the_app_would_refuse_is_reported_with_why(env, configure):
    configure("[nonsense]\n")
    finding = diagnose(machine=a_machine(env))[0]
    assert finding.status == FAIL and "Unknown configuration section" in finding.said
    assert finding.fix.startswith("Edit ")


def test_folders_the_app_could_not_use_are_failures(env, configure, tmp_path):
    blocked = tmp_path / "a-file"
    blocked.write_text("")
    configure(f'[paths]\ndata_dir = "{blocked}"\nstate_dir = "{tmp_path / "shared"}"\n'
              f'[sessions]\nnotes_dir = "{tmp_path / "notes"}"\n')
    found = by_topic(diagnose(machine=a_machine(env)))
    assert found["Data"].status == FAIL and "is a file" in found["Data"].said
    assert found["Shared state"].status == OK
    assert found["Review notes"].status == WARN and found["Review notes"].fix == f"mkdir -p {tmp_path / 'notes'}"


def test_reviews_that_are_off_are_said_to_be_off_and_need_nothing(env, configure):
    configure()
    found = by_topic(diagnose(machine=a_machine(env, which=on_path("git", "claude"))))
    assert found["Review notes"].status == NOTE
    assert found["git"].status == NOTE and found["Claude Code"].status == NOTE


def test_a_repositorys_checkout_folder_inside_a_clone_must_be_ignored_there(env, configure, tmp_path):
    clone = tmp_path / "my-clone"
    clone.mkdir()
    subprocess.run(["git", "init", "--quiet", str(clone)], check=True)
    (clone / ".gitignore").write_text(".claude/\n")
    configure(
        "[sessions.checkouts_by_repo]\n"
        f'"acme/ignored" = "{clone / ".claude" / "review-docket"}"\n'
        f'"acme/seen" = "{clone / "reviews"}"\n'
        f'"acme/apart" = "{tmp_path / "elsewhere"}"\n'
    )
    fake = runner()

    def run(command, **options):
        if command[1] == "-C":               # what doctor asks git about the clone: let the real git answer
            return subprocess.run(command, **options)
        return fake(command, **options)

    checkouts = [finding for finding in diagnose(machine=a_machine(env, which=lambda name: name, run=run))
                 if finding.topic == "Checkouts"]
    ignored, seen, apart = checkouts
    assert ignored.status == OK and ignored.said.startswith("acme/ignored: ")
    assert seen.status == WARN and "does not ignore it" in seen.said
    assert seen.fix == f"Add /reviews/ to {clone / '.git' / 'info' / 'exclude'}."
    assert apart.status == OK and apart.said.endswith("(made when first needed)")


def test_with_no_token_it_says_how_to_sign_in(env, configure):
    configure()
    found = by_topic(diagnose(machine=a_machine(env, which=on_path("gh"))))
    assert found["GitHub"].status == FAIL and "not installed" in found["GitHub"].said
    assert found["GitHub"].fix == GH_INSTALL

    found = by_topic(diagnose(machine=a_machine(env, run=runner(gh_signed_in=False))))
    assert "not signed in" in found["GitHub"].said and found["GitHub"].fix == "gh auth login"


def test_a_token_in_the_environment_comes_first_and_a_rejected_one_is_named(env, configure):
    configure()
    run = runner()
    found = by_topic(diagnose(machine=a_machine({**env, "GH_TOKEN": "ghp_mine"}, run=run, api=github(status=401))))
    assert found["GitHub"].status == FAIL and found["GitHub"].said == "GitHub rejected the token from $GH_TOKEN."
    assert "$GH_TOKEN" in found["GitHub"].fix
    assert not any(command[1:] == ["auth", "token"] for command, _ in run.calls)


def test_github_out_of_reach_is_a_failure(env, configure):
    configure()

    def unreachable(request):
        raise httpx.ConnectError("no route to host", request=request)

    found = by_topic(diagnose(machine=a_machine(env, api=unreachable)))
    assert found["GitHub"].status == FAIL and "Could not reach GitHub" in found["GitHub"].said


def test_missing_scopes_are_named_with_the_command_that_adds_them(env, configure):
    configure()
    found = by_topic(diagnose(machine=a_machine(env, api=github(scopes="repo"))))
    assert found["GitHub scopes"].status == WARN and "read:org" in found["GitHub scopes"].said
    assert found["GitHub scopes"].fix == "gh auth refresh -s read:org"

    # A broader scope includes the narrower one.
    found = by_topic(diagnose(machine=a_machine(env, api=github(scopes="repo, admin:org"))))
    assert found["GitHub scopes"].status == OK

    # Projects fields only matter when they are turned on, and then the sync cannot do without them.
    configure("[github]\nprojects = true\n")
    found = by_topic(diagnose(machine=a_machine(env, api=github(scopes="read:org"))))
    assert found["GitHub scopes"].status == FAIL
    assert found["GitHub scopes"].fix == "gh auth refresh -s repo -s read:project"

    # A token of your own making is not the GitHub CLI's to refresh.
    found = by_topic(diagnose(machine=a_machine({**env, "GITHUB_TOKEN": "ghp_mine"}, api=github(scopes="repo"))))
    assert found["GitHub scopes"].fix == "Make a token with read:org and read:project, and put it in $GITHUB_TOKEN."


def test_a_token_that_lists_no_scopes_is_not_judged(env, configure):
    configure()
    found = by_topic(diagnose(machine=a_machine(env, api=github(scopes=None))))
    assert found["GitHub scopes"].status == NOTE and "fine-grained" in found["GitHub scopes"].said


def test_private_clones_need_the_github_cli_when_the_token_comes_from_elsewhere(env, configure, tmp_path):
    configure(f'[sessions]\nnotes_dir = "{tmp_path}"\n')
    found = by_topic(diagnose(machine=a_machine({**env, "GH_TOKEN": "ghp_mine"}, which=on_path("gh"))))
    assert found["GitHub"].status == OK
    assert found["GitHub CLI"].status == WARN and found["GitHub CLI"].fix == GH_INSTALL


def test_claude_code_is_needed_only_by_what_uses_it(env, configure, tmp_path):
    configure("[ai]\nenabled = true\n")
    found = by_topic(diagnose(machine=a_machine(env, which=on_path("claude"))))
    assert found["Claude Code"].status == FAIL and "Claude's readings need it" in found["Claude Code"].said

    configure()
    found = by_topic(diagnose(machine=a_machine(env, which=on_path("claude"))))
    assert found["Claude Code"].status == NOTE


def test_an_old_claude_code_on_linux_cannot_hand_sessions_to_the_desktop_app(env, configure):
    configure()
    old = runner(claude="2.1.300 (Claude Code)")
    found = by_topic(diagnose(machine=a_machine(env, run=old)))
    assert found["Desktop hand-off"].status == WARN and found["Desktop hand-off"].fix == "claude update"

    # The desktop app's own copy steps in, as the app does when handing over.
    found = by_topic(diagnose(machine=a_machine(env, run=old, bundled_claudes=lambda: ["/opt/claude"])))
    assert found["Desktop hand-off"].status == NOTE

    assert "Desktop hand-off" not in by_topic(diagnose(machine=a_machine(env, run=old, platform="darwin")))


def test_claude_code_is_asked_its_version_as_the_app_would_start_it(env, configure):
    configure()
    run = runner()
    diagnose(machine=a_machine({**env, "CLAUDECODE": "1", "PATH": "/usr/bin"}, run=run))
    asked = next(options for command, options in run.calls if Path(command[0]).name == "claude")
    # Inside a Claude session, its variables are left out, as they are for every Claude Code the app starts.
    assert "CLAUDECODE" not in asked["env"] and asked["env"]["PATH"] == "/usr/bin"


def test_the_desktop_window_is_optional_and_installed_as_the_app_was(env, configure):
    configure()
    without_qt = dict(has_module=lambda name: name != "PySide6QtAds")
    found = by_topic(diagnose(machine=a_machine(env, **without_qt)))
    assert found["Desktop window"].status == NOTE and found["Desktop window"].fix == "uv sync --extra desktop"

    found = by_topic(diagnose(machine=a_machine(env, from_checkout=False, **without_qt)))
    assert found["Desktop window"].fix == 'uv tool install "review-docket[desktop] @ git+https://github.com/ormsbee/review-docket"'


def test_a_long_path_is_never_broken_to_wrap_a_line():
    path = "/tmp/a-folder-with-a-long-name/xdg/config/review-docket/config.toml"
    printed = report([Finding(OK, "Configuration", f"There is no configuration file at {path}, and that is fine.")])
    assert path in printed


def test_the_report_puts_each_fix_under_its_finding_and_ends_with_a_verdict():
    findings = [
        Finding(OK, "git", "2.53.0"),
        Finding(WARN, "GitHub scopes", "Without read:org, review requests sent to a team of yours may be missed.",
                "gh auth refresh -s read:org"),
    ]
    lines = report(findings).splitlines()
    assert lines[0] == "ok    git            2.53.0"
    assert lines[1].startswith("warn  GitHub scopes  Without read:org")
    assert lines[2] == "                     Fix: gh auth refresh -s read:org"
    assert lines[-1] == "Nothing stops Review Docket from working, but 1 thing could be better."

    failing = report([Finding(FAIL, "GitHub", "No token.", "gh auth login")] * 2)
    assert failing.endswith("2 problems to fix before Review Docket can do all it is set up to do.")


def test_the_doctor_command_fails_only_when_something_stops_the_app(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "diagnose", lambda explicit: [Finding(WARN, "git", "Old."), Finding(NOTE, "x", "Fine.")])
    assert cli.main(["doctor"]) == 0
    monkeypatch.setattr(doctor, "diagnose", lambda explicit: [Finding(FAIL, "GitHub", "No token.", "gh auth login")])
    assert cli.main(["doctor"]) == 1
    assert "Fix: gh auth login" in capsys.readouterr().out


# -------------------------------------------------------------- on a Mac


def test_on_a_mac_it_says_whether_the_app_is_installed_and_up_to_date(env, configure, tmp_path, monkeypatch):
    import sys

    from review_docket import launcher

    config = configure()
    home = tmp_path / "home"
    mac = dict(env, HOME=str(home))

    def mac_app():
        return by_topic(diagnose(machine=a_machine(mac, platform="darwin")))["Mac app"]

    assert "Mac app" not in by_topic(diagnose(machine=a_machine(mac)))           # Linux has its launcher, unchecked

    missing = mac_app()
    assert missing.status == NOTE and missing.fix == "review-docket launcher" and "terminal only" in missing.said

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launcher, "_run", lambda *arguments: None)
    bundle = launcher.install(config, environ=mac)
    assert mac_app().status == OK

    program = bundle / "Contents" / "MacOS" / launcher.NAME
    program.write_text(program.read_text().replace(str(config.resolve()), "/somewhere/else/config.toml"))
    stale = mac_app()
    assert stale.status == WARN and stale.fix == "review-docket launcher"         # the configuration moved

    import plistlib

    launcher.install(config, environ=mac)
    plist = bundle / "Contents" / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    del info["LSArchitecturePriority"]
    plist.write_bytes(plistlib.dumps(info))
    rosetta = mac_app()
    assert rosetta.status == WARN and rosetta.fix == "review-docket launcher" and "older Review Docket" in rosetta.said

    launcher.remove(environ=mac)
    (bundle / "Contents").mkdir(parents=True)
    (bundle / "Contents" / "Info.plist").write_bytes(b"<plist><dict></dict></plist>")
    someone_elses = mac_app()
    assert someone_elses.status == NOTE and "not one that Review Docket wrote" in someone_elses.said


def test_on_a_mac_with_no_configuration_the_app_is_not_judged(env):
    assert "Mac app" not in by_topic(diagnose(machine=a_machine(dict(env, HOME="/nowhere"), platform="darwin")))
