"""The check an answer must pass before an operator sees it.

A language model writes fluently whether or not it knows. The defence here
is not a request to be careful: it is that every fact in an answer must
point at something the model was actually given, and that code - this file -
verifies the pointing (docs/41 section 5.5).

An answer cites ids in square brackets: `Hall B peaked at 45.0 C [M-c1e62a00]`.
The ids it may cite are exactly the ones in the summary and in the results
of the lookups it made this turn. An answer that cites anything else is
rejected, whatever it says.

What this proves and what it does not: it proves every citation is real. It
does not prove the sentence beside a citation says what the cited item
says. That needs a person, which is why the page shows the sources.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: One id: `I`, `DATA`, `C1`, `G12`, or a letter, a dash and a token
#: (`A-0f040aa7`, `S-214105eb-water_supply_temp`).
_ID = r"(?:DATA|I|[A-Z]{1,2}\d{1,3}|[A-Z]-[A-Za-z0-9_.:-]{2,80})"
ID = re.compile(rf"^{_ID}$")
#: A citation: one or more ids in square brackets, separated by commas.
_CITATION = re.compile(rf"\[\s*({_ID}(?:\s*[,;]\s*{_ID})*)\s*\]")

#: A bracketed word that is not an id: `[rooms]`, `[incident]`, `[data]`.
#: The first real model cited the summary's SECTIONS this way for half its
#: claims (2026-12-01), and because a section name is not shaped like an id
#: those claims went unchecked. It is a citation of something that is not a
#: source, so it is treated as one that was never given.
_NOT_AN_ID = re.compile(r"\[\s*([a-z][a-z0-9_]{2,40})\s*\]")

#: An answer this short may go uncited: "I can only answer about this
#: incident." states no fact about it. Anything longer is making claims.
UNCITED_MAX_CHARS = 280


@dataclass
class Verdict:
    ok: bool
    cited: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    reason: str = ""


def cited_ids(text: str) -> list[str]:
    """Every id an answer cites, in order, once each."""
    seen: dict[str, None] = {}
    for match in _CITATION.finditer(text or ""):
        for part in re.split(r"[,;]", match.group(1)):
            seen.setdefault(part.strip(), None)
    return list(seen)


def ids_in(result: Any) -> set[str]:
    """Every id a lookup's result gives a reader to cite: each `id` field,
    and any string that is itself an id (a group's `examples`, a cause's
    `alarm`)."""
    found: set[str] = set()

    def walk(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif isinstance(node, str) and (key == "id" or len(node) <= 90) and ID.match(node):
            found.add(node)

    walk(result)
    return found


def check(text: str, known: set[str]) -> Verdict:
    """Whether an answer may be shown: every id it cites was given to it,
    and an answer long enough to be stating facts cites at least one."""
    cited = cited_ids(text)
    unknown = [c for c in cited if c not in known]
    if unknown:
        return Verdict(False, cited, unknown,
                       f"it cites {', '.join(unknown[:6])}, which it was never given")
    names = list(dict.fromkeys(_NOT_AN_ID.findall(text or "")))
    if names:
        shown = ", ".join(f"[{n}]" for n in names[:6])
        return Verdict(False, cited, names,
                       f"it cites {shown}, which are names of sections, not ids. An id "
                       'is the value of an "id" field, such as [I], [C1], [G3] or [DATA]')
    if not cited and len((text or "").strip()) > UNCITED_MAX_CHARS:
        return Verdict(False, cited, [], "it states facts without citing a source")
    if not (text or "").strip():
        return Verdict(False, [], [], "it is empty")
    return Verdict(True, cited)
