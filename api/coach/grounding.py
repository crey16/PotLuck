"""Coach number grounding, verdict check and template fallback (issue #56).

A small model writes the coach explanation. Before any of it is shown or
cached, every number in it must be one of the decision's stored facts
(``DecisionFacts.numbers()``, see ``api/coach/facts.py``), and it must not
contradict the verdict. If the first reply fails, one retry runs with a new
seed. If that fails too, a deterministic template built only from the facts
is used. The template always grounds.

Decisions (from the #56 Plan):

D1. Pipeline. NFKC-normalise; map U+2212, U+2013 and U+2014 to ``-``,
    U+2044 to ``/`` and curly apostrophes (U+2018/U+2019) to ``'``. Then MASK the spans that hold digits but are not number
    claims (replaced by spaces, so offsets survive), then extract numbers
    from what is left. Masked, in order:
      1. board strings, 2+ cards with no separator: ``Kd7h2s``;
      2. cards: ``9s``, ``10h``, ``7♥``, ``9S``, ``9 of spades``;
      3. 169 notation with a letter rank: ``T9s``, ``AKo``, ``A5``;
      0. (first) this decision's own digit-only hand in its spellings:
         ``87s``, ``8-7s``, ``87 suited``, ``98o``, ``9-8o``, ``98 offsuit``.
         Only ``facts.hand_class``, never a bare ``87`` or another hand;
      4. pocket-pair digits ``22``-``99``: any pair after ``pocket`` /
         ``pair of``; this decision's hand (``facts.hand_class``) only when it
         is introduced as a hand (``with`` / ``holding`` / ``hands like``
         before it, a plural ``33s``, or at the start of a sentence). Never when a unit, a decimal
         point, ``equity``, ``outs`` or ``times`` follows. Only the hand
         token is exempt: in "equity with 22 is 22" the second 22 is checked
         (and fails); ``33%`` is checked; ``33`` on a flop decision fails;
      5. jargon and vocab: ``3-bet``, ``4bet``, ``3 of a kind``, ``two pair``,
         ``two-tone``, ``3-way``;
      6. single-digit position ordinals and list markers: ``1st``, ``3rd``,
         ``Option 2``, ``#3``, and a line-leading ``1.``. A percentile is a
         value, and ``54th`` / ``12th`` are checked (and fail);
      7. small counts: ``2 options``, ``3 cards`` (NOT ``outs``: an outs
         count is a derived claim and must fail);
      8. non-quantity number words (the D3 exempt list).
    No mask or exemption applies when a unit follows (``the one big
    blind`` is 1bb, ``only one percent`` is 1%, ``44 bb`` is checked).
    No mask ever takes part of a number: a span preceded by ``<digit>.`` or
    followed by ``.<digit>`` stays, so ``#11.8`` / ``option 3.65`` / ``2.5s``
    are checked whole, never as a leftover ``.8``.
D2. Number grammar. Digits with optional commas, decimals, ``.5`` and a sign;
    lookbehind ``(?<!\\d)(?<!\\d\\.)``. There is deliberately no letter
    lookbehind: ``B33`` and ``costs2bb`` are checked. Units, case-insensitive:
    ``%``, percent, per cent, pct -> pct; bb, bbs, big blind(s), big-blind(s),
    blind(s) -> bb; else none. Ranges
    (``40-50%``, ``40 to 50%``, ``between 42 and 58 percent``) yield both
    ends, and the second end's unit is copied to the first. ``a/b`` followed
    by pot -> pot_frac; a bare ``a/b`` has no unit (ratio, never a fact). Fraction words (half, a
    third, a quarter, two-thirds, three-quarters): + pot -> pot_frac; + the
    time -> pct ("half the time" is a frequency claim); ``half a big blind``
    -> 0.5 bb; ``a big blind``, ``a bb``, ``an extra big blind`` -> 1 bb.
    Vague quantities (``a few big blinds``) assert no number and pass. Signs are dropped (the UI shows losses as ``-0.15bb``).
D3. Number words. With a unit they are read as numbers and matched:
    ``two big blinds`` -> 2 bb, ``fifty-eight percent`` -> 58 pct. Any other
    number word is a unitless claim and FAILS: ``fifty-five``,
    ``three-to-one``, ``nine outs``, ``half your equity``, ``twice``,
    ``zero``. Words: zero-ninety, hundred, thousand, million, dozen, half,
    third, quarter, fourth, fifth, tenth (and plurals), twice, thrice,
    double, triple. Exempt (non-quantities, masked in D1): ``one of``;
    ``one/two pair``; ``three/four of a kind``; ``three-bet`` etc.;
    ``two-tone`` / ``three-way``; pronoun ``one`` after a determiner
    (``no one``, ``the one``, ``this one``, ``the better one``...);
    ``third/fourth/fifth street``; ``double/triple barrel``, ``double
    paired/suited/gutshot``; ``nine-high``; small counts ``two options`` /
    ``three cards`` (same nouns as D1.7). "a" is not a number word.
D4. Years and times are not exempt. ``2024`` fails and is retried.
D5. Matching is exact numeric equality (Decimal, so ``2bb`` == ``2.00bb``)
    with ``facts.numbers()``, which is exactly the set of numbers the prompt
    renders (precision amendment on #52: a best option's 0 loss reads
    "best", a loss rounding to 0 reads "almost nothing", a 0 to-call reads
    "nothing", preflop frequencies are never shown, so none of those are
    numbers). Typed by unit: pct text against equity and frequencies; bb
    text against pot, to-call, tolerance, amounts and losses; unitless text
    FAILS (a bare ``0`` would otherwise match Fold's 0% frequency and read
    as "costs 0"), with one exception: a decimal strictly between 0 and 1
    that equals the shown equity as a fraction AND has the word ``equity``
    within 40 characters (``your equity is 0.541``; ``costs 0.541`` fails;
    a frequency is not accepted this way, and ``0`` / ``0.0`` never is).
    pot_frac, ratio and number words never match: no bet-sizing
    percentage is ever stored. There is NO coarser
    rounding tolerance: if "0bb" could match any loss under 0.5bb, "folding
    costs 0bb" would pass for a real 0.35bb inaccuracy. More precision than
    stored also fails (``54.12%`` vs 54.1; ``54%`` vs 54.1). Precision is
    whatever ``facts.py`` stored (UI ``toFixed`` semantics: percentages 1
    dp, pot/to-call/amounts 1 dp, losses/tolerance 2 dp); this module never
    re-rounds.
D6. Amounts inside action labels are facts: ``Raise to 4.5bb`` grounds on
    ``amount_bb`` 4.5; ``Raise to 5bb`` fails.
D7. Verdict check, a keyword guard, not a judge (no NLP). Apostrophes are
    straight after D1. A term preceded, within three tokens of the same
    clause, by not/n't/no/never/nothing/hardly is skipped.
    Correct or acceptable: flag mistake, blunder, inaccura*, misplay, wrong
    (not ``wrong-way``), error, misstep, leak, "bad call" etc. Not flagged: "margin of
    error", "standard error", "a common/typical mistake"; and a
    counterfactual about a DIFFERENT action: the clause names a non-chosen
    action, does NOT name the chosen one, and has would/could/might
    ("Folding would have been a mistake" on a chosen Call; "Calling
    instead of folding would be a mistake" is flagged). "Calling would be a mistake" on a chosen Call is
    flagged.
    Inaccuracy or blunder: flag praise (correct, right, good, great, nice,
    fine, optimal, best, perfect, excellent, smart, solid, sound,
    reasonable, defensible, justified) of the player's action: "your fold was correct", "this is the best play",
    "you made the right decision", "you played it well", "well played",
    and with the CHOSEN action's word forms (``laydown`` counts as a fold):
    "Good fold", "Nice laydown", "Great job folding", "right to fold",
    "Folding (here) was (the) correct (play)". Also flag a denial: "not a mistake", "wasn't
    wrong", "no (real) mistake", "hardly a mistake", "not much of a
    mistake", "not a big mistake", "nothing wrong", and "not a blunder" / "not an
    inaccuracy" for that verdict ("not a blunder" on an inaccuracy is
    true and allowed). Naming another option as best ("Call was the best
    option" on a chosen Fold, "the best play was to call") is fine.
    Ungraded: flag both praise and negative lists.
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

D11. Option-cost attribution (#83, S1). Grounding was value-level only, so
    "You raised to 2.5bb, the solver's best option, costing 0.82bb" passed
    when 0.82bb is what Fold costs. A bb number in the text whose value is
    the cost (EV loss) of a shown non-chosen option, and of nothing else that
    is shown (pot, to-call, margin of error, an action amount, the chosen
    action's own loss), must sit in a sentence that names that option by one
    of its word forms (the D7 ``_FORMS``: "Fold", "folding", "laying it
    down"). Otherwise it is reported in ``misattributed`` and the text fails.
    Deliberately narrow, to keep false positives rare: values shared with
    another fact are never judged, any option with that cost may be named,
    and only the sentence is read (so "Fold was the other option. It would
    cost 0.82bb." is a known false positive: one retry, then the template).
    An option named only as the baseline of "more than" ("Call, costing
    0.91bb more than Fold") does not count as naming it. When the chosen
    action is best, "saves/saving 0.82bb" needs no option name (a best action
    saves exactly each other option's cost), but naming a different option
    ("saving 0.2bb compared with Call" when 0.2bb is Raise's cost) still fails.
    On the 2,581 distinct texts the eval had kept by #83 it flagged 46, and
    every one put a cost on the wrong option. It runs even with
    ``verdict_check=False``. The template never states another option's cost.

Known limit: grounding is otherwise value-level, not attribution-level.
"58% equity" passes when equity is 54% but Call's frequency is 58%, and a
cost that names the right option word but the wrong option of that kind
("Bet to 3.6bb" vs "Bet to 7.3bb") passes.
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

Unit = Literal["pct", "bb", "none", "pot_frac", "ratio", "word"]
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
    misattributed: list[str] = field(default_factory=list)


def _check_mode(mode: str) -> None:
    if mode not in MAX_SENTENCES:
        raise ValueError(f"unknown coach mode: {mode!r}")


# --------------------------------------------------------------------------
# D1: normalisation and masking
# --------------------------------------------------------------------------

_DASHES = str.maketrans(
    {
        "\u2212": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2044": "/",
        "\u2019": "'",
        "\u2018": "'",
    }
)


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_DASHES)


_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"
_RANK = r"(?:10|[2-9TJQKA])"
_UNIT_AHEAD = r"\s*(?:%|percent|per\s+cent|pct|bb|big[\s-]+blind|blind|\.\d)"
# An exempt span is never exempt when a unit follows it: "the one big
# blind" is 1bb, "only one percent" is 1%.
_UNIT_FOLLOWS = re.compile(
    r"[\s-]*(?:%|percent\b|per[\s-]+cent\b|pct\b|bbs?(?![a-z])|big[\s-]+blinds?\b|blinds?\b)",
    re.I,
)
_RANK_WORD = (
    r"(?:10|[2-9]|two|three|four|five|six|seven|eight|nine|ten|jack|queen|king|ace)"
)

_MASKS: list[re.Pattern[str]] = [
    re.compile(_B + rf"(?:{_RANK}[shdc]){{2,}}" + _E),
    re.compile(_B + rf"{_RANK}[shdc\u2660\u2665\u2666\u2663]" + _E),
    re.compile(_B + r"(?:10|[2-9])[SHDC]" + _E),
    re.compile(
        _B + _RANK_WORD + r"\s+of\s+(?:spades|hearts|diamonds|clubs)" + _E, re.I
    ),
    re.compile(_B + r"[2-5]-?bets?" + _E, re.I),
    re.compile(_B + r"[2-4]\s+pairs?" + _E, re.I),
    re.compile(_B + r"[34]\s+of\s+a\s+kind" + _E, re.I),
    re.compile(_B + r"\d-way" + _E, re.I),
    # Single-digit position ordinals only ("1st choice", "3rd to act"); a
    # percentile is a value, and "54th" / "12th" are checked as numbers.
    re.compile(
        _B + r"[1-9](?:st|nd|rd|th)" + _E + r"(?![\s-]*(?:percentile|%|percent))", re.I
    ),
    re.compile(_B + r"option\s+#?\d+" + _E, re.I),
    re.compile(r"#\d+" + _E),
    re.compile(r"^[ \t]*\d+[.)](?=\s)", re.M),
    re.compile(
        _B
        + r"[1-9](?=\s+(?:options?|actions?|choices?|cards?|streets?|players?)"
        + _E
        + ")",
        re.I,
    ),
]

# Number words that are not quantities (D3). Everything else that is a
# number word ("fifty-five", "three-to-one", "nine outs", "half", "twice")
# is a number claim and, having no unit, fails.
_WORD_EXEMPT: list[re.Pattern[str]] = [
    re.compile(r"\bone\s+of\b", re.I),  # "one of the solver's best options"
    re.compile(r"\b(?:one|two)[\s-]+pairs?\b", re.I),  # hand names
    re.compile(r"\b(?:three|four)\s+of\s+a\s+kind\b", re.I),
    re.compile(r"\b(?:two|three|four|five)[\s-]?bets?\b", re.I),  # "three-bet"
    re.compile(r"\b(?:two|three|four)[\s-](?:tone|way)\b", re.I),  # board / pot type
    re.compile(
        r"\b(?:no|the|this|that|which|each|every|any|another|other|right|wrong|best"
        r"|better|worse|only)\s+one\b",
        re.I,
    ),  # pronoun "one"
    re.compile(r"\b(?:third|fourth|fifth)\s+street\b", re.I),
    re.compile(
        r"\b(?:one|two|three|four|five)\s+(?=(?:options?|actions?|choices?|cards?|streets?"
        r"|players?)\b)",
        re.I,
    ),  # small counts, like "2 options" (not "nine outs")
    re.compile(r"\b(?:double|triple)[\s-]+(?:barrel\w*|paired|suited|gut\w*)\b", re.I),
    re.compile(
        r"\b(?:two|three|four|five|six|seven|eight|nine|ten)[\s-]+high\b", re.I
    ),  # "nine-high"
]

_HAND_169 = re.compile(_B + r"[2-9TJQKA]{2}[so]?" + _E)
_POCKET = re.compile(_B + r"([2-9])\1(s?)" + _E)
# Words that introduce a hand ("with 22", "holding 22", "pocket 22").
_POCKET_LEAD = re.compile(
    r"\b(?:pocket|pair\s+of|with|holding|hold|held|hands?\s+like)\s+$", re.I
)
_POCKET_VALUE_AHEAD = re.compile(
    r"\s*(?:equity|outs?|times?|percentile|ev|in\s+(?:the\s+pot|\d))\b", re.I
)
_SENTENCE_START = re.compile(r"(?:^|[.!?;:]\s+)[\"'(]?$")
_UNSUITED_HAND = re.compile(r"([2-9])([2-9])([so])")


def _value_follows(text: str, end: int) -> bool:
    return bool(
        _UNIT_AHEAD_RE.match(text, end)
        or _UNIT_FOLLOWS.match(text, end)
        or _POCKET_VALUE_AHEAD.match(text, end)
    )


def _mask_own_hand(text: str, hand: str | None) -> str:
    """Mask the decision's own digit-only hand (``87s``) in its spellings.

    ``87s``, ``8-7s``, ``87 suited``, ``98o``, ``9-8o``, ``98 offsuit``. Only
    ``facts.hand_class`` itself, never another hand and never a bare ``87``,
    and not when a unit or a value word follows. Pocket pairs are handled
    with the ``_POCKET`` rules.
    """
    m = _UNSUITED_HAND.fullmatch(hand or "")
    if m is None:
        return text
    hi, lo, suit = m.groups()
    word = r"suited" if suit == "s" else r"off(?:[\s-]?suit(?:ed)?)?"
    spelled = re.compile(_B + rf"{hi}-?{lo}(?:{suit}|\s+{word})" + _E, re.I)
    for found in spelled.finditer(text):
        if _value_follows(text, found.end()) or _inside_number(
            text, found.start(), found.end()
        ):
            continue
        text = _blank(text, found.start(), found.end())
    return text


_UNIT_AHEAD_RE = re.compile(_UNIT_AHEAD, re.I)
# A mask never takes part of a number: "#11.8" or "option 3.65" must not
# leave ".8" / ".65" behind, and "2.5s" is not the card "5s".
_NUM_BEFORE = re.compile(r"\d[.,]$")
_NUM_AFTER = re.compile(r"[.,]\d")


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _inside_number(text: str, start: int, end: int) -> bool:
    return bool(_NUM_BEFORE.search(text[:start]) or _NUM_AFTER.match(text, end))


def _mask(text: str, facts: DecisionFacts | None) -> str:
    """Blank out non-claim spans (D1); the result has the same length."""
    hand = facts.hand_class if facts is not None else None
    text = _mask_own_hand(text, hand)  # first: "8-7s" is not the card "7s"
    for pattern in _MASKS:
        for m in pattern.finditer(text):
            if _inside_number(text, m.start(), m.end()):
                continue
            if _UNIT_FOLLOWS.match(text, m.end()):
                continue
            text = _blank(text, m.start(), m.end())
    for pattern in _WORD_EXEMPT:
        for m in pattern.finditer(text):
            if not _UNIT_FOLLOWS.match(text, m.end()):
                text = _blank(text, m.start(), m.end())
    for m in _HAND_169.finditer(text):
        if re.search(r"[TJQKA]", m.group()) and not _inside_number(
            text, m.start(), m.end()
        ):
            text = _blank(text, m.start(), m.end())
    for m in _POCKET.finditer(text):
        token = m.group()
        lead = _POCKET_LEAD.search(text[: m.start()])
        always = lead and not lead.group().lower().startswith(
            ("with", "hold", "held", "hand")
        )
        is_hand = hand is not None and token.rstrip("s") == hand
        # Only the hand token itself is exempt: it must be introduced as a
        # hand ("with 22", "pocket 22", "22s", or a sentence starting "22
        # is..."), never a 22 that could be a value ("equity with 22 is 22").
        starts = _SENTENCE_START.search(text[: m.start()])
        if not (always or (is_hand and (lead or m.group(2) or starts))):
            continue
        if _value_follows(text, m.end()) or _inside_number(text, m.start(), m.end()):
            continue
        text = _blank(text, m.start(), m.end())
    return text


# --------------------------------------------------------------------------
# D2/D3: number grammar
# --------------------------------------------------------------------------

_NUM = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+"
_LB = r"(?<!\d)(?<!\d\.)"
_PCT_UNIT = r"%|percent\b|per\s+cent\b|pct\b"
_BB_UNIT = r"bbs?(?![a-z])|big[\s-]+blinds?\b|blinds?\b"
_ANY_UNIT = f"{_PCT_UNIT}|{_BB_UNIT}"
_UNIT = r"(?:\s*(?P<{0}>" + _ANY_UNIT.replace("{", "{{").replace("}", "}}") + "))?"
_POT = r"\s*(?:-\s*)?(?:of\s+the\s+)?pot\b"
_TIME = r"\s+(?:of\s+)?the\s+time\b"

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORD_VALUES = {w: i for i, w in enumerate(_ONES)} | {
    w: 20 + 10 * i for i, w in enumerate(_TENS)
}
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
_FRAC_WORD = r"\b(?P<fw>half|(?:a|one)\s+third|(?:a|one)\s+quarter|two[-\s]thirds|three[-\s]quarters)"

_RE_A_BB = re.compile(
    r"\b(?:an?|one)\s+(?:(?:extra|additional|full|whole|single|entire)\s+)?"
    r"(?:big[\s-]+blind|blind|bb)(?![a-z])",
    re.I,
)
_RE_HALF_BB = re.compile(r"\bhalf\s+a\s+(?:big[\s-]+blind|blind|bb)\b", re.I)
_RE_FRAC_WORD = re.compile(_FRAC_WORD + rf"(?:(?P<pot>{_POT})|(?P<time>{_TIME}))", re.I)
_RE_WORD_UNIT = re.compile(
    rf"\b(?P<w>{_WORD_NUM})\s*(?P<u>{_ANY_UNIT})",
    re.I,
)
_RE_SLASH = re.compile(rf"{_LB}(?P<a>\d+)\s*/\s*(?P<b>\d+)(?P<pot>{_POT})?", re.I)
_RE_RANGE = re.compile(
    rf"(?:\bbetween\s+)?{_LB}(?P<n1>{_NUM}){_UNIT.format('u1')}"
    rf"\s*(?:-|\bto\b|\band\b)\s*(?P<n2>{_NUM}){_UNIT.format('u2')}",
    re.I,
)
_RE_SINGLE = re.compile(rf"{_LB}(?P<n>{_NUM}){_UNIT.format('u')}", re.I)
# Any number word left after the unit-bearing forms are consumed (D3).
_BARE_WORDS = (
    _ONES
    + _TENS
    + "hundred hundreds thousand thousands million millions dozen dozens half halves "
    "third thirds quarter quarters fourth fourths fifth fifths tenth tenths "
    "twice thrice double triple".split()
)
_RE_BARE_WORD = re.compile(
    r"\b(?:" + "|".join(sorted(_BARE_WORDS, key=len, reverse=True)) + r")\b", re.I
)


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

    def take(
        m: re.Match[str], start: int, end: int, value: Decimal, unit: Unit
    ) -> None:
        found.append(Number(value=value, unit=unit, raw=text[start:end], start=start))

    work = text

    def consume(pattern: re.Pattern[str], handler) -> None:
        nonlocal work
        for m in list(pattern.finditer(work)):
            handler(m)
            work = _blank(work, m.start(), m.end())

    consume(_RE_HALF_BB, lambda m: take(m, m.start(), m.end(), Decimal("0.5"), "bb"))
    consume(_RE_A_BB, lambda m: take(m, m.start(), m.end(), Decimal(1), "bb"))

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
        lambda m: take(
            m, m.start(), m.end(), _word_value(m.group("w")), _unit_of(m.group("u"))
        ),
    )

    def slash(m: re.Match[str]) -> None:
        a, b = Decimal(m.group("a")), Decimal(m.group("b"))
        try:
            ratio = a / b
        except (InvalidOperation, ArithmeticError):
            ratio = Decimal(-1)  # never equal to a fact
        # A bare "3/4" has no unit, so it is never a fact (D5).
        take(m, m.start(), m.end(), ratio, "pot_frac" if m.group("pot") else "ratio")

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
        lambda m: take(
            m, m.start(), m.end(), _decimal(m.group("n")), _unit_of(m.group("u"))
        ),
    )
    consume(_RE_BARE_WORD, lambda m: take(m, m.start(), m.end(), Decimal(-1), "word"))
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
            dataclasses.replace(a, amount_bb=None, ev_loss_bb=None)
            for a in facts.actions
        ),
    )
    bb_only = dataclasses.replace(
        facts,
        equity_pct=None,
        actions=tuple(dataclasses.replace(a, freq_pct=None) for a in facts.actions),
    )
    return dec(pct_only.numbers()), dec(bb_only.numbers())


def _shown_equity(facts: DecisionFacts, pct: set[Decimal]) -> Decimal | None:
    if facts.equity_pct is None:
        return None
    equity = Decimal(repr(facts.equity_pct))
    return equity if equity in pct else None


def _matches(
    number: Number,
    pct: set[Decimal],
    bb: set[Decimal],
    equity: Decimal | None,
    text: str = "",
) -> bool:
    v = number.value
    if number.unit == "pct":
        return any(v == f for f in pct)
    if number.unit == "bb":
        return any(v == f for f in bb)
    if number.unit == "none":
        # A number without a unit is ambiguous ("costs 0" would match Fold's
        # 0% frequency), so it fails. One exception: a decimal strictly
        # between 0 and 1 that is the equity as a fraction ("0.541").
        # It must also sit next to the word "equity" ("Folding costs 0.541"
        # is not an equity claim).
        near = text[max(0, number.start - 40) : number.start + len(number.raw) + 40]
        return (
            equity is not None
            and 0 < v < 1
            and v * 100 == equity
            and re.search(r"\bequity\b", near, re.I) is not None
        )
    return False  # pot_frac, ratio, word: never a fact


# --------------------------------------------------------------------------
# D7: verdict check
# --------------------------------------------------------------------------

_NEGATIVE = re.compile(
    r"\b(?:mistakes?|blunders?|inaccura\w*|misplay\w*|missteps?|leak(?:s|y)?|wrong(?!-)|errors?"
    r"|bad\s+(?:play|call|fold|bet|raise|check|choice|decision)s?)\b",
    re.I,
)
# "margin of error", "standard error", "a common mistake is to ...".
_NEGATIVE_EXEMPT = re.compile(
    r"(?:margin\s+of|standard|common|typical|classic|frequent)\s+$", re.I
)
_ACTION_NOUN = r"(?:play|call|fold|bet|raise|check|choice|decision|action|move)"
_PRAISE = r"(?:correct|right|good|great|nice|fine|optimal|best|perfect|excellent|smart|solid|sound|reasonable|defensible|justified)"
_FILLER = r"(?:(?:the|a|an|really|clearly|definitely|actually|also|still|perfectly|absolutely|totally|quite|very|just)\s+)"
_POSITIVE = re.compile(
    rf"\b(?:your|this|that)\s+{_ACTION_NOUN}\s+(?:is|was|'s)\s+{_FILLER}{{0,2}}{_PRAISE}\b"
    r"|\byou\s+(?:played|did|got)\s+(?:(?:this|it|that)\s+)?(?:correctly|right|well|fine)\b"
    r"|\bwell\s+played\b"
    rf"|\byou\s+(?:made|chose|picked|found)\s+(?:the|a|an)\s+{_FILLER}?{_PRAISE}\s+(?:{_ACTION_NOUN}|option)\b"
    rf"|\b(?:this|that|it)\s+(?:is|was|'s)\s+(?:the|a|an)\s+{_FILLER}?{_PRAISE}\s+{_ACTION_NOUN}\b",
    re.I,
)
# Word forms of each action kind, used to find praise of the CHOSEN action
# ("Good fold.", "Folding was correct here.") and counterfactuals about a
# DIFFERENT action ("Folding would have been a mistake" on a chosen Call).
_FORMS = {
    "fold": r"fold(?:s|ing|ed)?|lay\s*downs?|lay(?:s|ing)?\s+(?:it\s+)?down|laid\s+(?:it\s+)?down",
    "call": r"call(?:s|ing|ed)?",
    "check": r"check(?:s|ing|ed)?",
    "bet": r"bet(?:s|ting)?",
    "raise": r"rais(?:e|es|ing|ed)",
    "all_in": r"all[\s-]?in|shov(?:e|es|ing|ed)|jam(?:s|ming|med)?",
}
_DENIAL = (
    r"(?:\bnot|\bnever|\bno|\bhardly|\bbarely|n't)\s+"
    r"(?:(?:a|an|really|actually|real|big|huge|major|serious|much\s+of\s+a|much)\s+){{0,2}}"
    r"(?:{terms})\b"
)
_NEGATORS = {"not", "no", "never", "nothing", "hardly"}
_CLAUSE_END = re.compile(r"[.!?;:,]")
_CONDITIONAL = re.compile(r"\b(?:would|could|might)\b|\w'd\b", re.I)


def _clause(prefix: str) -> str:
    """The part of ``prefix`` after the last clause break."""
    breaks = list(_CLAUSE_END.finditer(prefix))
    return prefix[breaks[-1].end() :] if breaks else prefix


def _negated(prefix: str, span: str = "") -> bool:
    tokens = re.findall(r"[a-z']+", _clause(prefix).lower())[-3:]
    tokens += re.findall(r"[a-z']+", span.lower())
    return any(t in _NEGATORS or t.endswith("n't") for t in tokens)


def _chosen_patterns(kind: str | None) -> list[re.Pattern[str]]:
    if kind not in _FORMS:
        return []
    forms = _FORMS[kind]
    return [
        re.compile(
            rf"\b{_PRAISE}\s+(?:(?:job|work)\s+)?(?:{forms})\b", re.I
        ),  # "Good fold."
        re.compile(rf"\b(?:right|correct|smart|wise)\s+to\s+(?:{forms})\b", re.I),
        re.compile(  # "Folding (here) was (the) correct (play)."
            rf"\b(?:{forms})\b(?:\s+[\w']+){{0,2}}?\s+(?:is|was|'s|seems|looks)\s+"
            rf"{_FILLER}{{0,2}}{_PRAISE}\b",
            re.I,
        ),
    ]


def _counterfactual(prefix: str, chosen_kind: str | None) -> bool:
    """'Folding would have been a mistake' on a chosen Call: about another action."""
    if chosen_kind not in _FORMS:
        return False
    clause = _clause(prefix)
    others = "|".join(f for k, f in _FORMS.items() if k != chosen_kind)
    # Naming the chosen action too ("Calling instead of folding would be a
    # mistake", "Raising or calling would be mistakes") is not a
    # counterfactual about another action.
    if re.search(rf"\b(?:{_FORMS[chosen_kind]})\b", clause, re.I):
        return False
    return bool(
        re.search(rf"\b(?:{others})\b", clause, re.I) and _CONDITIONAL.search(clause)
    )


def _contradictions(text: str, facts: DecisionFacts) -> list[str]:
    verdict = facts.verdict
    chosen = next((a for a in facts.actions if a.is_chosen), None)
    kind = chosen.kind if chosen is not None else None
    hits: list[re.Match[str]] = []
    if verdict in ("correct", "acceptable", "ungraded"):
        for m in _NEGATIVE.finditer(text):
            prefix = text[: m.start()]
            exemptable = m.group().lower().startswith(("error", "mistake"))
            if (exemptable and _NEGATIVE_EXEMPT.search(prefix)) or _negated(prefix):
                continue
            if _counterfactual(prefix, kind):
                continue
            hits.append(m)
    if verdict in ("inaccuracy", "blunder", "ungraded"):
        for pattern in [_POSITIVE, *_chosen_patterns(kind)]:
            for m in pattern.finditer(text):
                if not _negated(text[: m.start()], m.group()):
                    hits.append(m)
    if verdict in ("inaccuracy", "blunder"):
        own = "blunders?" if verdict == "blunder" else r"inaccura\w*"
        denial = re.compile(
            _DENIAL.format(terms=rf"mistakes?|errors?|misplay\w*|wrong|{own}")
            + r"|\bnothing\s+wrong\b",
            re.I,
        )
        hits += list(denial.finditer(text))
    # One report per span: "Your fold was correct" also contains the
    # chosen-action match "fold was correct".
    kept: list[re.Match[str]] = []
    for m in sorted(hits, key=lambda m: (m.start(), -m.end())):
        if not any(k.start() <= m.start() and m.end() <= k.end() for k in kept):
            kept.append(m)
    return [m.group() for m in kept]


# --------------------------------------------------------------------------
# D11: option-cost attribution
# --------------------------------------------------------------------------


def _owned_costs(facts: DecisionFacts) -> dict[Decimal, list[ActionFact]]:
    """bb values that are ONLY some shown non-chosen option's cost, with their options."""
    if not facts.ev_known:
        return {}
    shown = (
        facts.actions
        if facts.alternatives_complete
        else tuple(a for a in facts.actions if a.is_chosen)
    )
    other: set[Decimal] = set()
    owners: dict[Decimal, list[ActionFact]] = {}
    for value in (
        facts.pot_bb,
        None if facts.to_call_bb == 0 else facts.to_call_bb,
        facts.ev_tolerance_bb,
    ):
        if value is not None:
            other.add(Decimal(repr(value)))
    for action in shown:
        if action.amount_bb is not None:
            other.add(Decimal(repr(action.amount_bb)))
        loss = action.ev_loss_bb
        if loss is None or action.is_best or loss == 0:
            continue  # shown as "best" or "almost nothing", not a number
        if action.is_chosen:
            other.add(Decimal(repr(loss)))
        else:
            owners.setdefault(Decimal(repr(loss)), []).append(action)
    return {v: acts for v, acts in owners.items() if v not in other}


