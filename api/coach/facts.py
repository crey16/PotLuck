"""The coach's fact contract: what one graded decision is allowed to say.

``DecisionFacts`` is the only thing the coach prompt (``api/coach/prompt.py``)
and the grounding check (#56) ever see. It is built once, from stored rows, by
``facts_from_rows`` and is immutable afterwards. The contract is the one in
epic #52 as amended on 2026-12-25 (the "Fact contract amendments" comment).

Where the numbers come from (``api/play_solver.py`` at ``3443bb4``):

* ``_postflop_grade`` (lines 522-598) writes ``action_context`` with
  ``pot_bb`` (577), ``to_call_bb`` (578) and ``equity`` (582). ``pot_bb`` is
  ``(solve.pot + tb[0] + tb[1]) / 10``: it ALREADY is the pot after villain's
  bet, which is the project's one betting convention (CLAUDE.md, poker-math
  rule 1), so it is copied with no adjustment. ``equity`` is a 0-1 fraction
  (u8 / 255), hero's equity against the bot's range; it is shown as a percent.
  Both pot values are whole chips / 10, so one decimal place is lossless.
* ``_postflop_grade`` losses are ``steps * 0.05`` bb, so they are exact
  multiples of 0.05. That is why EV loss is rounded to TWO decimals: at one
  decimal every other loss would land on a rounding half (0.15, 0.25 ...).
* ``_preflop_grade`` (lines 427-519) stores no pot, to-call or equity, but
  does store ``ev_standard_error_bb`` (495). The preflop verdict
  (``preflop_verdict``, 401-424) grades ``max(0, loss - SE)``, so a loss that
  is shown without its tolerance would contradict a "correct" verdict
  (BTN 33 Fold: loss 0.367, SE 0.314, graded correct). The SE is carried as
  ``ev_tolerance_bb``.

Rules this module enforces:

* **Unknown is never zero.** A missing or non-numeric value is ``None``. A
  context number counts only if it is an int/float, is not a bool, and is
  finite (mirrors ``contextNumber`` in ``lib/play/review.ts``).
* **Nothing is derived.** No preflop pot ("obviously 4bb"), no to-call, no
  equity, no absolute EV. If it was not stored, it is ``None``.
* **EV is citable only when graded by the solver** (``ev_known``):
  ``grading_source == "solver"`` and ``verdict != "ungraded"``. Otherwise
  every ``freq_pct``, ``ev_loss_bb`` and ``ev_tolerance_bb`` is ``None``, even
  though legacy postflop rows store a frequency and loss: those came from an
  unverified client payload (migration 0004).
* **"Best" follows the UI** (``lib/play/review.ts`` ``buildActions``): the
  lowest loss wins, ties are all best, and if ``alternatives_complete`` is
  false nothing is best. It is decided on the raw values, before rounding.
* **Numbers match the review UI exactly.** The player reads the coach next to
  the UI's table, so every value is rounded the way the UI renders it
  (amended precision, issue #52):

  - EV loss and tolerance: 2 dp, like ``formatEvLossBb`` (``toFixed(2)``,
    ``lib/play/history.ts``) and ``HandSummary``'s ``bbText``.
  - Pot, to-call and bet amounts: 1 dp, like ``bbText(v, 1)``.
  - Frequency and equity: 1 dp of a percent, like ``formatFrequency``
    (``Math.round(pct * 10) / 10``). The UI never shows equity; it uses the
    same percent rule so there is only one.

  JS ``toFixed`` rounds the EXACT binary value of the double, ties away from
  zero, so ``0.205`` (really 0.20499...) gives 0.20 and ``0.125`` (an exact
  tie) gives 0.13. ``Decimal(float)`` + ``ROUND_HALF_UP`` reproduces that;
  ``round()``, ``f"{x:.2f}"`` (half-even on ties) and ``Decimal(repr(x))``
  (rounds the decimal text, not the double) each get some values wrong.
  ``api/test_coach_prompt.py`` checks these helpers against strings produced
  by the real TypeScript formatters. Use the helpers; never ``round()``.
* **``numbers()`` is exactly the set of numbers the prompt shows**, so a model
  cannot cite a hidden value and pass grounding. Preflop frequencies (a best
  response's 100/0 artifact) are not facts at all, and neither is the amount
  of a non-sizing action (the BB preflop ``Call`` stores 1.5 but is labelled
  just "Call").

For #56 (grounding): import ``DecisionFacts``, ``round_pct``, ``round_bb1``,
``round_bb2`` and ``format_number`` from here and do not re-implement
rounding. Note that the
prompt also contains digits that are not facts: card tokens (``Kd 7h 2s``),
169-class hand notation (``33``, ``T9s``; ``22``-``99`` look like numbers) and
the amount inside an action label (``Raise to 4.5bb``), which IS a fact
(``amount_bb``) and so is in ``numbers()``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable, Mapping

__all__ = [
    "ActionFact",
    "DecisionFacts",
    "facts_from_rows",
    "format_number",
    "round_bb1",
    "round_bb2",
    "round_pct",
]

_TENTH = Decimal("0.1")
_HUNDREDTH = Decimal("0.01")

# Only these kinds carry their size in the label ("Raise to 4.5bb").
_SIZING_KINDS = frozenset({"bet", "raise", "all_in"})


def _to_fixed(value: float, step: Decimal) -> float:
    """JS ``Number(value.toFixed(n))``: round the exact double, ties away from 0."""
    return float(Decimal(float(value)).quantize(step, rounding=ROUND_HALF_UP))


def _js_math_round(value: float) -> float:
    """JS ``Math.round``: nearest integer, exact halves toward +infinity."""
    floor = math.floor(value)
    return float(floor + 1 if value - floor >= 0.5 else floor)


def round_pct(value: float) -> float:
    """Round a percentage (0-100, NOT a fraction) to 1 decimal, as the UI does.

    Reproduces ``formatFrequency`` in ``lib/play/history.ts``:
    ``Math.round(pct * 10) / 10``, on the same doubles. Pass ``fraction * 100``
    computed as a float, exactly as the UI does. ``round_pct(54.1176) == 54.1``,
    ``round_pct(31.45) == 31.5``. Returns a float.
    """
    return _js_math_round(float(value) * 10) / 10


def round_bb1(value: float) -> float:
    """Round big blinds to 1 decimal, as ``toFixed(1)`` does: pot, to-call, amounts.

    ``round_bb1(0.25) == 0.3`` (exact binary tie), ``round_bb1(0.15) == 0.1``
    (0.15 is 0.1499... in binary). Returns a float.
    """
    return _to_fixed(value, _TENTH)


def round_bb2(value: float) -> float:
    """Round big blinds to 2 decimals, as ``toFixed(2)`` does: EV loss, tolerance.

    ``round_bb2(0.205) == 0.2``, ``round_bb2(0.125) == 0.13``,
    ``round_bb2(0.367) == 0.37``. Returns a float.
    """
    return _to_fixed(value, _HUNDREDTH)


def format_number(value: float) -> str:
    """How a rounded fact is written: JS ``String(Number(...))``.

    Integers lose their ".0" (``2.0`` -> ``"2"``), everything else is the
    shortest round-trip form (``0.15`` -> ``"0.15"``, ``54.1`` -> ``"54.1"``),
    which is what the UI's ``Number(v.toFixed(n))`` displays.
    """
    value = float(value)
    if value.is_integer():
        return str(int(value))
    return repr(value)


@dataclass(frozen=True)
class ActionFact:
    """One option at the decision, as stored in ``play_decision_actions``.

    ``amount_bb`` is 1 dp and only set for bet/raise/all-in. ``freq_pct``
    (1 dp of a percent; postflop only) and ``ev_loss_bb`` (2 dp) are ``None``
    unless the decision's EV is known; ``None`` means unknown, never zero. ``label`` is as stored (legacy rows hold raw codes like
    ``B33``; the prompt humanises those).
    """

    label: str
    kind: str
    amount_bb: float | None
    freq_pct: float | None
    ev_loss_bb: float | None
    is_chosen: bool
    is_best: bool


@dataclass(frozen=True)
class DecisionFacts:
    """Everything the coach may say about one graded decision.

    All numbers are already rounded the way the review UI shows them (see
    module docstring). ``pot_bb``, ``to_call_bb`` and ``equity_pct`` (1 dp of
    a percent) are postflop-only and never derived.
    ``ev_tolerance_bb`` is the preflop solve's standard error (2 dp), present
    only when ``ev_known``.
    """

    decision_id: str
    street: str
    board: tuple[str, ...]
    hand_class: str | None
    board_texture: str | None
    position: str
    pot_bb: float | None
    to_call_bb: float | None
    equity_pct: float | None
    ev_tolerance_bb: float | None
    verdict: str
    grading_source: str
    alternatives_complete: bool
    actions: tuple[ActionFact, ...]

    @property
    def ev_known(self) -> bool:
        """True only for a real solver grade; then EV and frequency are citable."""
        return _ev_known(self.grading_source, self.verdict)

    def numbers(self) -> list[float]:
        """Exactly the numbers ``build_messages`` renders, already rounded.

        In order: pot, to-call (unless 0, which reads "nothing"), equity,
        tolerance, then for each shown action its amount, frequency and loss.
        Every action is shown when ``alternatives_complete``, otherwise only
        the chosen one. A best option's loss is shown as "best" and a loss
        that rounds to 0 as "almost nothing", so neither is a number.
        ``None`` values are skipped. This is the set #56's grounding accepts;
        ``api/test_coach_prompt.py`` asserts it equals the rendered set.
        """
        values: list[float | None] = [
            self.pot_bb,
            None if self.to_call_bb == 0 else self.to_call_bb,
            self.equity_pct,
            self.ev_tolerance_bb,
        ]
        shown = (
            self.actions
            if self.alternatives_complete
            else tuple(action for action in self.actions if action.is_chosen)
        )
        for action in shown:
            loss = action.ev_loss_bb
            if action.is_best or loss == 0:
                loss = None
            values.extend((action.amount_bb, action.freq_pct, loss))
        return [value for value in values if value is not None]


def _ev_known(grading_source: str, verdict: str) -> bool:
    return grading_source == "solver" and verdict != "ungraded"


def _number(value: Any) -> float | None:
    """A finite int/float/Decimal as float; anything else (bool, str, NaN) -> None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _rounded(value: Any, rounder) -> float | None:
    number = _number(value)
    return None if number is None else rounder(number)


