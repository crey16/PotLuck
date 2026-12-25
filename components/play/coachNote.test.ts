import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { CoachNote } from "./CoachNote";
import type { CoachExplanation } from "@/lib/play/coach";

/**
 * #60 — the live coach note under /play's controls. Presentational only; the
 * request and staleness logic is unit tested in lib/play/coachLive.test.ts.
 */

const render = (explanation: CoachExplanation | null) =>
  renderToStaticMarkup(h(CoachNote, { explanation }));

const ai: CoachExplanation = { text: "Calling is fine here.", source: "llm", ai: true, cached: false };

test("an AI note shows the title, the AI-written label and the text", () => {
  const html = render(ai);
  assert.match(html, />Coach</);
  assert.match(html, /AI-written/);
  assert.match(html, /Calling is fine here\./);
});

test("the note's text sits in a polite live region and nothing is focusable", () => {
  const html = render(ai);
  assert.match(html, /<p[^>]*role="status"[^>]*aria-live="polite"[^>]*>Calling is fine here\.<\/p>/);
  assert.doesNotMatch(html, /<button/);
  assert.doesNotMatch(html, /tabindex/i);
  assert.doesNotMatch(html, /autofocus/i);
});

test("a retried model answer is still labelled AI-written", () => {
  assert.match(render({ ...ai, source: "llm_retry" }), /AI-written/);
});

test("a template answer is labelled Summary, never AI-written", () => {
  const html = render({ text: "Folding was the best play.", source: "template", ai: false, cached: false });
  assert.match(html, /Summary/);
  assert.match(html, /Folding was the best play\./);
  assert.doesNotMatch(html, /AI-written/);
});

test("with no note only an empty live region is drawn (it must exist before text arrives)", () => {
  const html = render(null);
  assert.match(html, /<p[^>]*role="status"[^>]*aria-live="polite"[^>]*><\/p>/);
  assert.doesNotMatch(html, /Coach/);
  assert.doesNotMatch(html, /class="note"/);
});

test("model text is escaped, never rendered as HTML", () => {
  const html = render({ ...ai, text: "<img src=x onerror=alert(1)><script>alert(2)</script>" });
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script/);
  assert.doesNotMatch(html, /<img/);
});

const read = (name: string) => readFileSync(path.join(import.meta.dirname, name), "utf8");

test("neither the note nor PlayShell uses dangerouslySetInnerHTML", () => {
  assert.doesNotMatch(read("CoachNote.tsx"), /dangerouslySetInnerHTML/);
  assert.doesNotMatch(read("PlayShell.tsx"), /dangerouslySetInnerHTML/);
});

test("PlayShell fires the live note fire-and-forget, never awaited in the save path", () => {
  const src = read("PlayShell.tsx");
  assert.match(src, /maybeRequestLiveNote\(/);
  assert.doesNotMatch(src, /await\s+maybeRequestLiveNote/);
  assert.doesNotMatch(src, /await\s+liveGate/);
  assert.doesNotMatch(src, /await\s+coachLiveClient\.explain/);
});

test("the Coach notes toggle is an aria-pressed button, not a checkbox", () => {
  const src = read("PlayShell.tsx");
  const at = src.indexOf("Coach notes:");
  assert.ok(at > 0, "PlayShell renders the Coach notes toggle");
  const around = src.slice(Math.max(0, at - 600), at + 100);
  assert.match(around, /aria-pressed=/);
  assert.doesNotMatch(around, /type="checkbox"/);
});
