"use client";

/**
 * The post-hand review — M10C and M10D.
 *
 * The reference product's shape: a GTO score for the hand, a best-move
 * summary for the selected decision, street tabs, decision-by-decision
 * navigation, and a detail view listing every action that was available with
 * its solver frequency and EV cost. Plus the two continuations that make a
 * review actionable rather than a report — **Repeat Hand** and **Play From
 * Here**.
 *
 * Everything shown here is derived by `lib/play/review.ts` and
 * `lib/play/score.ts`, both pure and tested. This component owns only the
 * selection state, and even that is lifted no higher than it needs to be: the
 * selected decision index is the one piece of state, and the street tab is
 * *derived* from it rather than tracked separately. Two pieces of state that
 * must agree are two pieces of state that will eventually disagree.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { FrequencyBar } from "./FrequencyBar";
import {
  firstDecisionOn,
  stepDecision,
  type HandReviewModel,
  type ReviewDecision,
  type ReviewStreet,
} from "@/lib/play/review";
import { SCORE_BAND_LABEL, gtoScore, scoreBand, type ScoredVerdict } from "@/lib/play/score";
import {
  coachRowView,
  explanationLabel,
  type CoachClient,
  type CoachExplanation,
  type CoachPageStatus,
  type CoachRowView,
  type ExplainRowState,
} from "@/lib/play/coach";

// "ungraded" reaches here only from M8's legacy archive, where a decision
// predates normalized grading. It is a statement about the RECORD, not about
// the play, so it reads neutrally rather than as a fourth quality band.
const VERDICT_WORD: Record<ScoredVerdict, string> = {
  correct: "Best move",
  acceptable: "Also fine",
  inaccuracy: "Inaccuracy",
  blunder: "Blunder",
  ungraded: "Not graded",
};

/** Colour is never the only cue — see VerdictFlash for the same rule. */
const VERDICT_GLYPH: Record<ScoredVerdict, string> = {
  correct: "✓",
  acceptable: "≈",
  inaccuracy: "!",
  blunder: "✕",
  ungraded: "?",
};

const VERDICT_TONE: Record<ScoredVerdict, string> = {
  correct: "good",
  acceptable: "good",
  inaccuracy: "warn",
  blunder: "crit",
  ungraded: "warn",
};

const STREET_LABEL: Record<ReviewStreet, string> = {
  preflop: "Preflop",
  flop: "Flop",
  turn: "Turn",
  river: "River",
};

const bbText = (value: number | null, decimals = 2): string =>
  value === null ? "—" : `${Number(value.toFixed(decimals))}bb`;

/* ------------------------------------------------------------------ *
 * #59 — the coach's explanation for the selected decision
 * ------------------------------------------------------------------ */

const AI_FOOTNOTE =
  "Written by an AI model from this decision's graded facts. Its numbers are checked against them.";
const SUMMARY_TITLE = "Built from this decision's graded facts by a fixed template, not by an AI model";
const FAILED_LINE = "Couldn't load an explanation right now.";
const NOT_FOUND_LINE = "No explanation is available for this decision.";

/** Buttons the review adds get the 44px touch target the review's own get. */
const COACH_BUTTON_STYLE = { minHeight: 44 } as const;

export interface DecisionExplanationProps {
  view: CoachRowView;
  explanation?: CoachExplanation;
  onExplain: (event: { currentTarget: HTMLElement }) => void;
  onRetry: (event: { currentTarget: HTMLElement }) => void;
  /**
   * Called with the note (ok) or the not-found line when either mounts, so
   * the caller can move focus there after a click-triggered answer.
   */
  resultRef?: (el: HTMLElement | null) => void;
}

/**
 * One decision's coach surface, in exactly one of its states. Pure: the
 * state comes from `coachRowView` and every request lives in `HandSummary`.
 *
 * - Text is rendered as a React string child — escaped, never parsed. Model
 *   newlines survive through `white-space: pre-line`, not markup.
 * - The label is visible TEXT ("AI-written" or "Summary"), never a colour
 *   or an icon alone.
 * - Focus: idle, loading and failed share ONE button element in one
 *   position ("Explain this decision" → "Explaining…" → "Try again"), so a
 *   focused button keeps focus through a failure and a retry. Loading uses
 *   `aria-disabled` rather than `disabled` for the same reason.
 * - Announcements: the buttons sit outside the live regions, which hold only
 *   the async results. The caller keys this component by decision id, so
 *   stepping to another decision mounts fresh regions — content present at
 *   mount is not announced; only a change after it is.
 */
