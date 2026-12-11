"""Find references to issues and pull requests in free text.

GitHub records formal links ("Closes #12") itself. This module finds the informal
ones: a description that says "part of #12" or "depends on openedx/other#34".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_REFS = 30

_FENCED_CODE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_QUOTED_LINE = re.compile(r"^\s*>.*$", re.MULTILINE)

_URL_REF = re.compile(
    r"https?://github\.com/([A-Za-z0-9][\w.-]*)/([\w.-]+)/(?:issues|pull)/(\d+)", re.IGNORECASE
)
_QUALIFIED_REF = re.compile(r"(?<![\w/.-])([A-Za-z0-9][\w.-]*)/([\w.-]+)#(\d+)\b")
_BARE_REF = re.compile(r"(?<![\w/&#.-])#(\d+)\b")

# Words that can sit between a dependency phrase and the reference it governs,
# as in "depends on PR #12 and #13".
_FILLER = re.compile(
    r"(?:\s|[,;:&*_\[\]()\-]|\band\b|\bor\b|\bthe\b|\bPRs?\b|\bpull requests?\b|\bissues?\b"
    r"|https?://\S+|(?:[\w.-]+/[\w.-]+)?#\d+)+$",
    re.IGNORECASE,
)
_DEPENDENCY_PHRASE = re.compile(
    r"(?:\bdepends? on|\bdependent on|\bblocked (?:by|on)|\bstacked on(?: top of)?"
    r"|\bbuil[dt]s? on(?: top of)?|\bbased on|\bon top of|\brequires|\bneeds"
    r"|\bfollow[- ]?up (?:to|of|on|for)|\bfollows(?: up on)?|\bmerged? after|\brebased? on(?:to)?)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Ref:
    """A reference to an issue or pull request; which one is not known until GitHub is asked."""

    owner: str
    name: str
    number: int
    depends: bool = False

    @property
    def repo(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.name}#{self.number}".lower()


def clean_text(text: str) -> str:
    """Drop the parts of Markdown where a '#12' is not a reference: code, comments, quotes."""
    text = _HTML_COMMENT.sub(" ", text)
    text = _FENCED_CODE.sub(" ", text)
    text = _INLINE_CODE.sub(" ", text)
    return _QUOTED_LINE.sub("", text)


def find_refs(text: str | None, default_repo: str) -> list[Ref]:
    """Return the distinct references in `text`, in order of first appearance.

    A bare '#12' refers to `default_repo`. A reference is marked `depends` when a
    phrase such as "depends on" or "stacked on" governs it.
    """
    if not text:
        return []
    text = clean_text(text)
    default_owner, _, default_name = default_repo.partition("/")

    matches: list[tuple[int, str, str, int]] = []
    for match in _URL_REF.finditer(text):
        matches.append((match.start(), match.group(1), match.group(2), int(match.group(3))))
    for match in _QUALIFIED_REF.finditer(text):
        matches.append((match.start(), match.group(1), match.group(2), int(match.group(3))))
    for match in _BARE_REF.finditer(text):
        matches.append((match.start(), default_owner, default_name, int(match.group(1))))
    matches.sort()

    found: dict[str, Ref] = {}
    for start, owner, name, number in matches:
        if name.endswith(".git"):
            name = name[:-4]
        ref = Ref(owner, name, number, depends=_is_dependency(text, start))
        existing = found.get(ref.key)
        if existing is None:
            if len(found) >= MAX_REFS:
                continue
            found[ref.key] = ref
        elif ref.depends and not existing.depends:
            found[ref.key] = Ref(existing.owner, existing.name, existing.number, depends=True)
    return list(found.values())


def _is_dependency(text: str, start: int) -> bool:
    """Say whether the reference starting at `start` is governed by a dependency phrase."""
    line_start = text.rfind("\n", 0, start) + 1
    prefix = _FILLER.sub("", text[line_start:start])
    if prefix.strip():
        return bool(_DEPENDENCY_PHRASE.search(prefix))

    # Nothing but list punctuation before the reference: look for a heading line
    # above, as in "Depends on:" followed by a bulleted list of references.
    position = line_start
    for _ in range(MAX_REFS):
        if position <= 0:
            return False
        previous_start = text.rfind("\n", 0, position - 1) + 1
        line = _FILLER.sub("", text[previous_start : position - 1])
        if line.strip():
            return bool(_DEPENDENCY_PHRASE.search(line))
        position = previous_start
    return False
