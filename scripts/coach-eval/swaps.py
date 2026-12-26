"""Action-swap detector (#81): the text says the player did something else.

#78's rubric found that the main faithfulness error was a swapped action:
"You checked the board" when the player bet. This counts it automatically:
every "You <past-tense action>" claim (also "you chose to <action>") whose
action differs from the chosen label's. It is a proxy; the blind rubric's F
score stays the judge. "you could have checked" is not a claim.
"""
from __future__ import annotations

import re

_VERBS = {
    "checked": "check", "check": "check",
    "bet": "bet",
    "folded": "fold", "fold": "fold",
    "called": "call", "call": "call",
    "raised": "raise", "raise": "raise",
}
_CLAIM = re.compile(
    r"\byou\s+(?:have\s+|just\s+)?"
    r"(checked|bet|folded|called|raised|went all[- ]in"
    r"|chose to (?:check|bet|fold|call|raise|go all[- ]in)"
    r"|decided to (?:check|bet|fold|call|raise|go all[- ]in))\b",
    re.I,
)
_KINDS = {"check": "check", "bet": "bet", "fold": "fold", "call": "call", "raise": "raise", "all": "all_in"}


def kind_of(label: str) -> str | None:
    """The action kind of a human label ("Raise to 15bb" -> "raise")."""
    words = label.strip().lower().split()
    return _KINDS.get(words[0]) if words else None


def _claimed(text: str) -> list[str]:
    out = []
    for match in _CLAIM.finditer(text):
        verb = match.group(1).lower()
        for prefix in ("chose to ", "decided to "):
            verb = verb.removeprefix(prefix)
        out.append("all_in" if verb.startswith(("went", "go")) else _VERBS[verb])
    return out


def swapped(text: str, chosen_label: str) -> list[str]:
    """Claimed actions in ``text`` that are not the chosen one, in order, unique."""
    chosen = kind_of(chosen_label)
    if chosen is None or not text:
        return []
    out: list[str] = []
    for kind in _claimed(text):
        if kind != chosen and kind not in out:
            out.append(kind)
    return out


def count(samples: list[dict]) -> dict:
    """``{"texts", "swapped_texts"}`` over samples with ``text`` and ``chosen_label``."""
    texts = swapped_texts = 0
    for x in samples:
        if not x.get("text"):
            continue
        texts += 1
        if swapped(x["text"], x["chosen_label"]):
            swapped_texts += 1
    return {"texts": texts, "swapped_texts": swapped_texts}
