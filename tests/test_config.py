import tomllib
from pathlib import Path

import pytest

from review_docket import cli
from review_docket.config import (
    ConfigError,
    config_home,
    data_home,
    example_config,
    find_config_path,
    load_config,
    parse_config,
    write_starter_config,
)


def test_reviews_are_off_until_a_notes_folder_is_set(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    assert config.sessions.notes_dir is None
    assert config.notes_dir_for(sensitive=False) is None
    assert config.notes_dir_for(sensitive=True) is None
    # There is always one profile, so the feature works as soon as the folder is set.
    assert [profile.name for profile in config.sessions.profiles] == ["review"]
    assert config.sessions.default_profile == "review"


def test_sensitive_notes_never_share_a_folder_with_the_rest(tmp_path, xdg_dirs):
    config = parse_config({"sessions": {"notes_dir": "~/reviews"}}, base_dir=tmp_path)
    local = xdg_dirs.data / "review-docket" / "local"
    assert config.notes_dir_for(sensitive=False).name == "reviews"
    assert config.notes_dir_for(sensitive=True) == local / "notes"
    assert config.checkouts_dir == local / "checkouts"
    assert config.sessions_db_path == local / "sessions.db"

    elsewhere = parse_config({"sessions": {"notes_dir": "shared", "sensitive_notes_dir": "private"}}, base_dir=tmp_path)
    assert elsewhere.notes_dir_for(sensitive=True) == tmp_path / "private"


def test_data_and_state_default_to_the_users_data_folder(tmp_path, xdg_dirs):
    config = parse_config({}, base_dir=tmp_path)
    assert config.data_dir == xdg_dirs.data / "review-docket" / "local"
    assert config.state_dir == xdg_dirs.data / "review-docket" / "shared"


def test_relative_paths_are_read_from_the_configuration_files_folder(tmp_path):
    config = parse_config({"paths": {"data_dir": "var", "state_dir": "~/synced/docket"}}, base_dir=tmp_path)
    assert config.data_dir == tmp_path / "var"
    assert config.state_dir == Path.home() / "synced" / "docket"


def test_base_directories_follow_xdg_and_ignore_relative_values():
    assert config_home({}) == Path.home() / ".config" / "review-docket"
    assert data_home({}) == Path.home() / ".local" / "share" / "review-docket"
    assert data_home({"XDG_DATA_HOME": "/srv/data"}) == Path("/srv/data/review-docket")
    # The XDG specification says a relative value is invalid and is to be ignored.
    assert config_home({"XDG_CONFIG_HOME": "relative/config"}) == Path.home() / ".config" / "review-docket"


def test_the_configuration_file_is_the_one_named_then_the_environments_then_the_users(tmp_path):
    home = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert find_config_path(environ=home) == tmp_path / "xdg" / "review-docket" / "config.toml"
    named = {**home, "REVIEW_DOCKET_CONFIG": str(tmp_path / "from-env.toml")}
    assert find_config_path(environ=named) == tmp_path / "from-env.toml"
    assert find_config_path(str(tmp_path / "from-flag.toml"), environ=named) == tmp_path / "from-flag.toml"


def test_the_users_configuration_file_is_read_with_paths_relative_to_it(xdg_dirs):
    folder = xdg_dirs.config / "review-docket"
    folder.mkdir(parents=True)
    (folder / "config.toml").write_text('[server]\nport = 9000\n[paths]\ndata_dir = "here"\n', encoding="utf-8")
    config = load_config()
    assert config.server.port == 9000
    assert config.data_dir == folder / "here"


def test_a_config_toml_in_the_current_folder_is_not_read_but_is_pointed_out(tmp_path, monkeypatch, xdg_dirs):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError) as raised:
        load_config()
    assert str(xdg_dirs.config / "review-docket" / "config.toml") in str(raised.value)
    assert "no longer reads" not in str(raised.value)

    (Path.cwd() / "config.toml").write_text("[server]\nport = 9000\n", encoding="utf-8")
    with pytest.raises(ConfigError) as raised:
        load_config()
    assert f"--config {Path.cwd() / 'config.toml'}" in str(raised.value)
    assert "full paths" in str(raised.value)


