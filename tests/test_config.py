import pytest

from review_docket.config import ConfigError, parse_config


def test_reviews_are_off_until_a_notes_folder_is_set(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    assert config.sessions.notes_dir is None
    assert config.notes_dir_for(sensitive=False) is None
    assert config.notes_dir_for(sensitive=True) is None
    # There is always one profile, so the feature works as soon as the folder is set.
    assert [profile.name for profile in config.sessions.profiles] == ["review"]
    assert config.sessions.default_profile == "review"


def test_sensitive_notes_never_share_a_folder_with_the_rest(tmp_path):
    config = parse_config({"sessions": {"notes_dir": "~/reviews"}}, base_dir=tmp_path)
    assert config.notes_dir_for(sensitive=False).name == "reviews"
    assert config.notes_dir_for(sensitive=True) == tmp_path / "var" / "notes"
    assert config.checkouts_dir == tmp_path / "var" / "checkouts"
    assert config.sessions_db_path == tmp_path / "var" / "sessions.db"

    elsewhere = parse_config({"sessions": {"notes_dir": "shared", "sensitive_notes_dir": "private"}}, base_dir=tmp_path)
    assert elsewhere.notes_dir_for(sensitive=True) == tmp_path / "private"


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
    ({"sessions": {"terminal_theme": "sepia"}}, "'dark' or 'light'"),
    ({"sessions": {"notes_dir": "var/notes"}}, "must not be inside data_dir"),
    ({"sessions": {"notes_dir": "n", "sensitive_notes_dir": "n/private"}}, "must be apart from notes_dir"),
    ({"sessions": {"notes_dir": "n", "sensitive_notes_dir": "state/private"}}, "must be apart from state_dir"),
    ({"sessions": {"notes_dir": "n", "checkouts_dir": "n/code"}}, "checkouts_dir must not be inside notes_dir"),
    ({"prices": {"claude-x": {"input": 1}}}, "needs output"),
    ({"prices": {"claude-x": {"input": -1, "output": 1}}}, "cannot be negative"),
])
def test_rejects_session_settings_it_cannot_honor(tmp_path, raw, message):
    with pytest.raises(ConfigError) as error:
        parse_config(raw, base_dir=tmp_path)
    assert message in str(error.value)


def test_the_example_configuration_loads(tmp_path):
    import tomllib
    from pathlib import Path

    raw = tomllib.loads((Path(__file__).parent.parent / "config.example.toml").read_text())
    config = parse_config(raw, base_dir=tmp_path)
    assert config.sessions.notes_dir is None           # off until the user chooses a folder
    assert config.sessions.profiles[0].label == "Full review"


def test_claude_reads_nothing_until_it_is_turned_on(tmp_path):
    config = parse_config({}, base_dir=tmp_path)
    assert config.ai.enabled is False and config.ai.sensitive is False
    assert (config.ai.model, config.ai.effort, config.ai.after_sync) == ("sonnet", "low", True)

    chosen = parse_config({"ai": {"enabled": True, "model": "haiku", "sensitive": True, "parallel": 2, "max_per_pass": 10}}, base_dir=tmp_path)
    assert (chosen.ai.enabled, chosen.ai.model, chosen.ai.sensitive, chosen.ai.parallel, chosen.ai.max_per_pass) == (True, "haiku", True, 2, 10)


@pytest.mark.parametrize("raw, message", [
    ({"ai": {"model": "sonnet --dangerously"}}, "does not look like a model name"),
    ({"ai": {"effort": "extreme"}}, "effort must be one of"),
    ({"ai": {"parallel": 0}}, "between 1 and 16"),
    ({"ai": {"max_per_pass": 0}}, "at least 1"),
    ({"ai": {"enabled": "yes"}}, "must be a bool"),
    ({"ai": {"provider": "other"}}, "Unknown setting 'provider' in [ai]"),
])
def test_rejects_ai_settings_it_cannot_honor(tmp_path, raw, message):
    with pytest.raises(ConfigError) as error:
        parse_config(raw, base_dir=tmp_path)
    assert message in str(error.value)


def test_the_fold_can_be_set_or_turned_off(tmp_path):
    assert parse_config({}, base_dir=tmp_path).status.fold_after_days == 28
    assert parse_config({"status": {"fold_after_days": 0}}, base_dir=tmp_path).status.fold_after_days == 0
    with pytest.raises(ConfigError, match="fold_after_days must be 0"):
        parse_config({"status": {"fold_after_days": -1}}, base_dir=tmp_path)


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


def test_the_terminal_is_dark_unless_told_otherwise(tmp_path):
    assert parse_config({}, base_dir=tmp_path).sessions.terminal_theme == "dark"
    assert parse_config({"sessions": {"terminal_theme": "light"}}, base_dir=tmp_path).sessions.terminal_theme == "light"


def test_posting_reviews_is_on_unless_turned_off(tmp_path):
    assert parse_config({}, tmp_path).sessions.post_reviews is True
    assert parse_config({"sessions": {"post_reviews": False}}, tmp_path).sessions.post_reviews is False
    with pytest.raises(ConfigError, match="post_reviews"):
        parse_config({"sessions": {"post_reviews": "yes"}}, tmp_path)
    # A profile's own prompt may name the file the app posts, and may leave it out.
    named = parse_config({"profiles": {"x": {"prompt": 'Write the review to {review_file}, as {{"body": "..."}}.'}}}, tmp_path)
    assert "{review_file}" in named.sessions.profiles[0].prompt
