"""Invented-reasoning flags (Plan D9): phrases a grounded text can still contain.

The facts never mention other players, the table, odds, bluffs, reads or
"always", never give one option its own equity (#83), and the hand is
heads-up, so any of these in a coach text is a reason the model made up. "should" is flagged only on a decision the player
got right (correct/acceptable, or the best option), where it reads as an
instruction to do what they already did. Only model output is scanned.
"""
from __future__ import annotations

import re
from collections import Counter

PATTERNS: dict[str, re.Pattern[str]] = {
    "other_players": re.compile(r"\bother\s+players?\b|\bopponents\b|\bvillains\b|\beveryone\s+else\b", re.I),
    "table": re.compile(r"\b(?:the|this)\s+table\b|\btable(?:'s)?\s+(?:image|dynamics?|aggression|talk)\b", re.I),
    "pot_odds": re.compile(r"\bpot\s+odds\b", re.I),
    "implied_odds": re.compile(r"\bimplied\s+odds\b", re.I),
    "bluff": re.compile(r"\bbluff\w*", re.I),
    "gto": re.compile(r"\bGTO\b", re.I),
    "reads": re.compile(r"\b(?:no|without|any|your|a|the)\s+reads?\s+(?:on|about)\b|\b(?:without|no|have)\s+reads\b", re.I),
    "always": re.compile(r"\balways\b", re.I),
    # #83 N1: equity is the hand's, whatever the player does; the facts never
    # give an option its own equity, so "the equity of calling" is invented.
    "equity_by_option": re.compile(
        r"\bequity\s+of\s+(?:the\s+)?(?:check|call|fold|bet|rais|all)\w*"
        r"|\b(?:check|call|fold|bet|rais)\w*\s+(?:is|was)\b[^.]*\bwith\s+(?:a\s+)?\d+(?:\.\d+)?%\s+equity"
        r"|\bequity\b[^.]{0,40}\b(?:higher|lower)\s+than\b"
        r"|\b(?:they|both|each)\s+(?:both\s+)?ha(?:ve|s)\s+(?:a\s+)?\d+(?:\.\d+)?%\s+equity",
        re.I,
    ),
}
_SHOULD = re.compile(r"\bshould\b", re.I)
_RIGHT = {"correct", "acceptable"}


def flag(text: str, verdict: str | None = None, chosen_is_best: bool | None = None) -> list[str]:
    found = [name for name, pattern in PATTERNS.items() if pattern.search(text)]
    if (verdict in _RIGHT or chosen_is_best) and _SHOULD.search(text):
        found.append("should_on_right")
    return found


def count(samples: list[dict]) -> dict:
    texts = flagged = 0
    totals: Counter = Counter()
    for x in samples:
        if not x.get("text"):
            continue
        texts += 1
        names = flag(x["text"], x.get("verdict"), x.get("chosen_is_best"))
        if names:
            flagged += 1
            totals.update(names)
    return {"texts": texts, "flagged_texts": flagged, "flags": dict(sorted(totals.items()))}
