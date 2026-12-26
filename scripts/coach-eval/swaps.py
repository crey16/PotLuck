"""Action-swap detector (#81, widened in #83): the text says the player did something else.

#78's rubric found that the main faithfulness error was a swapped action:
"You checked the board" when the player bet. This counts it automatically.
A claim about the player's action is any of:

* "you (have|'ve|just) <past>" and "you chose/decided to <action>";
* present tense "you <action>" ("You check here"), unless a condition
  introduces it ("if you check", "when you fold") or it is the object of
  make/let/allow/force ("doesn't make you fold");
* "your <action>" ("Your check was a blunder");
* "the player (has) <past>";
* a gerund subject judged with a negative verdict ("Checking was a blunder",
  "Folding here was an inaccuracy"). Praise ("Calling was correct") and
  "Checking was the best option" are left out: they can describe the best
  option, which is not a claim about the player's action.

A claim whose action differs from the chosen label's is a swap.
"you could have checked" and "Checking would have been ..." are not claims.
It is a proxy; the blind rubric's F score stays the judge.

``kind_of`` reads the first action word anywhere in a label ("Min-raise to
2bb" -> raise, "Shove" -> all in) and legacy raw codes ("B33"). A label it
still cannot read is counted as ``unclassified`` by ``count`` instead of
silently passing as "no swap".
"""
from __future__ import annotations

import re

_STEMS = {
    "check": "check", "bet": "bet", "fold": "fold", "call": "call", "rais": "raise",
}
_PAST = r"checked|bet|folded|called|raised|went all[- ]in"
_BASE = r"check|bet|fold|call|raise|go all[- ]in"
_PRESENT = r"checks?|bets?|folds?|calls?|raises?|goes all[- ]in|go all[- ]in"
_NOUN = r"check|bet|fold|call|raise|all[- ]in|shove|jam"
_GERUND = r"checking|betting|folding|calling|raising|going all[- ]in|shoving|jamming"
_CONDITION = re.compile(
    r"\b(?:if|when|whenever|unless|whether|once|before|after"
    r"|make|makes|made|making|let|lets|letting|allow|allows|force|forces|forced)\s+$",
    re.I,
)

_CLAIMS = (
    re.compile(rf"\byou(?:'ve\s+|\s+have\s+|\s+just\s+|\s+)(?P<a>{_PAST})\b", re.I),
    re.compile(rf"\byou\s+(?:chose|decided)\s+to\s+(?P<a>{_BASE})\b", re.I),
    re.compile(rf"\bthe\s+player\s+(?:has\s+|just\s+)?(?P<a>{_PAST})\b", re.I),
    re.compile(rf"\byour\s+(?P<a>{_NOUN})\b", re.I),
    re.compile(
        rf"(?:^|[.!?]\s+)(?P<a>{_GERUND})\b(?:\s+[\w']+){{0,3}}?\s+(?:was|is)\s+"
        r"(?:a|an)\s+(?:\w+\s+)?(?:blunder|inaccuracy|mistake|error)\b",
        re.I,
    ),
)
_PRESENT_CLAIM = re.compile(rf"\byou\s+(?P<a>{_PRESENT})\b", re.I)

_RAW_CODE = re.compile(r"(?P<c>[XFCcfr]|[BRA])\d*")
_RAW_KINDS = {"x": "check", "f": "fold", "c": "call", "b": "bet", "r": "raise", "a": "all_in"}
_LABEL_WORD = re.compile(
    r"\b(?:min-?)?(check|bet|fold|call|raise|all[- ]?in|shove|jam)", re.I
)


def _kind(word: str) -> str:
    w = word.lower().replace("'", "")
    if w.startswith(("went", "go", "all", "shov", "jam")):
        return "all_in"
    for stem, kind in _STEMS.items():
        if w.startswith(stem):
            return kind
    raise ValueError(word)


def kind_of(label: str) -> str | None:
    """The action kind of a label ("Raise to 15bb" -> "raise", "B33" -> "bet")."""
    label = label.strip()
    if not label:
        return None
    raw = _RAW_CODE.fullmatch(label)
    if raw:
        return _RAW_KINDS[raw.group("c").lower()]
    match = _LABEL_WORD.search(label)
    return _kind(match.group(1)) if match else None


def _claimed(text: str) -> list[str]:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    found: list[tuple[int, str]] = []
    for pattern in _CLAIMS:
        for match in pattern.finditer(text):
            found.append((match.start("a"), _kind(match.group("a"))))
    for match in _PRESENT_CLAIM.finditer(text):
        if not _CONDITION.search(text[: match.start()]):
            found.append((match.start("a"), _kind(match.group("a"))))
    return [kind for _, kind in sorted(found)]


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
    """``{"texts", "swapped_texts", "unclassified"}`` over samples with ``text`` and ``chosen_label``.

    ``unclassified`` counts texts whose chosen label has no readable action:
    they cannot be checked, so they are reported, not counted as clean.
    """
    texts = swapped_texts = unclassified = 0
    for x in samples:
        if not x.get("text"):
            continue
        texts += 1
        if kind_of(x["chosen_label"]) is None:
            unclassified += 1
        elif swapped(x["text"], x["chosen_label"]):
            swapped_texts += 1
    return {"texts": texts, "swapped_texts": swapped_texts, "unclassified": unclassified}
