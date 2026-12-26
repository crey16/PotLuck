"""The coach's prompt: one fixed system message plus a facts-only user message.

Pure functions over ``DecisionFacts`` (``api/coach/facts.py``): no HTTP, no
DB, no environment reads.

Why it is shaped this way:

* **One byte-identical system prompt for every request and both modes.** The
  inference engine's prefix cache matches token by token on the longest
  shared start (engine ``docs/prefix-cache.md``), so a shared first message
  is computed once and reused. Everything that varies (the facts, the length
  rule for live vs review) goes in the user message. ``SYSTEM_PROMPT`` is
  ASCII, has no placeholders and no trailing newline.
* **Every number in the user message is a fact, and every fact is shown.**
  Values are rounded by ``facts.py`` exactly as the review UI rounds them and
  written with ``facts.format_number`` (``2.0`` -> ``2``, ``0.15`` stays),
  matching the UI's ``Number(v.toFixed(n))``; the only difference from the
  history table is that it pads losses to "0.20bb" where we write "0.2bb".
  The set of numbers rendered equals ``DecisionFacts.numbers()`` (tested). Sentence counts in the length
  rule are words, so the model never sees a stray digit. The only other
  digits are card tokens, hand notation and the amount inside an action label
  (which is ``amount_bb``); #56 must treat those as described in ``facts.py``.
* **The verdict is explained, never re-derived.** The ``Why:`` line is a
  fixed sentence chosen from the facts. Preflop grades are
  ``max(0, loss - SE)`` (``play_solver.preflop_verdict``), so a preflop loss is
  always shown next to its margin of error; postflop "correct" allows up to
  0.1bb of loss (``postflop_verdict``), so "correct" is not "best".
* **Unknown EV is not zero.** When ``facts.ev_known`` is false the message
  says so and never shows a frequency, a loss, or which option is best, and
  the final instruction forbids naming any other option (v2, #78).
* **No preflop frequencies.** The preflop solve is a best response, so its
  100/0 split is an artifact, not a mix (``_preflop_grade`` line 470).
* **On the turn and river "monotone" means three or more of a suit**
  (``play_solver.board_texture``), so it is rendered as "flush possible".

``PROMPT_VERSION`` uses the ``grading_version`` scheme. Bump it on ANY change
to ``SYSTEM_PROMPT``, the user-message format or ``generation_params``; #57
stores it with each explanation so stale cached text can be told apart.

Notes for #56/#58: ``generation_params`` returns exactly the keyword
arguments of #54's ``EngineClient.generate`` (the engine rejects unknown
fields with a 400). A grounding retry must pass ``attempt=1`` (and so on):
with temperature > 0 the same seed reproduces the failed text. On
``finish_reason == "length"`` trim to the last full sentence; treat empty
output as a grounding failure.
"""

from __future__ import annotations

import re
from typing import Any

from api.coach.facts import ActionFact, DecisionFacts, format_number

__all__ = [
    "PROMPT_VERSION",
    "SYSTEM_PROMPT",
    "build_messages",
    "generation_params",
]

PROMPT_VERSION = "coach-prompt:v4"

SYSTEM_PROMPT = (
    "You are the coach in PotLuck, a poker training app. You explain one graded "
    "decision from the player's heads-up practice hand (the player and one "
    "opponent), using only the decision facts you are given.\n"
    "Rules:\n"
    "- The player has already acted. Say what they did, in the past tense; never "
    'tell them what they "should" do.\n'
    "- Copy every number from the facts, in digits; never calculate or convert.\n"
    "- The verdict is final. Explain it with the Why line; never contradict it.\n"
    "- The player's action is the one on the Your action line; never describe a "
    "different one.\n"
    "- Add no reasons of your own: no pot odds, bluffs, reads, other players, "
    "keeping the pot small or seeing more cards.\n"
    "- Equity is the player's chance to win the hand, whatever they do; never "
    "compare equity between options.\n"
    "- If the facts say EV is unknown, do not mention EV, big blinds lost, or "
    "which option is better.\n"
    '- Never say a play is always right, and never say "GTO says".\n'
    "- Say each thing once: never repeat the verdict or the action.\n"
    '- Talk to the player as "you", in plain words. No lists, no headings, no '
    "greeting."
)

_MODES = ("live", "review")

