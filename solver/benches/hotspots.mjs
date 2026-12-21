#!/usr/bin/env node
// Summarise a macOS `sample` report into a hotspot table.
//
//   node solver/benches/hotspots.mjs <root-ev.*.sample.txt> [topN=20] [--folded out.folded]
//
// --folded writes a collapsed-stack file (busy samples only, frames
// demangled and de-genericised) that `inferno-flamegraph` turns into a
// correct SVG.
//
// Parses the `sample` text directly rather than a collapsed-stack file:
// `inferno-collapse-sample` dropped ~92% of samples on these deep recursive
// rayon stacks (21,924 of ~262,000 on the 1-thread profile), so a flamegraph
// built from it under-represents the leaves badly. Treat any SVG from it as a
// picture of the SHAPE of the tree, not of the proportions.
//
//   self%  = from `sample`'s own "Sort by top of stack" table (exact).
//   total% = inclusive, from the call graph, counted once per stack path
//            (an outer occurrence of a recursive function shadows the inner
//            ones). `sample` caps printed depth, so inclusive numbers for
//            functions that only appear very deep are lower bounds.
//
// Denominator = BUSY samples: all samples minus the ones whose leaf is a
// parked/waiting frame (the main thread blocked on the rayon pool, idle
// workers). The idle share is printed separately — at N threads it is the
// parallel slack.

import { readFileSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";

const [path, topArg] = process.argv.slice(2);
if (!path) {
  console.error("usage: hotspots.mjs <sample.txt> [topN]");
  process.exit(2);
}
const top = Number(topArg && !topArg.startsWith("--") ? topArg : 20);
const text = readFileSync(path, "utf8");

// Demangle with `rustfilt` (cargo install rustfilt) in one batch, then strip
// generic arguments and crate hashes so every monomorphisation / recursion
// level of a function collapses into one row. Without rustfilt the raw
// mangled names are shown.
const demangled = new Map();
function demangleAll(syms) {
  const todo = [...new Set(syms)].filter((x) => /^_R|^_ZN/.test(x) && !demangled.has(x));
  if (!todo.length) return;
  const home = process.env.HOME ?? "";
  for (const bin of ["rustfilt", `${home}/.cargo/bin/rustfilt`]) {
    const r = spawnSync(bin, [], { input: todo.join("\n") + "\n", encoding: "utf8" });
    if (r.status === 0) {
      r.stdout.split("\n").forEach((d, i) => i < todo.length && demangled.set(todo[i], d));
      return;
    }
  }
}
function pretty(sym) {
  let d = demangled.get(sym) ?? sym;
  // strip generic args <...> (nested), closure markers and [hash] suffixes
  let prev;
  do {
    prev = d;
    d = d.replace(/<[^<>]*>/g, "");
  } while (d !== prev);
  return d.replace(/\[[0-9a-f]+\]/g, "").replace(/::\{closure#\d+\}/g, "::{closure}").replace(/::h[0-9a-f]{16}$/, "");
}

demangleAll([...text.matchAll(/\b(_R[0-9A-Za-z_$.]+|_ZN[0-9A-Za-z_$.]+)/g)].map((m) => m[1]));

const IDLE =
  /^(__psynch_cvwait|__workq_kernreturn|__semwait_signal|__ulock_wait2?|swtch_pri|mach_msg2_trap|thread_start|start_wqthread|__psynch_mutexwait)$/;

// --- self time: "Sort by top of stack, same collapsed (when >= 5):"
const selfStart = text.indexOf("Sort by top of stack");
const selfLines = text.slice(selfStart).split("\n").slice(1);
const self = new Map();
let total = 0;
let idle = 0;
for (const line of selfLines) {
  const m = line.match(/^\s+(\S.*?)\s+\(in ([^)]+)\)\s+(\d+)\s*$/);
  if (!m) {
    if (line.trim() === "" && self.size) break;
    continue;
  }
  const [, sym, lib, nStr] = m;
  const n = Number(nStr);
  total += n;
  if (IDLE.test(sym)) idle += n;
  const key = lib === "root-ev" ? pretty(sym) : `${sym} [${lib}]`;
  self.set(key, (self.get(key) ?? 0) + n);
}
const busy = total - idle;

// --- inclusive time from the call graph
const graph = text.slice(text.indexOf("Call graph:"), selfStart).split("\n");
const incl = new Map();
const stack = []; // [{col, key, n, childN}]
const folded = new Map(); // "a;b;c" -> self samples (busy only)
const flush = (node) => {
  // a node's self samples = its count minus what its printed children account for
  const selfN = node.n - node.childN;
  if (selfN > 0 && node.key && !node.idle) {
    // rayon fork-join plumbing sits between every recursion level; drop it
    // from the folded paths so the flamegraph shows the solver's own frames
    const path = stack.map((s) => s.key).concat(node.key)
      .filter((k) => k && !/^(rayon|rayon_core|core::ops|std::panicking|std::panic|core::panic)/.test(k))
      .join(";");
    folded.set(path, (folded.get(path) ?? 0) + selfN);
  }
};
for (const line of graph) {
  const m = line.match(/^([\s+!:|]*?)(\d+) (\S+)/);
  if (!m) continue;
  const col = m[1].length;
  const n = Number(m[2]);
  const sym = m[3];
  while (stack.length && stack[stack.length - 1].col >= col) flush(stack.pop());
  if (stack.length) stack[stack.length - 1].childN += n;
  const key = sym.startsWith("Thread_") ? null : pretty(sym);
  if (IDLE.test(sym)) {
    // parked time is not work: take it back out of every ancestor
    for (const k of new Set(stack.map((s) => s.key).filter(Boolean))) incl.set(k, (incl.get(k) ?? 0) - n);
  } else if (key && !stack.some((s) => s.key === key)) incl.set(key, (incl.get(key) ?? 0) + n);
  stack.push({ col, key, n, childN: 0, idle: IDLE.test(sym) });
}
while (stack.length) flush(stack.pop());

// Optional: write a correct collapsed-stack file for `inferno-flamegraph`.
const foldedOut = process.argv.indexOf("--folded");
if (foldedOut > 0) {
  const out = [...folded.entries()].map(([k, n]) => `${k} ${n}`).join("\n") + "\n";
  writeFileSync(process.argv[foldedOut + 1], out);
  const sum = [...folded.values()].reduce((a, b) => a + b, 0);
  console.error(`folded: ${folded.size} stacks, ${sum} busy samples -> ${process.argv[foldedOut + 1]}`);
}

const pct = (x) => ((100 * x) / busy).toFixed(1).padStart(5);
console.log(`\n${total} samples, ${busy} busy (${((100 * idle) / total).toFixed(1)}% parked/idle leaf frames excluded)\n`);
console.log("| self% | total% | function |");
console.log("|---:|---:|---|");
[...self.entries()]
  .filter(([k]) => !IDLE.test(k.split(" ")[0]))
  .sort((a, b) => b[1] - a[1])
  .slice(0, top)
  .forEach(([k, n]) => console.log(`| ${pct(n)} | ${incl.has(k) ? pct(incl.get(k)) : "    ?"} | \`${k}\` |`));

const malloc = [...self.entries()]
  .filter(([k]) => /libsystem_malloc|DYLD-STUB\$\$(free|malloc)|_platform_memset/.test(k))
  .reduce((a, [, n]) => a + n, 0);
console.log(`\nallocator + memset (self, summed): ${pct(malloc)}%`);
console.log("\nInclusive, solver frames:");
[...incl.entries()]
  .filter(([k]) => /solve|evaluat|exploit|best_cfv|regret|alloc|build|ActionTree|with_config|expected_values/.test(k))
  .sort((a, b) => b[1] - a[1])
  .slice(0, top)
  .forEach(([k, n]) => console.log(`  ${pct(n)}%  ${k}`));
