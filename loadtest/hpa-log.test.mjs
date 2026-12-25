// node --test loadtest/hpa-log.test.mjs
//
// Runs hpa-log.sh against a stub `kubectl` on PATH, so no cluster is needed.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), "hpa-log.sh");
const HEADER = "utc_iso\tcurrent_replicas\tdesired_replicas\tcpu_utilization_pct\tready_api_pods";
const ROW = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\t(\d+|NA)\t(\d+|NA)\t(\d+|NA)\t(\d+|NA)$/;

// The stub answers the three calls hpa-log.sh makes; anything else fails, so
// an unexpected kubectl call (e.g. a write) shows up as a test failure.
function stub({ context = "k3d-potluck", hpa = "2|3|85", ready = "2", failHpa = false } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "hpa-log-test-"));
  const path = join(dir, "kubectl");
  writeFileSync(
    path,
    `#!/usr/bin/env bash
case "$*" in
  "config current-context") printf '%s\\n' '${context}' ;;
  *"get hpa api"*) ${failHpa ? "echo boom >&2; exit 1" : `printf '${hpa}'`} ;;
  *"get deploy api"*) printf '${ready}' ;;
  *) echo "unexpected kubectl $*" >&2; exit 42 ;;
esac
`,
  );
  chmodSync(path, 0o755);
  return { PATH: `${dir}:${process.env.PATH}` };
}

function run(env) {
  return spawnSync("bash", [SCRIPT], {
    env: { ...process.env, INTERVAL_S: "0", TICKS: "3", ...env },
    encoding: "utf8",
  });
}

test("header then one timestamped row per tick", () => {
  const res = run(stub());
  assert.equal(res.status, 0, res.stderr);
  const lines = res.stdout.trimEnd().split("\n");
  assert.equal(lines[0], HEADER);
  assert.equal(lines.length, 4);
  for (const line of lines.slice(1)) {
    assert.match(line, ROW);
    assert.deepEqual(line.split("\t").slice(1), ["2", "3", "85", "2"]);
  }
});

test("missing values (HPA has no metrics yet, no ready pods) are NA, not blank", () => {
  const res = run(stub({ hpa: "|1|", ready: "" }));
  assert.equal(res.status, 0, res.stderr);
  const row = res.stdout.trimEnd().split("\n")[1];
  assert.match(row, ROW);
  assert.deepEqual(row.split("\t").slice(1), ["NA", "1", "NA", "NA"]);
});

test("a failed kubectl call writes an NA row and keeps logging", () => {
  const res = run(stub({ failHpa: true }));
  assert.equal(res.status, 0, res.stderr);
  const lines = res.stdout.trimEnd().split("\n");
  assert.equal(lines.length, 4);
  assert.deepEqual(lines[1].split("\t").slice(1, 4), ["NA", "NA", "NA"]);
});

test("refuses a non-local context and writes nothing", () => {
  for (const context of ["prod", "gke_potluck_us-east1_prod", "arn:aws:eks:x:cluster/prod"]) {
    const res = run(stub({ context }));
    assert.equal(res.status, 1, context);
    assert.match(res.stderr, /refusing/);
    assert.equal(res.stdout, "");
  }
});