# v2 (#78): the final instruction spells out what to say. It names the
# solver's best option, by its label, only when EV is known, the options are
# complete and the player's action was not best; every other message forbids
# naming another option, so an unknown-EV decision is never compared.
#
# v3 (#81): the instruction's first clause is the player's action in the past
# tense and the verdict in words ("tell the player that they bet 6bb and that
# this was a blunder"), because v2's main faithfulness error was "You checked"
# when the player bet. The best option is no longer contrasted with "not
# <your action>", and every instruction ends "Add no other reason." A best
# action's Why line names the cheapest other option and its cost, so the
# model has a fact to explain instead of padding with "pot odds". Tried and
# dropped: a separate opener ("The player bet 6bb.") with 'start with "You bet
# 6bb"': the model echoed the instruction or wrote "The player bet...".
#
# v4 (#83): a best action's Why line says "Fold would cost 2.07bb more than
# Raise to 2.5bb", because v3's "Fold would cost 2.07bb" was moved onto the
# chosen action ("best option, costing 2.07bb"). Preflop, when that cost is
# inside the margin of error, the Why line says so instead of citing it. The
# "correct, but over the margin" line no longer says "mistake". The system
# prompt adds one rule: never compare equity between options.
_LENGTH = {
    "live": "In one or two short sentences",
    "review": "In no more than four sentences",
}
_TELL = "the verdict and the reason in the Why line"
_NO_OTHER_OPTION = "Do not name any other option."
_VERDICT_PHRASE = {
    "correct": "correct",
    "acceptable": "acceptable",
    "inaccuracy": "an inaccuracy",
    "blunder": "a blunder",
    "ungraded": "not graded",
}
_NO_OTHER_REASON = "Add no other reason."

# Live was 50 tokens in v1: 15 of 90 #61 live replies were cut off there.
_MAX_TOKENS = {"live": 64, "review": 120}
_TEMPERATURE = 0.2
_STOP = ("\n\n", "<|im_end|>", "<|im_start|>", "Decision facts")

_POSITIONS = {"BTN": "button", "BB": "big blind"}

_VERDICTS = {
    "correct": "Correct",
    "acceptable": "Acceptable",
    "inaccuracy": "Inaccuracy",
    "blunder": "Blunder",
    "ungraded": "Not graded",
}

_GRADED_BY = {"solver": "solver", "reference": "reference ranges (approximate)"}

_PAIRING = {"unpaired": "unpaired", "paired": "paired", "trips": "trips on board"}
_CONNECTEDNESS = {"connected": "connected", "disconnected": "disconnected"}

# Legacy (M6 archive) rows store the raw action code as the label.
_RAW_CODE = re.compile(r"[XFCcfr]|[BRA]\d+")
_KIND_WORDS = {
    "check": "Check",
    "fold": "Fold",
    "call": "Call",
    "bet": "Bet",
    "raise": "Raise",
    "all_in": "All In",
}

_EV_UNKNOWN_LINE = (
    "EV: unknown. Do not mention EV, big blinds lost or which option the solver prefers."
)


def _check_mode(mode: str) -> None:
    if mode not in _MODES:
        raise ValueError(f"mode must be 'live' or 'review', not {mode!r}")


def _num(value: float) -> str:
    return format_number(value)


def _bb(value: float) -> str:
    return f"{_num(value)}bb"


def _cost(loss: float) -> str:
    # A loss that rounds to 0 on a non-best action: say so without a number,
    # so the text never reads "costs 0bb" next to a non-best option.
    return "almost nothing" if loss == 0 else _bb(loss)


def _label(action: ActionFact) -> str:
    if not _RAW_CODE.fullmatch(action.label):
        return action.label
    word = _KIND_WORDS.get(action.kind, action.kind.replace("_", " ").title())
    if action.amount_bb is not None and action.kind in ("bet", "raise", "all_in"):
        return f"{word} to {_bb(action.amount_bb)}"
    return word


def _past(action: ActionFact) -> str:
    """The player's action in the past tense, for "You <past>"."""
    amount = _bb(action.amount_bb) if action.amount_bb is not None else None
    if action.kind == "check":
        return "checked"
    if action.kind == "fold":
        return "folded"
    if action.kind == "call":
        return "called"
    if action.kind == "bet":
        return f"bet {amount}" if amount else "bet"
    if action.kind == "raise":
        return f"raised to {amount}" if amount else "raised"
    if action.kind == "all_in":
        return f"went all in for {amount}" if amount else "went all in"
    return f"chose {_label(action)}"


