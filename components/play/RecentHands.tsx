"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { listPlayHands, listPlaySessions, type PlayHandSummary } from "@/lib/play/api";
import { displayCards, handResultCopy } from "@/lib/play/history";

const SHOWN = 3;

/**
 * Newest first, across the most recent sessions. A hand that was dealt and
 * left before any decision has nothing to review, so it is not listed.
 */
export async function loadRecentHands(
  sessionLimit: number, handsPerSession: number
): Promise<PlayHandSummary[]> {
  const sessions = await listPlaySessions(sessionLimit);
  const groups = await Promise.all(
    sessions.map((session) => listPlayHands(session.id, handsPerSession))
  );
  return groups
    .flat()
    .filter((hand) => (hand.decision_count ?? 0) > 0)
    .sort((a, b) => new Date(b.started_at).valueOf() - new Date(a.started_at).valueOf());
}

export function HandRow({ hand }: { hand: PlayHandSummary }) {
  return (
    <Link href={`/play/history/${encodeURIComponent(hand.id)}`} className="blueprint pt-handrow">
      <span className="pt-handrow-cards">
        {displayCards(hand.hero_cards)}
        <span className="text-dim">
          {" "}on {displayCards([...hand.initial_board_cards, ...hand.runout_cards])}
        </span>
      </span>
      <span className="text-dim pt-handrow-result">{handResultCopy(hand)}</span>
    </Link>
  );
}

/**
 * The latest hands on the setup screen, so history never needs a new hand.
 * Extra to that screen: signed out, empty or failing, it draws nothing, and
 * the Hand history tab still leads to the page that explains why.
 */
export function RecentHands() {
  const [hands, setHands] = useState<PlayHandSummary[]>([]);
  useEffect(() => {
    let cancelled = false;
    void loadRecentHands(5, 5)
      .then((recent) => { if (!cancelled) setHands(recent.slice(0, SHOWN)); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  if (hands.length === 0) return null;
  return (
    <section className="pt-recent" aria-label="Latest hands">
      <h2 className="label">Latest hands</h2>
      <div>{hands.map((hand) => <HandRow key={hand.id} hand={hand} />)}</div>
    </section>
  );
}
