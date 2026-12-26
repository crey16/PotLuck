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


def missing(text: str | None, verdict: str) -> bool:
    pattern = _WORDS.get(verdict)
    return bool(text) and pattern is not None and not pattern.search(text)


def count(samples: list[dict]) -> dict:
    """``{"texts", "missing_verdict"}`` over samples with ``text`` and ``verdict``."""
    texts = [x for x in samples if x.get("text")]
    return {"texts": len(texts), "missing_verdict": sum(missing(x["text"], x["verdict"]) for x in texts)}
