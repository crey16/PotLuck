#!/usr/bin/env node
// Accounts and access tokens for the LOCAL k3d load test (#21). Never a cloud
// cluster, never Supabase.
//
//   node loadtest/tokens/mint-local.mjs --count 200 [--ttl-hours 3]
//
// The local cluster has no Supabase Auth behind it, so this script plays the
// issuer's part, and nothing in the api changes:
//
//   1. Generates a fresh ES256 (P-256) key pair IN MEMORY. The private key is
//      never written anywhere and dies with this process; re-running makes a
//      new one and invalidates every earlier token.
//   2. Publishes the PUBLIC key as the `loadtest-jwks` ConfigMap, which
//      loadtest/k8s/issuer.yaml serves at /auth/v1/.well-known/jwks.json — the
//      path api/deps.py fetches from SUPABASE_URL. The api verifies signature,
//      audience ("authenticated") and expiry exactly as it does in production.
//   3. Inserts <count> synthetic auth.users rows into the in-cluster throwaway
//      Postgres (idempotent); the schema's own on_auth_user_created trigger
//      creates each profiles row, as Supabase's would.
//   4. Signs one access token per account and writes tokens/tokens.json
//      (git-ignored, mode 0600) in the shape lib/auth.js reads.
//
// Accounts are deterministic (loadtest-0001 … from a fixed namespace), so
// re-minting reuses the same rows. Refuses unless kubectl points at a local
// cluster and the api's DATABASE_URL names the in-cluster `postgres` Service.

import { execFileSync } from "node:child_process";
import { createHash, generateKeyPairSync, randomBytes, sign } from "node:crypto";
import { writeFileSync, chmodSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const NS = "potluck";
const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : fallback;
};
const COUNT = Number(opt("count", "200"));
const TTL_H = Number(opt("ttl-hours", "3"));
const OUT = opt("out", join(here, "tokens.json"));
if (!Number.isInteger(COUNT) || COUNT < 1 || COUNT > 5000) throw new Error("--count must be 1..5000");
if (!(TTL_H > 0 && TTL_H <= 12)) throw new Error("--ttl-hours must be in (0, 12]");

const kubectl = (argv, input) =>
  execFileSync("kubectl", argv, { input, encoding: "utf8", stdio: [input ? "pipe" : "ignore", "pipe", "inherit"] });

// ---- guards: local cluster, throwaway database
const ctx = kubectl(["config", "current-context"]).trim();
if (!/^(k3d-|kind-)|^(docker-desktop|minikube)$/.test(ctx)) {
  console.error(`refusing: kubectl context '${ctx}' does not look like a local cluster`);
  process.exit(1);
}
const dbUrl = Buffer.from(
  kubectl(["-n", NS, "get", "secret", "potluck-api", "-o", "jsonpath={.data.DATABASE_URL}"]),
  "base64",
).toString();
if (!/^postgresql:\/\/[^@]+@postgres:5432\//.test(dbUrl)) {
  console.error("refusing: the api's DATABASE_URL does not point at the in-cluster throwaway postgres");
  process.exit(1);
}

// ---- 1. key pair, in memory only
const { privateKey, publicKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
const kid = `loadtest-${randomBytes(6).toString("hex")}`;
const jwk = { ...publicKey.export({ format: "jwk" }), kid, alg: "ES256", use: "sig" };

// ---- 2. publish the public half
const cm = kubectl(
  ["-n", NS, "create", "configmap", "loadtest-jwks", "--from-file=jwks.json=/dev/stdin", "--dry-run=client", "-o", "yaml"],
  JSON.stringify({ keys: [jwk] }),
);
kubectl(["apply", "-f", "-"], cm);
// Restart the file server so it serves the new key now rather than after the
// kubelet's ConfigMap sync (~1 min). The api's PyJWKClient refetches the set
// when it meets an unknown kid.
kubectl(["-n", NS, "rollout", "restart", "deploy/loadtest-issuer"]);
kubectl(["-n", NS, "rollout", "status", "deploy/loadtest-issuer", "--timeout=90s"]);

// ---- 3. synthetic accounts
function accountId(n) {
  const h = createHash("sha256").update(`potluck-loadtest-account-${n}`).digest("hex");
  // Shape it as a v4 UUID (version and variant nibbles set).
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-${"89ab"[parseInt(h[16], 16) % 4]}${h.slice(17, 20)}-${h.slice(20, 32)}`;
}
const accounts = Array.from({ length: COUNT }, (_, i) => {
  const n = String(i + 1).padStart(4, "0");
  return { id: accountId(i + 1), email: `loadtest-${n}@potluck-loadtest.invalid`, username: `loadtest_${n}` };
});
const values = accounts
  .map((a) => `('${a.id}', '${a.email}', '{"username":"${a.username}","display_name":"Load test ${a.username.slice(9)}"}')`)
  .join(",\n");
const pod = kubectl(["-n", NS, "get", "pod", "-l", "app.kubernetes.io/name=postgres", "-o", "jsonpath={.items[0].metadata.name}"]).trim();
kubectl(
  ["-n", NS, "exec", "-i", pod, "--", "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", "potluck", "-d", "potluck"],
  `insert into auth.users (id, email, raw_user_meta_data) values\n${values}\non conflict (id) do nothing;\n`,
);

// ---- 4. tokens
const b64url = (buf) => Buffer.from(buf).toString("base64url");
const now = Math.floor(Date.now() / 1000);
const exp = now + Math.round(TTL_H * 3600);
const header = b64url(JSON.stringify({ alg: "ES256", typ: "JWT", kid }));
const tokens = accounts.map((a) => {
  const payload = b64url(
    JSON.stringify({
      iss: "http://loadtest-issuer:8080/auth/v1",
      sub: a.id,
      aud: "authenticated",
      role: "authenticated",
      email: a.email,
      iat: now,
      exp,
    }),
  );
  const signature = sign("sha256", Buffer.from(`${header}.${payload}`), { key: privateKey, dsaEncoding: "ieee-p1363" });
  return { user_id: a.id, access_token: `${header}.${payload}.${b64url(signature)}`, expires_at: exp };
});
writeFileSync(OUT, JSON.stringify({ project_ref: "local-k3d-loadtest", tokens }) + "\n", { mode: 0o600 });
chmodSync(OUT, 0o600);
console.log(`${COUNT} accounts in the throwaway database; tokens (kid ${kid}, expire ${new Date(exp * 1000).toISOString()}) → ${OUT}`);