_SENTENCE_BREAK = re.compile(r"[.!?]+[\"')\]]*\s+")


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Sentence spans, the last one with or without its full stop."""
    spans, start = [], 0
    for brk in _SENTENCE_BREAK.finditer(text):
        spans.append((start, brk.start()))
        start = brk.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


# "costing 0.91bb more than Fold": the option named after "more than" is the
# baseline, not the one that costs, so it does not count as naming the owner.
# ("less than Fold" is the true way round and "compared with" can be either,
# so both count as naming it.)
_BASELINE = re.compile(
    r"\bmore\s+than\s+(?:the\s+)?[A-Za-z][\w-]*"
    r"(?:\s+(?:to|it\s+down|down)(?:\s+\d+(?:\.\d+)?\s*bb)?)?",
    re.I,
)


_SAVES = re.compile(r"\bsav(?:e|es|ed|ing)\b(?:\s+[\w']+){0,2}\s*$", re.I)


def _misattributed(normal: str, masked: str, facts: DecisionFacts) -> list[str]:
    owners = _owned_costs(facts)
    if not owners:
        return []
    chosen = next((a for a in facts.actions if a.is_chosen), None)
    chosen_best = chosen is not None and chosen.is_best
    others = "|".join(
        _FORMS[k] for k in {a.kind for a in facts.actions if not a.is_chosen}
        if k in _FORMS and (chosen is None or k != chosen.kind)
    )
    out: list[str] = []
    for start, end in _sentence_spans(normal):
        for number in _extract(masked[start:end]):
            acts = owners.get(number.value) if number.unit == "bb" else None
            if not acts:
                continue
            forms = "|".join(_FORMS[a.kind] for a in acts if a.kind in _FORMS)
            named = _BASELINE.sub(" ", normal[start:end])
            if forms and re.search(rf"\b(?:{forms})\b", named, re.I):
                continue
            # A best action saves exactly each other option's cost (v4's Why
            # line: "it saves 0.82bb compared with Fold"), so "saving 0.82bb"
            # is true, unless the sentence names a different option instead.
            if (
                chosen_best
                and _SAVES.search(normal[start : start + number.start])
                and not (others and re.search(rf"\b(?:{others})\b", named, re.I))
            ):
                continue
            out.append(number.raw)
    return out


# --------------------------------------------------------------------------
# check / clean
# --------------------------------------------------------------------------

_CHATML = re.compile(r"<\|im_(?:start|end)\|>")


def check(
    text: str, facts: DecisionFacts, *, verdict_check: bool = True
) -> GroundingResult:
    """Is every number in ``text`` a stored fact, on the right option, with no
    verdict contradiction?"""
    normal = _normalise(text)
    if not _CHATML.sub("", normal).strip():
        return GroundingResult(ok=False, unmatched=[], contradictions=[], empty=True)
    pct, bb = _fact_sets(facts)
    equity = _shown_equity(facts, pct)
    masked = _mask(normal, facts)
    unmatched = [
        n.raw
        for n in _extract(masked)
        if not _matches(n, pct, bb, equity, normal)
    ]
    contradictions = _contradictions(normal, facts) if verdict_check else []
    misattributed = _misattributed(normal, masked, facts)
    return GroundingResult(
        ok=not unmatched and not contradictions and not misattributed,
        unmatched=unmatched,
        contradictions=contradictions,
        misattributed=misattributed,
    )


_SENTENCE = re.compile(r"\S.*?[.!?]+[\"')\]]*(?=\s|$)")


def clean(text: str, mode: Mode) -> str:
    """The text that is checked, shown and cached (D8); ``""`` if unusable."""
    _check_mode(mode)
    chat = _CHATML.search(text)
    if chat:
        text = (
            text[: chat.start()] if text[: chat.start()].strip() else text[chat.end() :]
        )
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
        best = (
            "one of the solver's best options" if ties else "the solver's best option"
        )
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
        return (
            f"{label} {cost} against the best option{also}, so it counts as acceptable."
        )
    if facts.verdict in ("inaccuracy", "blunder"):
        after = (
            f", even after the solver's margin of error of {_g(tol)}bb"
            if tol is not None
            else ""
        )
        return (
            f"{label} {cost} against the best option{after}, so it is graded {phrase}."
        )
    return f"{label} {cost} against the best option."


def _situation(facts: DecisionFacts) -> str | None:
    pot, to_call, eq = facts.pot_bb, facts.to_call_bb, facts.equity_pct
    clauses: list[str] = []
    if pot is not None:
        clauses.append(f"the pot was {_g(pot)}bb")
    if to_call is not None:
        clauses.append(
            f"you had {_g(to_call)}bb to call" if to_call else "nobody had bet"
        )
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
                "misattributed": result.misattributed,
            },
        )
    return template_explanation(facts, mode), "template"
