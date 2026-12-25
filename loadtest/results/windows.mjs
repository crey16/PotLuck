// Level windows and replica bucketing, shared by report.mjs and prom-export.mjs.
//
// lib/config.js starts level i at i·(STEP_S + GAP_S) seconds into the k6
// scenarios, for STEP_S seconds. run.sh stamps `started_at` just before
// `k6 run`, so these windows are offset by k6's init + setup() time (about a
// second or two; longer only if setup's auth probe is slow). Against a 180s
// step and a 5–15s sampling interval that offset is noise, but it is why a
// sample right on a boundary can land in the neighbouring level.

/** Epoch seconds of an ISO timestamp, or throws. */
export function epoch(iso) {
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) throw new Error(`not a timestamp: ${JSON.stringify(iso)}`);
  return ms / 1000;
}

/** [{ level, start, end }] in epoch seconds, from a summary.meta.json. */
export function levelWindows(meta) {
  const t0 = epoch(meta.started_at);
  const step = Number(meta.step_s);
  const gap = Number(meta.gap_s ?? 0);
  return (meta.levels || []).map((level, i) => {
    const start = t0 + i * (step + gap);
    return { level, start, end: start + step };
  });
}

/**
 * Min and max replicas seen inside each level window.
 * @param {{level:number,start:number,end:number}[]} windows
 * @param {{t:number, replicas:number}[]} samples  epoch seconds
 * @returns {Map<number, {min:number, max:number} | null>} null = no sample in window
 */
export function replicasByLevel(windows, samples) {
  const out = new Map();
  for (const w of windows) {
    const inside = samples.filter((s) => s.t >= w.start && s.t <= w.end && Number.isFinite(s.replicas));
    out.set(
      w.level,
      inside.length ? { min: Math.min(...inside.map((s) => s.replicas)), max: Math.max(...inside.map((s) => s.replicas)) } : null,
    );
  }
  return out;
}

/** Samples from hpa-log.sh's TSV (current_replicas column; NA rows skipped). */
export function samplesFromHpaTsv(text) {
  const [header, ...rows] = text.trim().split("\n");
  const cols = header.split("\t");
  const ti = cols.indexOf("utc_iso");
  const ri = cols.indexOf("current_replicas");
  if (ti < 0 || ri < 0) throw new Error("hpa.tsv: missing utc_iso / current_replicas columns");
  return rows
    .map((row) => row.split("\t"))
    .filter((f) => /^\d+$/.test(f[ri] ?? ""))
    .map((f) => ({ t: epoch(f[ti]), replicas: Number(f[ri]) }));
}

/** Samples from prom-export.mjs's prometheus.json (hpa_current_replicas). */
export function samplesFromPrometheus(data) {
  const result = data?.series?.hpa_current_replicas?.result || [];
  return result.flatMap((series) => series.values.map(([t, v]) => ({ t: Number(t), replicas: Number(v) })));
}

/**
 * Largest sample value inside each level window, across every series.
 * @param {{level:number,start:number,end:number}[]} windows
 * @param {{t:number, value:number}[]} samples  epoch seconds
 * @returns {Map<number, number | null>} null = no sample in window
 */
export function maxByLevel(windows, samples) {
  const out = new Map();
  for (const w of windows) {
    const inside = samples.filter((s) => s.t >= w.start && s.t <= w.end && Number.isFinite(s.value));
    out.set(w.level, inside.length ? Math.max(...inside.map((s) => s.value)) : null);
  }
  return out;
}

/** RSS samples from prometheus.json's rss_bytes_by_pod, or null if the run has no such series (#45). */
export function rssSamplesFromPrometheus(data) {
  const series = data?.series?.rss_bytes_by_pod;
  if (!series) return null;
  return (series.result || []).flatMap((s) => s.values.map(([t, v]) => ({ t: Number(t), value: Number(v) })));
}