export function DecisionExplanation({
  view,
  explanation,
  onExplain,
  onRetry,
  resultRef,
}: DecisionExplanationProps) {
  if (view === "hidden") return null;
  const loading = view === "loading";
  const failed = view === "failed";
  const showButton = view === "idle" || loading || failed;

  return (
    <div style={{ marginTop: "var(--space-3)" }}>
      {showButton && (
        <div
          style={{
            display: "flex",
            gap: "var(--space-3)",
            alignItems: "center",
            flexWrap: "wrap",
          }}
        >
          <button
            type="button"
            className="btn btn-secondary btn-caps"
            style={COACH_BUTTON_STYLE}
            aria-disabled={loading ? true : undefined}
            onClick={(event) => {
              if (loading) return;
              if (failed) onRetry(event);
              else onExplain(event);
            }}
          >
            {loading ? "Explaining…" : failed ? "Try again" : "Explain this decision"}
          </button>
          <span className="text-dim" aria-live="polite" aria-busy={loading ? true : undefined}>
            {loading ? "This can take a few seconds." : failed ? FAILED_LINE : ""}
          </span>
        </div>
      )}

      <div aria-live="polite">
        {view === "ok" && explanation && (
          <ExplanationNote explanation={explanation} noteRef={resultRef} />
        )}
        {view === "not_found" && (
          <p ref={resultRef} tabIndex={-1} className="text-dim" style={{ margin: 0 }}>
            {NOT_FOUND_LINE}
          </p>
        )}
      </div>
    </div>
  );
}

function ExplanationNote({
  explanation,
  noteRef,
}: {
  explanation: CoachExplanation;
  noteRef?: (el: HTMLElement | null) => void;
}) {
  const label = explanationLabel(explanation);
  return (
    <div ref={noteRef} tabIndex={-1} className="note" style={{ marginTop: 0 }}>
      <div
        style={{
          display: "flex",
          gap: "var(--space-2)",
          alignItems: "center",
          flexWrap: "wrap",
          marginBottom: "var(--space-2)",
        }}
      >
        <span className="note-title">Coach</span>
        <span
          className={`tag ${label.isAi ? "tag-accent" : "tag-neutral"}`}
          title={label.isAi ? undefined : SUMMARY_TITLE}
        >
          {label.text}
        </span>
      </div>
      <p
        style={{
          whiteSpace: "pre-line",
          overflowWrap: "anywhere",
          lineHeight: 1.55,
          margin: 0,
        }}
      >
        {explanation.text}
      </p>
      {label.isAi && (
        <p className="text-dim" style={{ fontSize: 12.5, margin: "var(--space-2) 0 0" }}>
          {AI_FOOTNOTE}
        </p>
      )}
    </div>
  );
}

export interface HandSummaryProps {
  model: HandReviewModel;
  /** Replays the whole hand from preflop with the identical cards and runout. */
  onRepeatHand?: () => void;
  /**
   * Forks a replay from the given decision, keeping every hero action before
   * it and re-opening that node. The original hand's record is never touched.
   */
  onPlayFrom?: (decision: ReviewDecision) => void;
  /** Disabled while the hand is still being finalised server-side. */
  busy?: boolean;
  /**
   * The coach (#59). Passed only by the saved-hand review. Left out — as the
   * live PlayShell summary does — the component renders exactly as before
   * and makes no request.
   */
  coach?: CoachClient;
}

/**
 * Why the replay buttons say "not recorded".
 *
 * A second run at a hand whose runout you have already seen is practice, not
 * evidence. Counting it would inflate the session's accuracy and feed M11's
 * weakness analysis a sample that knows the answer. The roadmap specifies
 * this replay as *unscored* for exactly that reason, and saying so on the
 * button is the difference between a deliberate rule and a silent omission.
 */
const REPLAY_NOTE =
  "Replays are graded live but not recorded: you already know the runout, so they are practice rather than a measured sample.";

