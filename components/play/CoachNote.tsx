"use client";

import { explanationLabel, type CoachExplanation } from "@/lib/play/coach";

export interface CoachNoteProps {
  /** The note to show, already filtered for staleness by `liveNoteView`; null shows nothing. */
  explanation: CoachExplanation | null;
}

/**
 * #60 — the live coach note on /play, drawn in one slot BELOW the controls so
 * its arrival only ever grows the page downwards and never moves a button
 * under the player's thumb.
 *
 * Nothing here is focusable and nothing takes focus: the keyboard shortcuts
 * (1–4, F, C, N) must keep working while notes come and go. Only the text is
 * a polite live region, and that region is ALWAYS rendered — empty when
 * there is no note — because screen readers often stay silent about a live
 * region that is created at the same moment as its content. The element
 * structure is the same in both states so React keeps the same region.
 *
 * Text is React-escaped, never injected as HTML: it is model output.
 */
export function CoachNote({ explanation }: CoachNoteProps) {
  const label = explanation ? explanationLabel(explanation) : null;
  return (
    <div
      className={explanation ? "note" : undefined}
      style={explanation ? { margin: "var(--space-3) 0 0", fontSize: 13 } : undefined}
    >
      {explanation && label && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--space-2)",
            marginBottom: "var(--space-1)",
          }}
        >
          <span className="note-title">Coach</span>
          <span className={`tag ${label.isAi ? "tag-accent" : "tag-neutral"}`}>{label.text}</span>
        </div>
      )}
      <p
        role="status"
        aria-live="polite"
        style={{ margin: 0, whiteSpace: "pre-line", overflowWrap: "anywhere", lineHeight: 1.5 }}
      >
        {explanation?.text ?? ""}
      </p>
    </div>
  );
}
