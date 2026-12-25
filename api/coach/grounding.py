"""Coach number grounding, verdict check and template fallback (issue #56).

A small model writes the coach explanation. Before any of it is shown or
cached, every number in it must be one of the decision's stored facts
(``DecisionFacts.numbers()``, see ``api/coach/facts.py``), and it must not
contradict the verdict. If the first reply fails, one retry runs with a new
seed. If that fails too, a deterministic template built only from the facts
is used. The template always grounds.

Decisions (from the #56 Plan):

D1. Pipeline. NFKC-normalise; map U+2212, U+2013 and U+2014 to ``-`` and
    U+2044 to ``/``. Then MASK the spans that hold digits but are not number
    claims (replaced by spaces, so offsets survive), then extract numbers
    from what is left. Masked, in order:
      1. board strings, 2+ cards with no separator: ``Kd7h2s``;
      2. cards: ``9s``, ``10h``, ``7♥``, ``9S``, ``9 of spades``;
      3. 169 notation with a letter rank: ``T9s``, ``AKo``, ``A5``;
      4. pocket-pair digits ``22``-``99`` only when they ARE the hand (equal
         to ``facts.hand_class``, optional plural ``s``, or after ``pocket`` /
         ``pair of``) and are not followed by ``%``, percent, bb, big blind
         or a decimal point. ``33`` with hand 33 is masked; ``33%`` is not;
         ``33`` on a flop decision is checked (and fails);
      5. jargon and vocab: ``3-bet``, ``4bet``, ``3 of a kind``, ``two pair``,
         ``two-tone``, ``3-way``;
      6. ordinals and list markers: ``1st``, ``Option 2``, ``#3``, and a
         line-leading ``1.``;
      7. small counts: ``2 options``, ``3 cards`` (NOT ``outs``: an outs
         count is a derived claim and must fail).
D2. Number grammar. Digits with optional commas, decimals, ``.5`` and a sign;
    lookbehind ``(?<!\\d)(?<!\\d\\.)``. There is deliberately no letter
    lookbehind: ``B33`` and ``costs2bb`` are checked. Units: ``%``, percent,
    per cent, pct -> pct; bb, big blind(s) -> bb; else none. Ranges
    (``40-50%``, ``40 to 50%``, ``between 42 and 58 percent``) yield both
    ends, and the second end's unit is copied to the first. ``a/b`` followed
    by pot -> pot_frac; bare ``a/b`` -> pct 100*a/b. Fraction words (half, a
    third, a quarter, two-thirds, three-quarters): + pot -> pot_frac; + the
    time -> pct ("half the time" is a frequency claim); ``half a big blind``
    -> 0.5 bb. Signs are dropped (the UI shows losses as ``-0.15bb``).
D3. Number words are checked only when a unit follows: ``two big blinds`` ->
    2 bb, ``fifty-eight percent`` -> 58 pct. "two options" or "one of the
    best" are ignored.
D4. Years and times are not exempt. ``2024`` fails and is retried.
D5. Matching is exact numeric equality (Decimal, so ``2bb`` == ``2.00bb``)
    with ``facts.numbers()``, which is exactly the set of numbers the prompt
    renders (precision amendment on #52: a best option's 0 loss reads
    "best", a loss rounding to 0 reads "almost nothing", a 0 to-call reads
    "nothing", preflop frequencies are never shown, so none of those are
    numbers). Typed by unit: pct text against equity and frequencies; bb
    text against pot, to-call, tolerance, amounts and losses; unitless text
    against every fact, or, if 0 < v < 1, against ``v*100`` in the pct set
    (``0.541`` = 54.1% equity). pot_frac never
    matches: no bet-sizing percentage is ever stored. There is NO coarser
    rounding tolerance: if "0bb" could match any loss under 0.5bb, "folding
    costs 0bb" would pass for a real 0.35bb inaccuracy. More precision than
    stored also fails (``54.12%`` vs 54.1; ``54%`` vs 54.1). Precision is
    whatever ``facts.py`` stored (UI ``toFixed`` semantics: percentages 1
    dp, pot/to-call/amounts 1 dp, losses/tolerance 2 dp); this module never
    re-rounds.
D6. Amounts inside action labels are facts: ``Raise to 4.5bb`` grounds on
    ``amount_bb`` 4.5; ``Raise to 5bb`` fails.
D7. Verdict check, a narrow guard, not a judge. A term preceded within three
    tokens by not/n't/no/never/nothing/hardly is skipped. Correct or
    acceptable: flag mistake, blunder, inaccura*, misplay, wrong, error,
    "bad call" etc. (but not "margin of error" / "standard error").
    Inaccuracy or blunder: flag only praise of the player's action ("your
    fold was correct", "you played it well", "well played"); "Call was the
    best option" is fine. Ungraded: flag both lists.
D8. ``clean`` runs first: cut at any ChatML token, collapse whitespace, drop
    an incomplete trailing sentence, cap at ``MAX_SENTENCES[mode]``. A
    sentence ends at ``[.!?]`` followed by space or end, so ``4.5bb`` is not
    a boundary. No full sentence -> ``""`` -> failure. Grounding runs on the
    cleaned text, which is exactly what is shown and cached.
D9. ``ground``: at most two generate calls (attempt 0 -> "llm", attempt 1 ->
    "llm_retry"), then the template ("template"). ``generate_fn(attempt)``
    passes ``attempt`` into #55's ``generation_params`` so the retry seed
    differs. Engine errors PROPAGATE (first attempt and retry): results are
    cached per decision, so a swallowed outage would be cached as a
    template forever. Ungroundedness never raises.
D10. Template: deterministic, built only from stored facts, numbers
    formatted with ``facts.format_number`` like #55's renderer, raw legacy labels humanised
    the same way. Live is one sentence; review adds the situation (pot, to
    call, equity) and, when the solver's options are complete, the best
    option or, postflop, how often the solver plays the chosen action.
    Preflop never states a frequency (pure 0/100 best-response artifact).

Known limit: grounding is value-level, not attribution-level. "58% equity"
passes when equity is 54% but Call's frequency is 58%.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Callable, Literal

from api.coach.facts import ActionFact, DecisionFacts, format_number

__all__ = [
    "MAX_SENTENCES",
    "TEMPLATE_SENTENCES",
    "GroundingResult",
    "Number",
    "check",
    "clean",
    "extract_numbers",
    "ground",
    "template_explanation",
]

log = logging.getLogger(__name__)

Unit = Literal["pct", "bb", "none", "pot_frac"]
Source = Literal["llm", "llm_retry", "template"]
Mode = Literal["live", "review"]

MAX_SENTENCES = {"live": 2, "review": 4}
TEMPLATE_SENTENCES = {"live": 1, "review": 3}


@dataclass(frozen=True)
class Number:
    value: Decimal
    unit: Unit
    raw: str
    start: int


@dataclass(frozen=True)
class GroundingResult:
    ok: bool
    unmatched: list[str]
    contradictions: list[str] = field(default_factory=list)
    empty: bool = False


def _check_mode(mode: str) -> None:
    if mode not in MAX_SENTENCES:
        raise ValueError(f"unknown coach mode: {mode!r}")


# --------------------------------------------------------------------------
# D1: normalisation and masking
# --------------------------------------------------------------------------

_DASHES = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\u2044": "/"})


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_DASHES)


_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"
_RANK = r"(?:10|[2-9TJQKA])"
_UNIT_AHEAD = r"\s*(?:%|percent|per\s+cent|pct|bb|big\s+blind|\.\d)"
_RANK_WORD = r"(?:10|[2-9]|two|three|four|five|six|seven|eight|nine|ten|jack|queen|king|ace)"

_MASKS: list[re.Pattern[str]] = [
    re.compile(_B + rf"(?:{_RANK}[shdc]){{2,}}" + _E),
    re.compile(_B + rf"{_RANK}[shdc\u2660\u2665\u2666\u2663]" + _E),
    re.compile(_B + r"(?:10|[2-9])[SHDC]" + _E),
    re.compile(_B + _RANK_WORD + r"\s+of\s+(?:spades|hearts|diamonds|clubs)" + _E, re.I),
    re.compile(_B + r"[2-5]-?bets?" + _E, re.I),
    re.compile(_B + r"[2-4]\s+pairs?" + _E, re.I),
    re.compile(_B + r"[34]\s+of\s+a\s+kind" + _E, re.I),
    re.compile(_B + r"\d-way" + _E, re.I),
    re.compile(_B + r"\d+(?:st|nd|rd|th)" + _E, re.I),
    re.compile(_B + r"option\s+#?\d+" + _E, re.I),
    re.compile(r"#\d+" + _E),
    re.compile(r"^[ \t]*\d+[.)](?=\s)", re.M),
    re.compile(
        _B + r"[1-9](?=\s+(?:options?|actions?|choices?|cards?|streets?|players?)" + _E + ")",
        re.I,
    ),
]
_HAND_169 = re.compile(_B + r"[2-9TJQKA]{2}[so]?" + _E)
_POCKET = re.compile(_B + r"([2-9])\1s?" + _E)
_POCKET_LEAD = re.compile(r"(?:pocket|pair\s+of)\s+$", re.I)
_UNIT_AHEAD_RE = re.compile(_UNIT_AHEAD, re.I)


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _mask(text: str, facts: DecisionFacts | None) -> str:
    """Blank out non-claim digit spans (D1); the result has the same length."""
    for pattern in _MASKS:
        for m in pattern.finditer(text):
            text = _blank(text, m.start(), m.end())
    for m in _HAND_169.finditer(text):
        if re.search(r"[TJQKA]", m.group()):
            text = _blank(text, m.start(), m.end())
    hand = facts.hand_class if facts is not None else None
    for m in _POCKET.finditer(text):
        token = m.group()
        is_hand = hand is not None and token.rstrip("s") == hand
        if not (is_hand or _POCKET_LEAD.search(text[: m.start()])):
            continue
        if _UNIT_AHEAD_RE.match(text, m.end()):
            continue
        text = _blank(text, m.start(), m.end())
    return text


# --------------------------------------------------------------------------
# D2/D3: number grammar
# --------------------------------------------------------------------------

_NUM = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+"
_LB = r"(?<!\d)(?<!\d\.)"
_UNIT = r"(?:\s*(?P<{0}>%|percent\b|per\s+cent\b|pct\b|bb(?![a-z])|big\s+blinds?\b))?"
_POT = r"\s*(?:-\s*)?(?:of\s+the\s+)?pot\b"
_TIME = r"\s+(?:of\s+)?the\s+time\b"

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORD_VALUES = {w: i for i, w in enumerate(_ONES)} | {w: 20 + 10 * i for i, w in enumerate(_TENS)}
_WORD_NUM = r"(?:(?:one|a)\s+hundred|hundred|(?:{tens})(?:[-\s](?:{ones9}))?|(?:{ones}))".format(
    tens="|".join(_TENS),
    ones9="|".join(_ONES[1:10]),
    ones="|".join(sorted(_ONES, key=len, reverse=True)),
)

_FRACTION_WORDS = {
    "half": Decimal(1) / Decimal(2),
    "third": Decimal(1) / Decimal(3),
    "quarter": Decimal(1) / Decimal(4),
    "thirds": Decimal(2) / Decimal(3),
    "quarters": Decimal(3) / Decimal(4),
}
_FRAC_WORD = (
    r"\b(?P<fw>half|(?:a|one)\s+third|(?:a|one)\s+quarter|two[-\s]thirds|three[-\s]quarters)"
)

_RE_HALF_BB = re.compile(r"\bhalf\s+a\s+big\s+blind\b", re.I)
_RE_FRAC_WORD = re.compile(_FRAC_WORD + rf"(?:(?P<pot>{_POT})|(?P<time>{_TIME}))", re.I)
_RE_WORD_UNIT = re.compile(
    rf"\b(?P<w>{_WORD_NUM})\s*(?P<u>%|percent\b|per\s+cent\b|pct\b|bb(?![a-z])|big\s+blinds?\b)",
    re.I,
)
_RE_SLASH = re.compile(rf"{_LB}(?P<a>\d+)\s*/\s*(?P<b>\d+)(?P<pot>{_POT})?", re.I)
_RE_RANGE = re.compile(
    rf"(?:\bbetween\s+)?{_LB}(?P<n1>{_NUM}){_UNIT.format('u1')}"
    rf"\s*(?:-|\bto\b|\band\b)\s*(?P<n2>{_NUM}){_UNIT.format('u2')}",
    re.I,
)
_RE_SINGLE = re.compile(rf"{_LB}(?P<n>{_NUM}){_UNIT.format('u')}", re.I)


def _unit_of(suffix: str | None) -> Unit:
    if not suffix:
        return "none"
    return "bb" if suffix.lower().startswith(("b", "B")) else "pct"


def _decimal(digits: str) -> Decimal:
    return abs(Decimal(digits.replace(",", "").lstrip("+")))


def _word_value(words: str) -> Decimal:
    parts = re.split(r"[-\s]+", words.lower())
    if parts[-1] == "hundred":
        return Decimal(100)
    return Decimal(sum(_WORD_VALUES[p] for p in parts))


def _extract(text: str) -> list[Number]:
    found: list[Number] = []

    def take(m: re.Match[str], start: int, end: int, value: Decimal, unit: Unit) -> None:
        found.append(Number(value=value, unit=unit, raw=text[start:end], start=start))

    work = text

    def consume(pattern: re.Pattern[str], handler) -> None:
        nonlocal work
        for m in list(pattern.finditer(work)):
            handler(m)
            work = _blank(work, m.start(), m.end())

    consume(_RE_HALF_BB, lambda m: take(m, m.start(), m.end(), Decimal("0.5"), "bb"))

    def frac_word(m: re.Match[str]) -> None:
        key = m.group("fw").lower().split()[-1].split("-")[-1]
        value = _FRACTION_WORDS[key]
        if m.group("pot"):
            take(m, m.start(), m.end(), value, "pot_frac")
        else:
            take(m, m.start(), m.end(), value * 100, "pct")

    consume(_RE_FRAC_WORD, frac_word)
    consume(
        _RE_WORD_UNIT,
        lambda m: take(m, m.start(), m.end(), _word_value(m.group("w")), _unit_of(m.group("u"))),
    )

    def slash(m: re.Match[str]) -> None:
        a, b = Decimal(m.group("a")), Decimal(m.group("b"))
        try:
            ratio = a / b
        except (InvalidOperation, ArithmeticError):
            ratio = Decimal(-1)  # never equal to a fact
        if m.group("pot"):
            take(m, m.start(), m.end(), ratio, "pot_frac")
        else:
            take(m, m.start(), m.end(), ratio * 100, "pct")

    consume(_RE_SLASH, slash)

    def range_(m: re.Match[str]) -> None:
        u1, u2 = _unit_of(m.group("u1")), _unit_of(m.group("u2"))
        take(
            m,
            m.start("n1"),
            m.end("u1") if m.group("u1") else m.end("n1"),
            _decimal(m.group("n1")),
            u1 if u1 != "none" else u2,
        )
        take(m, m.start("n2"), m.end(), _decimal(m.group("n2")), u2)

    consume(_RE_RANGE, range_)
    consume(
        _RE_SINGLE,
        lambda m: take(m, m.start(), m.end(), _decimal(m.group("n")), _unit_of(m.group("u"))),
    )
    return sorted(found, key=lambda n: n.start)


def extract_numbers(text: str, facts: DecisionFacts | None = None) -> list[Number]:
    """Every number claim in ``text`` (after masking), in text order.

    Offsets and ``raw`` refer to the normalised text (D1).
    """
    normal = _normalise(text)
    return _extract(_mask(normal, facts))


# --------------------------------------------------------------------------
# D5: matching
# --------------------------------------------------------------------------


def _fact_sets(facts: DecisionFacts) -> tuple[set[Decimal], set[Decimal]]:
    """(pct facts, bb facts) as exact Decimals of the stored values.

    Both come from ``facts.numbers()`` itself, so its rules (which actions
    are shown, a best option's loss reads "best", a 0 to-call reads
    "nothing") stay defined in one place. The unit is recovered by asking
    ``numbers()`` again with the other unit's fields blanked out; a value is
    never typed by equality alone (Fold's 0% must not admit "0bb").
    """

    def dec(values: list[float]) -> set[Decimal]:
        return {Decimal(repr(v)) for v in values}

    pct_only = dataclasses.replace(
        facts,
        pot_bb=None,
        to_call_bb=None,
        ev_tolerance_bb=None,
        actions=tuple(
            dataclasses.replace(a, amount_bb=None, ev_loss_bb=None) for a in facts.actions
        ),
    )
    bb_only = dataclasses.replace(
        facts,
        equity_pct=None,
        actions=tuple(dataclasses.replace(a, freq_pct=None) for a in facts.actions),
    )
    return dec(pct_only.numbers()), dec(bb_only.numbers())


def _matches(number: Number, pct: set[Decimal], bb: set[Decimal]) -> bool:
    v = number.value
    if number.unit == "pct":
        return any(v == f for f in pct)
    if number.unit == "bb":
        return any(v == f for f in bb)
    if number.unit == "none":
        if any(v == f for f in pct | bb):
            return True
        return 0 < v < 1 and any(v * 100 == f for f in pct)
    return False  # pot_frac: no sizing fraction is ever a fact


# --------------------------------------------------------------------------
# D7: verdict check
# --------------------------------------------------------------------------

_NEGATIVE = re.compile(
    r"\b(?:mistakes?|blunders?|inaccura\w*|misplay\w*|wrong|errors?"
    r"|bad\s+(?:play|call|fold|bet|raise|check|choice|decision)s?)\b",
    re.I,
)
_ERROR_EXEMPT = re.compile(r"(?:margin\s+of|standard)\s+$", re.I)
_ACTION_NOUN = r"(?:play|call|fold|bet|raise|check|choice|decision|action|move)"
_POSITIVE = re.compile(
    rf"\b(?:your|this)\s+{_ACTION_NOUN}\s+(?:is|was)\s+(?:correct|right|good|fine|optimal|the\s+best)\b"
    r"|\byou\s+(?:played|did|got)\s+(?:(?:this|it|that)\s+)?(?:correctly|right|well)\b"
    r"|\bwell\s+played\b",
    re.I,
)
_NEGATORS = {"not", "no", "never", "nothing", "hardly"}


def _negated(prefix: str) -> bool:
    tokens = re.findall(r"[a-z']+", prefix.lower())[-3:]
    return any(t in _NEGATORS or t.endswith("n't") for t in tokens)


def _contradictions(text: str, verdict: str) -> list[str]:
    patterns = []
    if verdict in ("correct", "acceptable", "ungraded"):
        patterns.append(_NEGATIVE)
    if verdict in ("inaccuracy", "blunder", "ungraded"):
        patterns.append(_POSITIVE)
    hits: list[tuple[int, str]] = []
    for pattern in patterns:
        for m in pattern.finditer(text):
            prefix = text[: m.start()]
            if m.group().lower().startswith("error") and _ERROR_EXEMPT.search(prefix):
                continue
            if _negated(prefix):
                continue
            hits.append((m.start(), m.group()))
    return [hit for _, hit in sorted(hits)]


# --------------------------------------------------------------------------
# check / clean
# --------------------------------------------------------------------------

_CHATML = re.compile(r"<\|im_(?:start|end)\|>")


def check(text: str, facts: DecisionFacts, *, verdict_check: bool = True) -> GroundingResult:
    """Is every number in ``text`` a stored fact, with no verdict contradiction?"""
    normal = _normalise(text)
    if not _CHATML.sub("", normal).strip():
        return GroundingResult(ok=False, unmatched=[], contradictions=[], empty=True)
    pct, bb = _fact_sets(facts)
    unmatched = [n.raw for n in _extract(_mask(normal, facts)) if not _matches(n, pct, bb)]
    contradictions = _contradictions(normal, facts.verdict) if verdict_check else []
    return GroundingResult(
        ok=not unmatched and not contradictions,
        unmatched=unmatched,
        contradictions=contradictions,
    )


_SENTENCE = re.compile(r"\S.*?[.!?]+[\"')\]]*(?=\s|$)")


def clean(text: str, mode: Mode) -> str:
    """The text that is checked, shown and cached (D8); ``""`` if unusable."""
    _check_mode(mode)
    chat = _CHATML.search(text)
    if chat:
        text = text[: chat.start()] if text[: chat.start()].strip() else text[chat.end() :]
        text = _CHATML.split(text)[0]
    text = " ".join(text.split())
    sentences = [m.group() for m in _SENTENCE.finditer(text)]
    return " ".join(sentences[: MAX_SENTENCES[mode]])


# --------------------------------------------------------------------------
# D10: template
# --------------------------------------------------------------------------

_RAW_CODE = re.compile(r"[XFCcfr]|[BRA]\d+")
_KIND_WORDS = {
    "check": "Check",
    "fold": "Fold",
    "call": "Call",
    "bet": "Bet",
    "raise": "Raise",
    "all_in": "All In",
}
_VERDICT_PHRASE = {
    "correct": "correct",
    "acceptable": "acceptable",
    "inaccuracy": "an inaccuracy",
    "blunder": "a blunder",
}


def _g(value: float) -> str:
    return format_number(value)


def _display_label(action: ActionFact | None) -> str:
    """Same humanisation as #55's prompt: raw legacy codes become words."""
    if action is None:
        return "Your action"
    if not _RAW_CODE.fullmatch(action.label):
        return action.label
    word = _KIND_WORDS.get(action.kind, action.kind.replace("_", " ").title())
    if action.amount_bb is not None and action.kind in ("bet", "raise", "all_in"):
        return f"{word} to {_g(action.amount_bb)}bb"
    return word


def _first_sentence(facts: DecisionFacts, chosen: ActionFact | None) -> str:
    label = _display_label(chosen)
    phrase = _VERDICT_PHRASE.get(facts.verdict, facts.verdict)
    if not facts.ev_known:
        if facts.grading_source == "reference" and facts.verdict in _VERDICT_PHRASE:
            return f"{label} is graded {phrase} against reference ranges, which are approximations."
        return f"{label} was not graded by the solver, so there is no EV to compare it against."
    if chosen is None or chosen.ev_loss_bb is None:
        return f"{label} is graded {phrase}."
    if chosen.is_best:
        ties = sum(a.is_best for a in facts.actions) > 1
        best = "one of the solver's best options" if ties else "the solver's best option"
        if facts.verdict in ("correct", "acceptable"):
            return f"{label} was {best} here."
        return f"{label} was {best} here, but it is still graded {phrase}."

    loss, tol = chosen.ev_loss_bb, facts.ev_tolerance_bb
    cost = f"costs {_g(loss)}bb" if loss != 0 else "costs almost nothing"
    if facts.verdict == "correct":
        if tol is not None:
            margin = f"the solver's margin of error of {_g(tol)}bb"
            if loss <= tol:
                return f"{label} {cost} against the best option, inside {margin}, so it counts as correct."
            return f"{label} {cost} against the best option, close enough given {margin} to count as correct."
        only = "costs only" if loss != 0 else "costs"
        cost = cost.replace("costs", only, 1)
        return f"{label} {cost} against the best option, so it counts as correct."
    if facts.verdict == "acceptable":
        also = (
            f", and the solver also plays it {_g(chosen.freq_pct)}% of the time"
            if chosen.freq_pct is not None and facts.street != "preflop"
            else ""
        )
        return f"{label} {cost} against the best option{also}, so it counts as acceptable."
    if facts.verdict in ("inaccuracy", "blunder"):
        after = (
            f", even after the solver's margin of error of {_g(tol)}bb" if tol is not None else ""
        )
        return f"{label} {cost} against the best option{after}, so it is graded {phrase}."
    return f"{label} {cost} against the best option."


def _situation(facts: DecisionFacts) -> str | None:
    pot, to_call, eq = facts.pot_bb, facts.to_call_bb, facts.equity_pct
    clauses: list[str] = []
    if pot is not None:
        clauses.append(f"the pot was {_g(pot)}bb")
    if to_call is not None:
        clauses.append(f"you had {_g(to_call)}bb to call" if to_call else "nobody had bet")
    if eq is not None:
        if to_call:  # "you had 1.8bb to call and 54% equity"
            clauses[-1] += f" and {_g(eq)}% equity"
        else:
            clauses.append(f"you had {_g(eq)}% equity")
    if not clauses:
        return None
    if len(clauses) == 1:
        text = clauses[0]
    elif to_call and eq is not None:
        text = ", ".join(clauses)
    else:
        text = ", ".join(clauses[:-1]) + " and " + clauses[-1]
    return text[0].upper() + text[1:] + "."


def _comparison(facts: DecisionFacts, chosen: ActionFact | None) -> str | None:
    if not (facts.ev_known and facts.alternatives_complete):
        return None
    best = [a for a in facts.actions if a.is_best]
    if chosen is not None and chosen.is_best:
        if facts.street != "preflop" and chosen.freq_pct:
            return f"The solver plays it {_g(chosen.freq_pct)}% of the time here."
        return None
    if not best:
        return None
    names = [_display_label(a) for a in best]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    return f"The solver's best option was {joined}."


def template_explanation(facts: DecisionFacts, mode: Mode) -> str:
    """Deterministic fallback built only from stored facts; always grounds."""
    _check_mode(mode)
    chosen = next((a for a in facts.actions if a.is_chosen), None)
    sentences = [_first_sentence(facts, chosen)]
    if mode == "review":
        sentences += [s for s in (_situation(facts), _comparison(facts, chosen)) if s]
    return " ".join(sentences)


# --------------------------------------------------------------------------
# D9: ground
# --------------------------------------------------------------------------


def ground(
    generate_fn: Callable[[int], str], facts: DecisionFacts, mode: Mode
) -> tuple[str, Source]:
    """Generate, check, retry once, else fall back to the template.

    ``generate_fn(attempt)`` must vary its seed by ``attempt``. Its exceptions
    (engine down or failing) propagate so nothing is cached; an ungrounded
    reply never raises.
    """
    _check_mode(mode)
    attempts: tuple[tuple[int, Source], ...] = ((0, "llm"), (1, "llm_retry"))
    for attempt, source in attempts:
        text = clean(generate_fn(attempt), mode)
        result = check(text, facts)
        if result.ok:
            return text, source
        log.info(
            "coach grounding failed",
            extra={
                "decision_id": facts.decision_id,
                "attempt": attempt,
                "unmatched": result.unmatched,
                "contradictions": result.contradictions,
            },
        )
    return template_explanation(facts, mode), "template"