export function HandSummary({
  model,
  onRepeatHand,
  onPlayFrom,
  busy = false,
  coach,
}: HandSummaryProps) {
  const [selected, setSelected] = useState(0);
  // Coach (#59): nothing is drawn until the status check says yes, so no
  // control flashes up and then vanishes. Rows are keyed by decision id and
  // live for the page, so stepping away and back shows the same answer.
  const [coachStatus, setCoachStatus] = useState<CoachPageStatus>("checking");
  const [coachRows, setCoachRows] = useState<Record<string, ExplainRowState>>({});
  // The decision whose result (note or not-found line) should take focus
  // when it renders: set only when the button still had focus as the answer
  // arrived, since that button unmounts. A failure keeps the same button
  // ("Try again"), so focus simply stays on it.
  const focusResultFor = useRef<string | null>(null);

  useEffect(() => {
    if (!coach) return;
    let cancelled = false;
    // setState only in the promise callback — the same pattern as
    // SavedHandReview — never synchronously in the effect body.
    void coach.status().then((available) => {
      if (!cancelled) setCoachStatus(available ? "available" : "hidden");
    });
    return () => {
      cancelled = true;
    };
  }, [coach]);

  // Without a client the coach is hidden; derived, not set in the effect.
  const effectiveCoachStatus: CoachPageStatus = coach ? coachStatus : "hidden";

  async function explainDecision(decisionId: string, trigger: HTMLElement | null) {
    if (!coach) return;
    focusResultFor.current = null;
    setCoachRows((rows) => ({ ...rows, [decisionId]: { kind: "loading" } }));
    const out = await coach.explain(decisionId, "review");
    if (out.kind === "unavailable") {
      // 503/401: the coach disappears from the page. No error, no toast.
      setCoachStatus("hidden");
      return;
    }
    const triggerHadFocus =
      trigger !== null && typeof document !== "undefined" && document.activeElement === trigger;
    if (triggerHadFocus && out.kind !== "failed") focusResultFor.current = decisionId;
    if (out.kind === "ok") {
      const { text, source, ai, cached } = out;
      setCoachRows((rows) => ({
        ...rows,
        [decisionId]: { kind: "ok", explanation: { text, source, ai, cached } },
      }));
      return;
    }
    setCoachRows((rows) => ({ ...rows, [decisionId]: out }));
  }
  // Detail is a view of the SELECTED decision, not a second selection — so
  // closing it returns to the summary with the same decision still chosen.
  const [showDetail, setShowDetail] = useState(false);

  const score = useMemo(() => gtoScore(model.decisions), [model.decisions]);
  const total = model.decisions.length;
  const index = Math.min(selected, Math.max(0, total - 1));
  const decision: ReviewDecision | undefined = model.decisions[index];
  const activeStreet = decision?.street ?? "preflop";
  const chosenIsMixed = decision?.actions.find((a) => a.isChosen)?.isMixed ?? false;

  if (total === 0) {
    return (
      <section className="blueprint" style={{ padding: "var(--space-6)" }}>
        <div className="label accent">Hand review</div>
        <p className="text-dim" style={{ margin: "var(--space-2) 0 0" }}>
          No decisions were recorded for this hand.
        </p>
      </section>
    );
  }

  return (
    <section className="pt-review blueprint">
      {/* — score header — */}
      <header className="pt-review-head">
        <div className="pt-score">
          <div className="label accent">GTO score</div>
          <div className="pt-score-value">
            {score.score === null ? "—" : score.score}
            {score.score !== null && <span className="pt-score-max">/100</span>}
          </div>
          <div className="pt-score-band">
            {score.score === null
              ? "Not enough solver-graded decisions"
              : SCORE_BAND_LABEL[scoreBand(score.score)]}
          </div>
        </div>

        <dl className="pt-score-facts">
          <div>
            <dt>EV lost</dt>
            <dd>{score.totalEvLossBb > 0 ? `−${bbText(score.totalEvLossBb)}` : "0bb"}</dd>
          </div>
          <div>
            <dt>Worst decision</dt>
            <dd>{score.worstEvLossBb ? `−${bbText(score.worstEvLossBb)}` : "—"}</dd>
          </div>
          <div>
            <dt>Best moves</dt>
            <dd>
              {score.counts.correct + score.counts.acceptable}/{total}
            </dd>
          </div>
          <div>
            <dt>Blunders</dt>
            <dd>{score.counts.blunder}</dd>
          </div>
        </dl>
      </header>

      {/*
        The score's own caveat, stated where the score is — not in a footnote.
        Preflop is graded against reference ranges today, so it has no EV and
        cannot be scored; saying so is the difference between a number and a
        number that can be trusted.
      */}
      {score.unscored > 0 && (
        <p className="pt-review-caveat">
          {/* The noun agrees with the TOTAL, not the count: "1 of 4 decisions",
              never "1 of 4 decision". */}
          {score.unscored} of {total} decision{total === 1 ? "" : "s"} could not be scored
          {score.counts.ungraded > 0
            ? ": they predate normalized grading, so no EV was ever recorded for them"
            : ": preflop is graded against reference ranges, not solver EVs"}
          , so {score.unscored === 1 ? "its cost is" : "their costs are"} unknown rather than
          zero.
        </p>
      )}

      {/* — street tabs — */}
      <nav className="pt-streets" aria-label="Streets">
        {model.streets.map((group) => {
          const disabled = !group.reached;
          const target = firstDecisionOn(model, group.street);
          const isActive = group.street === activeStreet;
          return (
            <button
              key={group.street}
              type="button"
              className={`pt-street${isActive ? " active" : ""}`}
              disabled={disabled || target === null}
              aria-current={isActive ? "step" : undefined}
              title={
                disabled
                  ? "The hand ended before this street"
                  : target === null
                    ? "This street was reached, but you had no decision on it"
                    : undefined
              }
              onClick={() => {
                if (target !== null) setSelected(target);
              }}
            >
              {STREET_LABEL[group.street]}
              {/* A street that was reached but had no decision still reads as
                  live — the card that arrived there decided the hand. */}
              <span className="pt-street-count" aria-hidden="true">
                {disabled ? "—" : group.decisions.length || "·"}
              </span>
            </button>
          );
        })}
      </nav>

      {/* — the selected decision — */}
      {decision && (
        <div className="pt-decision">
          <div className="pt-decision-nav">
            <button
              type="button"
              className="btn btn-secondary btn-caps"
              disabled={index === 0}
              onClick={() => setSelected(stepDecision(model, index, -1))}
            >
              ‹ Prev
            </button>
            <span className="label">
              Decision {index + 1} of {total} · {STREET_LABEL[decision.street]}
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-caps"
              disabled={index === total - 1}
              onClick={() => setSelected(stepDecision(model, index, 1))}
            >
              Next ›
            </button>
          </div>

          {/* Context stays visible while a node is inspected — M10D. */}
          <div className="pt-decision-context label">
            <span>Board {decision.board.length ? decision.board.join(" ") : "—"}</span>
            <span>Pot {bbText(decision.potBb, 1)}</span>
            {decision.toCallBb !== null && decision.toCallBb > 0 && (
              <span>To call {bbText(decision.toCallBb, 1)}</span>
            )}
            <span>Behind {bbText(decision.behindBb, 1)}</span>
          </div>

          <div className={`pt-verdict ${VERDICT_TONE[decision.verdict]}`}>
            <span className="pt-verdict-glyph" aria-hidden="true">
              {VERDICT_GLYPH[decision.verdict]}
            </span>
            <div>
              <div className="pt-verdict-word">{VERDICT_WORD[decision.verdict]}</div>
              <div className="pt-verdict-detail">
                You played <strong>{decision.chosenLabel}</strong>
                {decision.evLossBb === null
                  ? " · EV unknown (reference range)"
                  : decision.evLossBb > 0
                    ? ` · −${bbText(decision.evLossBb)}`
                    : chosenIsMixed
                      ? " · the solver's own choice"
                      : // Zero cost but a frequency the solver barely uses. Saying
                        // "the solver's own choice" there is an overclaim: the
                        // cost rounded to zero, it was not preferred.
                        " · costs nothing measurable, though the solver rarely takes it"}
              </div>
            </div>
            {decision.actions.length > 0 && (
              <button
                type="button"
                className="btn btn-secondary btn-caps pt-verdict-toggle"
                aria-expanded={showDetail}
                onClick={() => setShowDetail((open) => !open)}
              >
                {showDetail ? "Hide detail" : "Node detail"}
              </button>
            )}
          </div>

          {/* — #59: the coach's explanation, on demand — */}
          {(() => {
            const decisionId = decision.decisionId;
            const row = decisionId ? coachRows[decisionId] : undefined;
            const start = (event: { currentTarget: HTMLElement }) => {
              if (decisionId) void explainDecision(decisionId, event.currentTarget);
            };
            return (
              <DecisionExplanation
                key={decisionId ?? `live-${index}`}
                view={coachRowView(effectiveCoachStatus, row, decision)}
                explanation={row?.kind === "ok" ? row.explanation : undefined}
                onExplain={start}
                onRetry={start}
                resultRef={(el) => {
                  if (el && decisionId && focusResultFor.current === decisionId) {
                    focusResultFor.current = null;
                    el.focus();
                  }
                }}
              />
            );
          })()}

          {/* — M10D: every action, its frequency and its EV cost — */}
          {showDetail && decision.actions.length > 0 && (() => {
            // Ties on EV loss are NOT proof of indifference. `l` is exported
            // as a u8 in 0.05bb steps, so two actions differing by less than
            // 0.025bb both round to zero — and a node where the solver checks
            // 0% and bets 100% arrives here as a "tie". Frequency is the
            // tiebreaker in both directions: it decides which tied action is
            // actually preferred, AND whether the node is really mixed.
            const best = decision.actions.filter((a) => a.isBest);
            const played = best.filter((a) => a.isMixed);
            const preferred = new Set((played.length > 0 ? played : best).map((a) => a.code));
            const indifferent = preferred.size > 1;
            const bestCount = best.length;
            return (
            <div className="pt-nodetable">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Action</th>
                    <th scope="col">Solver frequency</th>
                    <th scope="col" className="num">
                      EV vs best
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {/*
                    "Solver's pick" claims uniqueness, so it is only shown when
                    exactly one action is best. At a genuinely mixed node —
                    check 78% / bet 22% with identical EV — several actions tie,
                    and tagging them all "solver's pick" reads as a bug while
                    also hiding the actual lesson, which is that the node is
                    indifferent.
                  */}
                  {decision.actions.map((action) => (
                    <tr key={action.code} className={action.isChosen ? "chosen" : undefined}>
                      <th scope="row" style={{ fontWeight: action.isChosen ? 700 : 400 }}>
                        <span className="pt-action-mark" aria-hidden="true">
                          {action.isChosen ? "▸" : action.isBest ? "★" : " "}
                        </span>
                        {action.label}
                        {action.isChosen && <span className="pt-action-tag">you</span>}
                        {preferred.has(action.code) && !indifferent && (
                          <span className="pt-action-tag">solver&apos;s pick</span>
                        )}
                        {action.isMixed && (!preferred.has(action.code) || indifferent) && (
                          <span className="pt-action-tag">mixed</span>
                        )}
                      </th>
                      <td>
                        <FrequencyBar
                          frequency={action.frequency}
                          mixed={action.isMixed}
                          label={action.label}
                        />
                      </td>
                      <td className="num">
                        {action.evLossBb > 0 ? `−${bbText(action.evLossBb)}` : "best"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="pt-nodetable-note">
                {indifferent && (
                  <>
                    <strong>This node is indifferent:</strong>{" "}
                    {bestCount} actions have the same EV, so the solver mixes between them and
                    none of them is a mistake.{" "}
                  </>
                )}
                {!indifferent && bestCount > preferred.size && (
                  <>
                    <strong>Ties here are a rounding artefact:</strong>{" "}
                    EV costs are exported in 0.05bb steps, so an action the solver almost never
                    takes can still show &ldquo;best&rdquo;. The frequency column is the better
                    guide at this node.{" "}
                  </>
                )}
                Costs are shown against the best action at this node, which is what the solve
                exports. Absolute action EVs are not published in this pack, so none is shown
                rather than one being inferred.
              </p>
            </div>
            );
          })()}

          {/* — continuations — */}
          <div className="pt-review-actions">
            {onRepeatHand && (
              <button
                type="button"
                className="btn btn-secondary btn-caps"
                disabled={busy}
                onClick={onRepeatHand}
                title="Replay this hand from preflop — same cards, same runout, same solve"
              >
                Repeat hand
                <span className="keyhint">R</span>
              </button>
            )}
            {onPlayFrom && decision.replayPrefix !== null && (
              <button
                type="button"
                className="btn btn-secondary btn-caps"
                disabled={busy}
                onClick={() => onPlayFrom(decision)}
                title="Start a new hand from this decision, keeping everything before it"
              >
                Play from here
              </button>
            )}
            {onPlayFrom && decision.replayPrefix === null && (
              <span className="pt-review-hint">
                Preflop restarts the whole hand — use Repeat hand.
              </span>
            )}
            {(onRepeatHand || onPlayFrom) && (
              <span className="pt-review-hint">{REPLAY_NOTE}</span>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
