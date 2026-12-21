#!/usr/bin/env node
// End-to-end wall-clock harness for issue #4 — times the real `root-ev`
// binary to convergence, N runs per thread count, and reports mean / stddev /
// min / max, peak RSS and speedup vs the 1-thread row. No hyperfine needed.
//
//   node solver/benches/bench.mjs [--runs 5] [--threads 1,2,4,8,12] [--input fixture|production]
//
//   --input fixture     benches/fixtures/bench-3bp.json on Qc9c4d (~10s @12t, ~75s @1t)
//   --input production  subgames-m87f/l1-sb-bb-p50-s975.json on Qc9c4d — the
//                       subgame carrying 72% of postflop traffic, 100% ranges.
//                       Minutes per run and GBs of RAM; use --runs 1-3.
//
// ALWAYS wrap in `caffeinate -i` on a laptop: a battery sleep mid-run turned
// a 12s solve into 607s and 1124s during the first baseline attempt.
// The 1-minute load average is printed per run: a run that starts with load
// above the core count is measuring the neighbours, not the solver.
//
// Build first: `cargo build --release` (this script does it for you).
// Thread count is set through RAYON_NUM_THREADS, which the solver's rayon
// global pool reads at start-up. Convergence time includes build + allocate +
// solve + export, i.e. exactly what one flop of the batch costs.

import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir, cpus, loadavg } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const solverDir = join(dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : dflt;
};
const runs = Number(opt("runs", "5"));
const threads = opt("threads", `1,${cpus().length}`).split(",").map(Number);
const input = opt("input", "fixture");
const INPUTS = {
  fixture: { flop: "Qc9c4d", cfg: "benches/fixtures/bench-3bp.json" },
  production: { flop: "Qc9c4d", cfg: "subgames-m87f/l1-sb-bb-p50-s975.json" },
};
const { flop, cfg } = INPUTS[input] ?? (() => { throw new Error(`unknown --input ${input}`); })();

const build = spawnSync("cargo", ["build", "--release", "--quiet"], { cwd: solverDir, stdio: "inherit" });
if (build.status !== 0) process.exit(build.status ?? 1);

const bin = join(solverDir, "target/release/root-ev");
const mean = (xs) => xs.reduce((a, b) => a + b, 0) / xs.length;
const sd = (xs) => {
  if (xs.length < 2) return 0;
  const m = mean(xs);
  return Math.sqrt(xs.reduce((a, b) => a + (b - m) ** 2, 0) / (xs.length - 1));
};

console.log(`root-ev ${input} (${cfg}, ${flop}), ${runs} run(s) per row`);
const rows = [];
let maxLoad = 0;
for (const t of threads) {
  const times = [];
  let rss = 0;
  for (let r = 0; r < runs; r++) {
    const out = mkdtempSync(join(tmpdir(), "potluck-bench-"));
    const load0 = loadavg()[0];
    if (load0 > cpus().length) maxLoad = Math.max(maxLoad, load0);
    const t0 = process.hrtime.bigint();
    // /usr/bin/time -l (macOS) reports peak RSS in bytes on stderr.
    const p = spawnSync("/usr/bin/time", ["-l", bin, flop, out, cfg], {
      cwd: solverDir,
      env: { ...process.env, RAYON_NUM_THREADS: String(t) },
      encoding: "utf8",
    });
    const secs = Number(process.hrtime.bigint() - t0) / 1e9;
    rmSync(out, { recursive: true, force: true });
    if (p.status !== 0) {
      console.error(p.stderr);
      process.exit(1);
    }
    const m = p.stderr.match(/(\d+)\s+maximum resident set size/);
    if (m) rss = Math.max(rss, Number(m[1]));
    times.push(secs);
    process.stderr.write(
      `  threads=${t} run ${r + 1}/${runs}: ${secs.toFixed(2)}s  (load1 at start ${load0.toFixed(1)})\n`,
    );
  }
  rows.push({ t, times, rss });
}

const base = rows.find((r) => r.t === 1);
console.log("\n| threads | mean (s) | stddev (s) | min | max | CV | peak RSS | speedup vs 1t |");
console.log("|---:|---:|---:|---:|---:|---:|---:|---:|");
for (const { t, times, rss } of rows) {
  const m = mean(times);
  const speed = base ? (mean(base.times) / m).toFixed(2) + "x" : "n/a";
  console.log(
    `| ${t} | ${m.toFixed(2)} | ${sd(times).toFixed(2)} | ${Math.min(...times).toFixed(2)} | ` +
      `${Math.max(...times).toFixed(2)} | ${((100 * sd(times)) / m).toFixed(1)}% | ` +
      `${rss ? (rss / 1e9).toFixed(2) + " GB" : "?"} | ${speed} |`,
  );
}
if (maxLoad > 0) {
  console.log(`\nWARNING: at least one run started with 1-min load ${maxLoad.toFixed(1)} > ${cpus().length} cores — treat multi-thread rows as contaminated.`);
}