def test_profiles_carry_their_own_model_effort_and_skills(tmp_path):
    config = parse_config(
        {
            "sessions": {"notes_dir": "notes", "default_profile": "quick"},
            "profiles": {
                "full": {"label": "Full review", "model": "fable", "effort": "xhigh", "skills": ["me:style", "me:checks"],
                         "allowed_tools": ["Bash(git *)"], "max_budget_usd": 12, "permission_mode": "acceptEdits"},
                "quick": {"prompt": "Skim {url}."},
            },
        },
        base_dir=tmp_path,
    )
    full, quick = config.sessions.profiles
    assert (full.label, full.model, full.effort, full.max_budget_usd) == ("Full review", "fable", "xhigh", 12.0)
    assert full.skills == ("me:style", "me:checks") and full.allowed_tools == ("Bash(git *)",)
    assert full.permission_mode == "acceptEdits"
    assert (quick.label, quick.prompt) == ("Quick", "Skim {url}.")
    assert config.sessions.profile(None) is quick
    assert config.sessions.profile("full") is full
    assert config.sessions.profile("missing") is None


def test_a_repository_can_have_a_checkout_folder_of_its_own(tmp_path, xdg_dirs):
    config = parse_config(
        {"sessions": {"checkouts_by_repo": {
            "OpenEdX/openedx-platform": "~/Projects/edx-platform/.claude/review-docket",
            "acme/widgets": "widgets-checkouts",
        }}},
        base_dir=tmp_path,
    )
    assert config.sessions.checkouts_for("openedx/openedx-platform") == Path.home() / "Projects/edx-platform/.claude/review-docket"
    assert config.sessions.checkouts_for("ACME/Widgets") == tmp_path / "widgets-checkouts"
    assert config.sessions.checkouts_for("acme/gadgets") is None
    assert parse_config({}, base_dir=tmp_path).sessions.checkouts_by_repo == ()


def test_environments_say_what_a_review_can_be_given_on_top_of_its_profile(tmp_path, xdg_dirs):
    config = parse_config(
        {"environments": {
            "dev-box": {
                "label": "Dev box",
                "add_dirs": ["~/code", "shared", "~/code"],
                "allowed_tools": ["Bash(docker exec *)", "Bash(docker ps *)", "Bash(docker exec *)"],
                "prompt": "\n  The pull request is at /mnt/pr-{number} in the box.\n\n",
            },
            "my_clones": {},
        }},
        base_dir=tmp_path,
    )
    box, clones = config.sessions.environments
    assert box.name == "dev-box" and box.label == "Dev box"
    assert box.add_dirs == (Path.home() / "code", tmp_path / "shared")
    assert box.allowed_tools == ("Bash(docker exec *)", "Bash(docker ps *)")
    assert box.prompt == "The pull request is at /mnt/pr-{number} in the box."
    assert (clones.label, clones.add_dirs, clones.allowed_tools, clones.prompt) == ("My clones", (), (), "")
    assert config.sessions.environment("my_clones") is clones and config.sessions.environment("tutor") is None
    assert parse_config({}, base_dir=tmp_path).sessions.environments == ()


def test_prices_fill_in_the_usual_cache_rates(tmp_path):
    config = parse_config({"prices": {"claude-next-9": {"input": 3, "output": 15, "cache_read": 0.3}}}, base_dir=tmp_path)
    model, price = config.sessions.prices[0]
    assert model == "claude-next-9"
    assert (price.input, price.output, price.cache_read, price.cache_write_5m, price.cache_write_1h) == (3, 15, 0.3, 3.75, 6)


