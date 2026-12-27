"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { HandReview } from "./HandReview";
import {
  getPlayHand,
  updatePlayHand,
  type PlayHandReview,
  type PlayHandSummary,
} from "@/lib/play/api";
import { PlayTabs } from "./PlayTabs";
import { HandRow, loadRecentHands } from "./RecentHands";

function HistoryHeader({ detail = false }: { detail?: boolean }) {
  return (
    <>
      <PlayTabs active="history" />
      {detail && (
        <p style={{ margin: "0 0 var(--space-4)" }}>
          <Link href="/play/history">‹ All hands</Link>
        </p>
      )}
    </>
  );
}

function LoadFailure({ message, retry }: { message: string; retry: () => void }) {
  return (
    <div className="blueprint" style={{ padding: "var(--space-6)" }}>
      <h2 style={{ fontSize: 25 }}>History unavailable</h2>
      <p className="text-dim">{message}</p>
      <button className="btn btn-secondary btn-caps" onClick={retry}>Try again</button>
    </div>
  );
}

export function RecentPlayHistory() {
  const [state, setState] = useState<PlayHandSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void loadRecentHands(20, 50)
      .then((hands) => { if (!cancelled) setState(hands); })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => { cancelled = true; };
  }, [reloadKey]);

  return (
    <main className="page">
      <HistoryHeader />
      {error ? (
        <LoadFailure
          message={error}
          retry={() => {
            setError(null);
            setState(null);
            setReloadKey((key) => key + 1);
          }}
        />
      ) : !state ? (
        <div className="blueprint" style={{ padding: "var(--space-6)" }}>Loading saved hands…</div>
      ) : state.length === 0 ? (
        <div className="blueprint" style={{ padding: "var(--space-6)" }}>
          <h2 style={{ fontSize: 27 }}>No saved hands yet</h2>
          <p className="text-dim">Play a hand and each decision will appear here after the server grades it.</p>
          <Link className="btn btn-primary blueprint btn-caps" href="/play">Deal a hand</Link>
        </div>
      ) : (
        <div style={{ display: "grid", gap: "var(--space-3)" }}>
          {state.map((hand) => <HandRow key={hand.id} hand={hand} />)}
        </div>
      )}
    </main>
  );
}

export function SavedHandReview({ handId }: { handId: string }) {
  const [review, setReview] = useState<PlayHandReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [abandoning, setAbandoning] = useState(false);
  const [completing, setCompleting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void getPlayHand(handId)
      .then((result) => { if (!cancelled) setReview(result); })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => { cancelled = true; };
  }, [handId, reloadKey]);

  const abandon = useCallback(async () => {
    if (!review || review.status !== "incomplete") return;
    setAbandoning(true);
    setError(null);
    try {
      const abandoned = await updatePlayHand(review.id, "abandoned");
      setReview((current) => current ? { ...current, ...abandoned, decisions: current.decisions } : current);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setAbandoning(false);
    }
  }, [review]);

  const complete = useCallback(async () => {
    if (!review || review.status !== "incomplete") return;
    setCompleting(true);
    setError(null);
    try {
      const completed = await updatePlayHand(review.id, "completed");
      setReview((current) => current ? { ...current, ...completed, decisions: current.decisions } : current);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setCompleting(false);
    }
  }, [review]);

  return (
    <main className="page">
      <HistoryHeader detail />
      {error && !review ? (
        <LoadFailure
          message={error}
          retry={() => {
            setError(null);
            setReview(null);
            setReloadKey((key) => key + 1);
          }}
        />
      ) : !review ? (
        <div className="blueprint" style={{ padding: "var(--space-6)" }}>Loading hand review…</div>
      ) : (
        <>
          {error && <div className="note critl" style={{ margin: "0 0 var(--space-4)" }}>{error}</div>}
          <HandReview
            review={review}
            abandoning={abandoning}
            completing={completing}
            onAbandon={abandon}
            onComplete={complete}
          />
        </>
      )}
    </main>
  );
}