def _texture(facts: DecisionFacts) -> str | None:
    if not facts.board_texture or facts.street == "preflop":
        return None
    parts = facts.board_texture.split("_")
    if len(parts) != 3:
        return None
    pairing, suits, connected = parts
    if suits == "monotone":
        suit_words = "monotone" if facts.street == "flop" else "flush possible"
    elif suits in ("rainbow", "two-tone"):
        suit_words = suits
    else:
        return None
    if pairing not in _PAIRING or connected not in _CONNECTEDNESS:
        return None
    return f"{_PAIRING[pairing]}, {suit_words}, {_CONNECTEDNESS[connected]}"


def _chosen(facts: DecisionFacts) -> ActionFact | None:
    return next((action for action in facts.actions if action.is_chosen), None)


def _why(facts: DecisionFacts, chosen: ActionFact | None) -> str | None:
    if facts.verdict == "ungraded":
        return "This decision has no solver grade, so its EV is unknown."
    if not facts.ev_known:
        if facts.grading_source == "reference":
            return (
                "Graded against reference ranges, which are approximations; "
                "there is no EV for this decision."
            )
        return "This decision has no solver grade, so its EV is unknown."
    if chosen is None:
        return None
    if chosen.is_best:
        ties = sum(1 for action in facts.actions if action.is_best)
        which = "one of the solver's best options" if ties > 1 else "the solver's best option"
        why = f"{_label(chosen)} is {which} here"
        others = [a for a in facts.actions if not a.is_best and a.ev_loss_bb is not None]
        if not others:
            return why + "."
        nearest = min(others, key=lambda a: a.ev_loss_bb)
        tolerance = facts.ev_tolerance_bb
        if tolerance is not None and nearest.ev_loss_bb <= tolerance:
            # N5 (#83): a loss inside the margin of error is noise, not a reason.
            return (f"{why}; {_label(nearest)} is close behind, inside the solver's "
                    f"margin of error ({_bb(tolerance)}).")
        # S1 (#83): v3's "Fold would cost 2.07bb" was moved onto the chosen
        # action ("best option, costing 2.07bb"), and draft "Fold would cost
        # 2.07bb more than Call" was reversed ("Call, costing 2.07bb more
        # than Fold"). Saying what the chosen action saves keeps the number
        # on the chosen action, the right way round.
        return f"{why}; it saves {_cost(nearest.ev_loss_bb)} compared with {_label(nearest)}."
    loss = chosen.ev_loss_bb
    if loss is None:
        return None
    cost = _cost(loss)
    tolerance = facts.ev_tolerance_bb
    if facts.verdict == "correct":
        if tolerance is not None:
            if loss <= tolerance:
                return (
                    f"It costs {cost} against the best option, inside the solver's "
                    f"margin of error ({_bb(tolerance)}), so it counts as correct."
                )
            # v3 said "too small to count as a mistake"; the model copied
            # "mistake" and grounding rejected it on a correct play (#83).
            return (
                f"It costs {cost} against the best option, but after the solver's "
                f"margin of error ({_bb(tolerance)}) it is close enough to count as correct."
            )
        only = "" if loss == 0 else "only "
        return (
            f"It costs {only}{cost} against the best option, small enough to "
            "count as correct."
        )
    if facts.verdict == "acceptable" and chosen.freq_pct is not None:
        return (
            f"The solver also plays this {_num(chosen.freq_pct)}% of the time here, "
            f"and it costs {cost} against the best option."
        )
    if tolerance is not None:
        return (
            f"It costs {cost} against the best option, even after the solver's "
            f"margin of error ({_bb(tolerance)})."
        )
    return f"It costs {cost} against the best option."


def _option_line(facts: DecisionFacts, action: ActionFact) -> str:
    details: list[str] = []
    if facts.ev_known:
        if facts.street != "preflop" and action.freq_pct is not None:
            details.append(f"solver frequency {_num(action.freq_pct)}%")
        if action.is_best:
            details.append("best")
        elif action.ev_loss_bb is not None:
            details.append(f"costs {_cost(action.ev_loss_bb)}")
    line = f"- {_label(action)}"
    if details:
        line += ": " + ", ".join(details)
    if action.is_chosen:
        line += " (your action)"
    return line


