from review_docket.refs import MAX_REFS, find_refs

REPO = "openedx/openedx-core"


def keys(text: str) -> list[str]:
    return [ref.key for ref in find_refs(text, REPO)]


def dependencies(text: str) -> list[str]:
    return [ref.key for ref in find_refs(text, REPO) if ref.depends]


def test_bare_reference_uses_the_pull_requests_own_repository():
    assert keys("Part of #12.") == ["openedx/openedx-core#12"]


def test_qualified_and_url_references():
    text = "See openedx/openedx-platform#345 and https://github.com/openedx/XBlock/pull/7#discussion_r1."
    assert keys(text) == ["openedx/openedx-platform#345", "openedx/xblock#7"]


def test_the_same_target_is_reported_once():
    text = "Fixes #12. Details in [#12](https://github.com/openedx/openedx-core/issues/12)."
    assert keys(text) == ["openedx/openedx-core#12"]


def test_code_comments_and_quotes_are_ignored():
    text = "\n".join(
        [
            "<!-- template: link the issue, e.g. #1 -->",
            "```",
            "color: #123;",
            "```",
            "Use `#456` as the anchor.",
            "> someone said #789",
            "Really about #5.",
        ]
    )
    assert keys(text) == ["openedx/openedx-core#5"]


def test_things_that_only_look_like_references():
    assert keys("See page#3, the &#123; entity, and https://example.com/a#12.") == []


def test_dependency_phrases():
    assert dependencies("Depends on #12.") == ["openedx/openedx-core#12"]
    assert dependencies("This is stacked on top of openedx/openedx-core#13") == ["openedx/openedx-core#13"]
    assert dependencies("Follow-up to https://github.com/openedx/openedx-core/pull/14") == [
        "openedx/openedx-core#14"
    ]
    assert dependencies("Blocked by PR #15 and #16") == ["openedx/openedx-core#15", "openedx/openedx-core#16"]


def test_a_plain_mention_is_not_a_dependency():
    assert dependencies("Part of #12. Similar to #13.") == []


def test_a_dependency_phrase_does_not_reach_past_other_words():
    assert dependencies("Depends on the migration landing first; see also #12") == []


def test_dependency_list_under_a_heading_line():
    text = "Depends on:\n- #12\n- openedx/openedx-platform#13\n\nAlso mentions #14."
    assert dependencies(text) == ["openedx/openedx-core#12", "openedx/openedx-platform#13"]


def test_a_later_dependency_phrase_upgrades_an_earlier_mention():
    refs = find_refs("Related to #12.\n\nDepends on #12.", REPO)
    assert [(ref.key, ref.depends) for ref in refs] == [("openedx/openedx-core#12", True)]


def test_reference_count_is_capped():
    text = " ".join(f"#{number}" for number in range(1, MAX_REFS + 20))
    assert len(find_refs(text, REPO)) == MAX_REFS


def test_empty_text():
    assert find_refs(None, REPO) == []
    assert find_refs("", REPO) == []