@pytest.mark.parametrize("raw, message", [
    ({"profiles": {"x": {"prompt": "Review {pr}"}}}, "placeholder the app cannot fill"),
    ({"profiles": {"x": {"prompt": "  "}}}, "must not be empty"),
    ({"profiles": {"x": {"effort": "extreme"}}}, "effort must be one of"),
    ({"profiles": {"x": {"permission_mode": "bypassPermissions"}}}, "permission_mode must be one of"),
    ({"profiles": {"x": {"max_budget_usd": 0}}}, "more than 0"),
    ({"profiles": {"x": {"max_budget_usd": True}}}, "must be a number"),
    ({"profiles": {"x": {"model": "opus; rm -rf /"}}}, "does not look like a model name"),
    ({"profiles": {"x": {"colour": "red"}}}, "Unknown setting 'colour' in [profiles.x]"),
    ({"profiles": {"Bad Name": {}}}, "Profile names use lowercase"),
    ({"sessions": {"default_profile": "nope"}}, "is not a profile"),
    ({"sessions": {"clone_url": "https://example.com/repo.git"}}, "{repo} placeholder"),
    ({"sessions": {"max_running": 0}}, "at least 1"),
    ({"sessions": {"terminal_theme": "sepia"}}, "'auto', 'dark' or 'light'"),
    ({"paths": {"data_dir": "var"}, "sessions": {"notes_dir": "var/notes"}}, "must not be inside data_dir"),
    ({"sessions": {"notes_dir": "n", "sensitive_notes_dir": "n/private"}}, "must be apart from notes_dir"),
    ({"paths": {"state_dir": "state"}, "sessions": {"notes_dir": "n", "sensitive_notes_dir": "state/private"}},
     "must be apart from state_dir"),
    ({"sessions": {"notes_dir": "n", "checkouts_dir": "n/code"}}, "checkouts_dir must not be inside notes_dir"),
    ({"sessions": {"checkouts_by_repo": "elsewhere"}}, "checkouts_by_repo must be a dict"),
    ({"sessions": {"checkouts_by_repo": {"widgets": "w"}}}, "as 'owner/repo', not 'widgets'"),
    ({"sessions": {"checkouts_by_repo": {"acme/widgets": 3}}}, "gives acme/widgets a folder"),
    ({"sessions": {"checkouts_by_repo": {"acme/widgets": " "}}}, "gives acme/widgets a folder"),
    ({"sessions": {"checkouts_by_repo": {"acme/widgets": "a", "Acme/Widgets": "b"}}}, "names Acme/Widgets twice"),
    ({"sessions": {"checkouts_by_repo": {"acme/widgets": "w", "acme/gadgets": "w"}}}, "the same folder"),
    ({"sessions": {"notes_dir": "n", "checkouts_by_repo": {"acme/widgets": "n/w"}}}, "must not be inside notes_dir"),
    ({"paths": {"state_dir": "s"}, "sessions": {"checkouts_by_repo": {"acme/widgets": "s/w"}}}, "must not be inside state_dir"),
    ({"environments": ["dev"]}, "[environments] must be a table of tables"),
    ({"environments": {"Dev": {}}}, "Environment names use lowercase letters"),
    ({"environments": {"dev": "~/code"}}, "[environments.dev] must be a table"),
    ({"environments": {"dev": {"model": "opus"}}}, "Unknown setting 'model' in [environments.dev]"),
    ({"environments": {"dev": {"add_dirs": "~/code"}}}, "add_dirs must be a list"),
    ({"environments": {"dev": {"add_dirs": ["~/code", ""]}}}, "add_dirs must not name an empty path"),
    ({"environments": {"dev": {"allowed_tools": "Bash"}}}, "allowed_tools must be a list"),
    ({"environments": {"dev": {"prompt": "In {nowhere}."}}}, "[environments.dev] prompt has a placeholder"),
    # What a review is given beyond its checkout is an environment's to give, chosen as it starts, never a profile's.
    ({"profiles": {"x": {"add_dirs": ["~/code"]}}}, "Unknown setting 'add_dirs' in [profiles.x]"),
    ({"prices": {"claude-x": {"input": 1}}}, "needs output"),
    ({"prices": {"claude-x": {"input": -1, "output": 1}}}, "cannot be negative"),
])
def test_rejects_session_settings_it_cannot_honor(tmp_path, raw, message):
    with pytest.raises(ConfigError) as error:
        parse_config(raw, base_dir=tmp_path)
    assert message in str(error.value)


