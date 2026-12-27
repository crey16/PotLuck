import type { DecisionReason } from "@/lib/play/reason";

export interface ReasonNoteProps {
  reason: DecisionReason | null;
  /** Names the decision when the note sits away from it ("Flop"). */
  context?: string;
  /** Leave out the headline where the surrounding box already says it. */
  hideHeadline?: boolean;
}

/** Why a decision was good or bad. Written by code from the graded facts. */
export function ReasonNote({ reason, context, hideHeadline = false }: ReasonNoteProps) {
  if (!reason) return null;
  return (
    <div className="pt-reason">
      {!hideHeadline && (
        <p className="pt-reason-headline">
          {context && <span className="label">{context}</span>}
          {reason.headline}
        </p>
      )}
      <p>{reason.reason}</p>
      {reason.takeaway && (
        <p>
          <strong>Next time:</strong> {reason.takeaway}
        </p>
      )}
      {reason.terms.length > 0 && (
        <dl className="pt-reason-terms">
          {reason.terms.map(({ term, meaning }) => (
            <div key={term}>
              <dt>{term[0].toUpperCase() + term.slice(1)}:</dt>{" "}
              <dd>{meaning}.</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}