def _best_to_name(facts: DecisionFacts, chosen: ActionFact | None) -> list[ActionFact]:
    if not facts.ev_known or not facts.alternatives_complete or chosen is None or chosen.is_best:
        return []
    return [action for action in facts.actions if action.is_best]


def _instruction(facts: DecisionFacts, chosen: ActionFact | None, mode: str) -> str:
    if chosen is None:
        return f"{_LENGTH[mode]}, tell the player {_TELL}. {_NO_OTHER_OPTION}"
    verdict = _VERDICT_PHRASE[facts.verdict]  # validated by _user_message
    start = (f"{_LENGTH[mode]}, tell the player that they {_past(chosen)}, that this was "
             f"{verdict}, and the reason in the Why line")
    if facts.ev_known and chosen.is_best:
        return f"{start}. {_NO_OTHER_REASON}"
    best = _best_to_name(facts, chosen)
    if not best:
        return f"{start}. {_NO_OTHER_OPTION} {_NO_OTHER_REASON}"
    labels = [_label(action) for action in best]
    names = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
    which = "best option was" if len(labels) == 1 else "best options were"
    return f"{start}, then that the solver's {which} {names}. {_NO_OTHER_REASON}"


def _user_message(facts: DecisionFacts, mode: str) -> str:
    lines = ["Decision facts", f"Street: {facts.street}"]
    if facts.board:
        board = " ".join(facts.board)
        texture = _texture(facts)
        lines.append(f"Board: {board} ({texture})" if texture else f"Board: {board}")
    lines.append(f"Position: {_POSITIONS.get(facts.position, facts.position)}")
    if facts.hand_class:
        lines.append(f"Hand: {facts.hand_class.replace('_', ' ')}")
    if facts.pot_bb is not None:
        lines.append(f"Pot: {_bb(facts.pot_bb)}")
    if facts.to_call_bb is not None:
        if facts.to_call_bb == 0:
            lines.append("To call: nothing, no bet to face")
        else:
            lines.append(f"To call: {_bb(facts.to_call_bb)}")
    if facts.equity_pct is not None:
        lines.append(f"Your equity: {_num(facts.equity_pct)}%")
    if facts.ev_tolerance_bb is not None:
        lines.append(f"Solver margin of error: {_bb(facts.ev_tolerance_bb)}")
    # Legacy postflop rows say "solver" but were never graded by it.
    if facts.verdict != "ungraded" and facts.grading_source in _GRADED_BY:
        lines.append(f"Graded by: {_GRADED_BY[facts.grading_source]}")

    chosen = _chosen(facts)
    lines.append(f"Your action: {_label(chosen) if chosen else 'not recorded'}")
    if facts.verdict not in _VERDICTS:
        raise ValueError(f"unknown verdict {facts.verdict!r}")
    lines.append(f"Verdict: {_VERDICTS[facts.verdict]}")
    why = _why(facts, chosen)
    if why:
        lines.append(f"Why: {why}")
    if not facts.ev_known:
        lines.append(_EV_UNKNOWN_LINE)

    if facts.alternatives_complete and facts.actions:
        lines.append("Options:")
        lines.extend(_option_line(facts, action) for action in facts.actions)
    else:
        lines.append("Options: only your action was recorded.")
        if facts.ev_known and chosen is not None:
            lines.append(_option_line(facts, chosen))

    lines.extend(("", _instruction(facts, chosen, mode)))
    return "\n".join(lines)


def build_messages(facts: DecisionFacts, mode: str) -> list[dict[str, str]]:
    """Return ``[system, user]`` chat messages for one decision.

    ``mode`` is ``"live"`` (one or two sentences, right after the decision) or
    ``"review"`` (up to four, on the hand summary); anything else raises
    ``ValueError``. The system message is identical for every call.
    """
    _check_mode(mode)
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _user_message(facts, mode)},
    ]


def generation_params(mode: str, *, attempt: int = 0) -> dict[str, Any]:
    """Keyword arguments for #54's ``EngineClient.generate`` (minus messages).

    Exactly ``max_tokens``, ``temperature``, ``stop`` and ``seed``. ``seed`` is
    ``attempt``, so a grounding retry (``attempt=1``) samples different text.
    """
    _check_mode(mode)
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError(f"attempt must be a non-negative int, not {attempt!r}")
    return {
        "max_tokens": _MAX_TOKENS[mode],
        "temperature": _TEMPERATURE,
        "stop": list(_STOP),
        "seed": attempt,
    }