def test_the_example_configuration_loads(tmp_path):
    raw = tomllib.loads(example_config())
    config = parse_config(raw, base_dir=tmp_path)
    assert config.sessions.notes_dir is None           # off until the user chooses a folder
    assert config.sessions.profiles[0].label == "Full review"
    assert config.track.owners == ()


def test_init_writes_the_example_where_the_app_will_look(xdg_dirs, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init", "--owner", "openedx", "--owner", "overhangio", "--notes-dir", "notes"]) == 0
    path = xdg_dirs.config / "review-docket" / "config.toml"
    assert f"Wrote {path}." in capsys.readouterr().out

    config = load_config()
    assert config.track.owners == ("openedx", "overhangio")
    # Relative on the command line means under where it was run, so it is written in full.
    assert config.sessions.notes_dir == tmp_path / "notes"
    # Everything else is the example as it stands, every setting explained.
    assert path.read_text().count("\n#") == example_config().count("\n#") - 1     # the notes_dir line, now set


def test_init_keeps_a_home_relative_notes_folder_as_written(tmp_path):
    path = tmp_path / "config.toml"
    write_starter_config(path, notes_dir="~/reviews")
    assert 'notes_dir = "~/reviews"' in path.read_text()


def test_init_never_writes_over_a_configuration_file(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[server]\nport = 9000\n")
    with pytest.raises(ConfigError, match="already a configuration file"):
        write_starter_config(path)
    assert path.read_text() == "[server]\nport = 9000\n"


def test_init_writes_nothing_the_app_would_refuse(tmp_path):
    with pytest.raises(ConfigError, match="not a GitHub user or organization"):
        write_starter_config(tmp_path / "config.toml", owners=["open edx"])
    with pytest.raises(ConfigError, match="must not be inside data_dir"):
        write_starter_config(tmp_path / "config.toml", notes_dir=str(data_home() / "local" / "notes"))
    assert not (tmp_path / "config.toml").exists()


def test_claude_reads_nothing_until_it_is_turned_on(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    assert config.ai.enabled is False and config.ai.sensitive is False
    assert (config.ai.model, config.ai.effort, config.ai.after_sync) == ("sonnet", "low", True)

    chosen = parse_config({"ai": {"enabled": True, "model": "haiku", "sensitive": True, "parallel": 2, "max_per_pass": 10}}, base_dir=tmp_path)
    assert (chosen.ai.enabled, chosen.ai.model, chosen.ai.sensitive, chosen.ai.parallel, chosen.ai.max_per_pass) == (True, "haiku", True, 2, 10)


def test_readings_have_a_daily_budget_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).ai.daily_budget_usd == 5.0
    assert parse_config({"ai": {"daily_budget_usd": 5}}, base_dir=tmp_path).ai.daily_budget_usd == 5.0
    assert parse_config({"ai": {"daily_budget_usd": 0.5}}, base_dir=tmp_path).ai.daily_budget_usd == 0.5
    assert parse_config({"ai": {"daily_budget_usd": 0}}, base_dir=tmp_path).ai.daily_budget_usd == 0.0     # no limit


@pytest.mark.parametrize("raw, message", [
    ({"ai": {"model": "sonnet --dangerously"}}, "does not look like a model name"),
    ({"ai": {"effort": "extreme"}}, "effort must be one of"),
    ({"ai": {"parallel": 0}}, "between 1 and 16"),
    ({"ai": {"max_per_pass": 0}}, "at least 1"),
    ({"ai": {"daily_budget_usd": -1}}, "0 (no limit) or more"),
    ({"ai": {"daily_budget_usd": "2"}}, "daily_budget_usd must be a number"),
    ({"ai": {"enabled": "yes"}}, "must be a bool"),
    ({"ai": {"provider": "other"}}, "Unknown setting 'provider' in [ai]"),
])
def test_rejects_ai_settings_it_cannot_honor(tmp_path, raw, message):
    with pytest.raises(ConfigError) as error:
        parse_config(raw, base_dir=tmp_path)
    assert message in str(error.value)


def test_rows_stall_after_four_weeks_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).status.stalled_after_days == 28
    assert parse_config({"status": {"stalled_after_days": 10}}, base_dir=tmp_path).status.stalled_after_days == 10
    with pytest.raises(ConfigError, match="stalled_after_days must be at least 1"):
        parse_config({"status": {"stalled_after_days": 0}}, base_dir=tmp_path)
    # Quiet rows were once folded away in their lane, after fold_after_days. They stall now, and a configuration
    # that still sets it loads as it did.
    assert parse_config({"status": {"fold_after_days": 21}}, base_dir=tmp_path).status == parse_config({}, base_dir=tmp_path).status


def test_a_snooze_lasts_a_week_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).status.snooze_days == 7
    assert parse_config({"status": {"snooze_days": 0}}, base_dir=tmp_path).status.snooze_days == 0
    with pytest.raises(ConfigError, match="snooze_days must be 0"):
        parse_config({"status": {"snooze_days": -3}}, base_dir=tmp_path)


