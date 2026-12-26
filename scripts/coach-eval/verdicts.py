"""Does a coach text state its verdict? (#83, N1)

The instruction asks for the verdict in words ("...and that this was a
blunder"), but #81's test report found live texts that never said it. A
text is missing its verdict when no form of the verdict word appears.
"ungraded" has no word to look for. A proxy, like ``swaps.py``.
"""
from __future__ import annotations

import re

_WORDS = {
    "correct": re.compile(r"\bcorrect(?:ly)?\b", re.I),
    "acceptable": re.compile(r"\bacceptabl[ey]\b", re.I),
    "inaccuracy": re.compile(r"\binaccura(?:cy|cies|te|tely)\b", re.I),
    "blunder": re.compile(r"\bblunder(?:s|ed)?\b", re.I),
}


_BEST = re.compile(r"\bbest\b", re.I)


def missing(text: str | None, verdict: str, *, chosen_is_best: bool = False) -> bool:
    """True when ``text`` never states ``verdict``.

    On a best action graded correct, "the solver's best option" states it.
    """
    pattern = _WORDS.get(verdict)
    if not text or pattern is None or pattern.search(text):
        return False
    return not (verdict == "correct" and chosen_is_best and _BEST.search(text))


def count(samples: list[dict]) -> dict:
    """``{"texts", "missing_verdict"}`` over samples with ``text``, ``verdict`` (and ``chosen_is_best``)."""
    texts = [x for x in samples if x.get("text")]
    return {"texts": len(texts),
            "missing_verdict": sum(missing(x["text"], x["verdict"], chosen_is_best=bool(x.get("chosen_is_best")))
                                   for x in texts)}