def _fraction_to_pct(value: Any) -> float | None:
    number = _number(value)
    # Scale as a float, exactly like formatFrequency's ``value * 100``.
    return None if number is None else round_pct(number * 100)


def _context(row: Mapping[str, Any]) -> Mapping[str, Any]:
    context = row.get("action_context")
    if isinstance(context, str):
        context = json.loads(context)
    return context if isinstance(context, Mapping) else {}


def _best_flags(
    raw_losses: list[float | None],
    raw_freqs: list[float | None],
    eligible: bool,
) -> list[bool]:
    if eligible:
        losses = [value for value in raw_losses if value is not None]
        if losses:
            lowest = min(losses)
            return [value is not None and value == lowest for value in raw_losses]
        freqs = [value for value in raw_freqs if value is not None]
        if freqs:
            highest = max(freqs)
            return [value is not None and value == highest for value in raw_freqs]
    return [False] * len(raw_losses)


def facts_from_rows(
    decision_row: Mapping[str, Any],
    action_rows: Iterable[Mapping[str, Any]] | None = None,
) -> DecisionFacts:
    """Build ``DecisionFacts`` from stored rows. Pure: no DB, no I/O.

    ``decision_row`` is a ``play_decisions`` row as ``to_jsonb`` returns it
    (``api/play.py`` ``_fetch_decision_review``), or a ``grade_decision()``
    dict plus ``id`` and ``position``. ``action_rows`` are the matching
    ``play_decision_actions`` rows in any order; if omitted,
    ``decision_row["actions"]`` is used. ``Decimal``/``UUID`` values are
    coerced and a JSON-string ``action_context`` is parsed. A missing required
    key raises ``KeyError``.
    """
    if action_rows is None:
        action_rows = decision_row["actions"]

    verdict = str(decision_row["verdict"])
    grading_source = str(decision_row["grading_source"])
    alternatives_complete = bool(decision_row["alternatives_complete"])
    ev_known = _ev_known(grading_source, verdict)
    context = _context(decision_row)

    street = str(decision_row["street"])
    preflop = street == "preflop"
    rows = sorted(action_rows, key=lambda action: int(action["ordinal"]))
    raw_losses = [_number(row.get("ev_loss_bb")) if ev_known else None for row in rows]
    raw_freqs = [_number(row.get("frequency")) if ev_known else None for row in rows]
    best = _best_flags(raw_losses, raw_freqs, ev_known and alternatives_complete)
    if preflop:
        # A best response's 100/0 split is not a mix (_preflop_grade line
        # 470); it decides nothing above (losses do) and is never shown.
        raw_freqs = [None] * len(rows)

    actions = tuple(
        ActionFact(
            label=str(row["action_label"]),
            kind=str(row["action_kind"]),
            amount_bb=(
                _rounded(row.get("amount_bb"), round_bb1)
                if str(row["action_kind"]) in _SIZING_KINDS
                else None
            ),
            freq_pct=_fraction_to_pct(freq),
            ev_loss_bb=None if loss is None else round_bb2(loss),
            is_chosen=bool(row["is_chosen"]),
            is_best=is_best,
        )
        for row, freq, loss, is_best in zip(rows, raw_freqs, raw_losses, best, strict=True)
    )

    hand_class = decision_row.get("hand_class")
    board_texture = decision_row.get("board_texture")
    return DecisionFacts(
        decision_id=str(decision_row["id"]),
        street=street,
        board=tuple(str(card) for card in (decision_row["board_cards"] or ())),
        hand_class=None if hand_class is None else str(hand_class),
        board_texture=None if board_texture is None else str(board_texture),
        position=str(decision_row["position"]),
        # Postflop only, whatever the stored context holds (amendment 1).
        pot_bb=None if preflop else _rounded(context.get("pot_bb"), round_bb1),
        to_call_bb=None if preflop else _rounded(context.get("to_call_bb"), round_bb1),
        equity_pct=None if preflop else _fraction_to_pct(context.get("equity")),
        ev_tolerance_bb=(
            _rounded(context.get("ev_standard_error_bb"), round_bb2) if ev_known else None
        ),
        verdict=verdict,
        grading_source=grading_source,
        alternatives_complete=alternatives_complete,
        actions=actions,
    )