def test_the_desktop_window_keeps_a_dozen_panes_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).desktop.keep_open == 20
    assert parse_config({"desktop": {"keep_open": 4}}, base_dir=tmp_path).desktop.keep_open == 4
    for wrong in (0, 51):
        with pytest.raises(ConfigError, match="keep_open must be between 1 and 50"):
            parse_config({"desktop": {"keep_open": wrong}}, base_dir=tmp_path)


def test_the_keyboard_follows_the_pointer_only_when_asked(tmp_path):
    assert parse_config({}, base_dir=tmp_path).desktop.focus_follows_mouse is False
    assert parse_config({"desktop": {"focus_follows_mouse": True}}, base_dir=tmp_path).desktop.focus_follows_mouse is True
    with pytest.raises(ConfigError, match="focus_follows_mouse must be a bool"):
        parse_config({"desktop": {"focus_follows_mouse": "yes"}}, base_dir=tmp_path)


def test_the_terminal_follows_the_desktop_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).sessions.terminal_theme == "auto"
    for theme in ("dark", "light", "auto"):
        assert parse_config({"sessions": {"terminal_theme": theme}}, base_dir=tmp_path).sessions.terminal_theme == theme


def test_posting_reviews_is_on_unless_turned_off(tmp_path):
    assert parse_config({}, tmp_path).sessions.post_reviews is True
    assert parse_config({"sessions": {"post_reviews": False}}, tmp_path).sessions.post_reviews is False
    with pytest.raises(ConfigError, match="post_reviews"):
        parse_config({"sessions": {"post_reviews": "yes"}}, tmp_path)
    # A profile's own prompt may name the file the app posts, and may leave it out.
    named = parse_config({"profiles": {"x": {"prompt": 'Write the review to {review_file}, as {{"body": "..."}}.'}}}, tmp_path)
    assert "{review_file}" in named.sessions.profiles[0].prompt


def test_init_on_a_mac_says_the_launcher_puts_the_app_in_applications(xdg_dirs, monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys, "platform", "linux")
    assert cli.main(["init"]) == 0
    assert "review-docket launcher" not in capsys.readouterr().out
    (xdg_dirs.config / "review-docket" / "config.toml").unlink()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert cli.main(["init"]) == 0
    assert "`review-docket launcher` puts Review Docket in your Applications folder" in capsys.readouterr().out
