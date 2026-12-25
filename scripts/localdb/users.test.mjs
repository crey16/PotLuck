// users.mjs against a fake GoTrue admin API: reruns must never rotate
// passwords; only LOCALDB_ROTATE=1 (reset.sh) may.
//   node --test scripts/localdb/users.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const USERS_MJS = join(dirname(fileURLToPath(import.meta.url)), "users.mjs");

function fakeAuth() {
  const users = new Map(); // email -> {id, password}
  const calls = [];
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      calls.push(`${req.method} ${req.url.split("?")[0]}`);
      const json = body ? JSON.parse(body) : {};
      res.setHeader("content-type", "application/json");
      if (req.method === "GET") {
        return res.end(JSON.stringify({ users: [...users].map(([email, u]) => ({ email, id: u.id })) }));
      }
      if (req.method === "POST") {
        const id = `id-${users.size + 1}`;
        users.set(json.email, { id, password: json.password });
        return res.end(JSON.stringify({ id }));
      }
      if (req.method === "PUT") {
        const id = req.url.split("/").pop();
        for (const u of users.values()) if (u.id === id) u.password = json.password;
        return res.end("{}");
      }
      res.statusCode = 404;
      res.end("{}");
    });
  });
  return new Promise((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve({ server, users, calls, url: `http://127.0.0.1:${server.address().port}` })),
  );
}

function run(env) {
  return new Promise((resolve) => {
    const p = spawn(process.execPath, [USERS_MJS], { env: { ...process.env, ...env } });
    let out = "";
    p.stdout.on("data", (d) => (out += d));
    p.stderr.on("data", (d) => (out += d));
    p.on("close", (code) => resolve({ code, out }));
  });
}

const read = (f) => readFileSync(f, "utf8");

test("first run creates both users; reruns change nothing; rotate changes passwords", async () => {
  const auth = await fakeAuth();
  const file = join(mkdtempSync(join(tmpdir(), "localdb-users-")), "users.env");
  const env = { LOCALDB_SUPABASE_URL: auth.url, LOCALDB_SERVICE_ROLE_KEY: "k", LOCALDB_USERS_FILE: file };
  try {
    let r = await run(env);
    assert.equal(r.code, 0, r.out);
    assert.equal(auth.users.size, 2);
    const first = read(file);
    assert.match(first, /LOCALDB_PLAYER1_PASSWORD=local-/);
    assert.equal(statSync(file).mode & 0o777, 0o600);
    assert.equal(auth.users.get("player1@potluck.local").password, first.match(/PLAYER1_PASSWORD=(.*)/)[1]);
    assert.doesNotMatch(r.out, /local-[A-Za-z0-9_-]{6,}/, "passwords are never printed");

    auth.calls.length = 0;
    r = await run(env);
    assert.equal(r.code, 0, r.out);
    assert.equal(read(file), first, "rerun keeps the users file byte-for-byte");
    assert.deepEqual(auth.calls.filter((c) => c !== "GET /auth/v1/admin/users"), [], "rerun makes no writes");

    r = await run({ ...env, LOCALDB_ROTATE: "1" });
    assert.equal(r.code, 0, r.out);
    const rotated = read(file);
    assert.notEqual(rotated, first);
    assert.equal(auth.users.get("player1@potluck.local").password, rotated.match(/PLAYER1_PASSWORD=(.*)/)[1]);
  } finally {
    auth.server.close();
  }
});

test("users missing from the DB are recreated with the stored passwords", async () => {
  const auth = await fakeAuth();
  const file = join(mkdtempSync(join(tmpdir(), "localdb-users-")), "users.env");
  writeFileSync(file, "LOCALDB_PLAYER1_PASSWORD=keep-one\nLOCALDB_PLAYER2_PASSWORD=keep-two\n", { mode: 0o600 });
  try {
    const r = await run({ LOCALDB_SUPABASE_URL: auth.url, LOCALDB_SERVICE_ROLE_KEY: "k", LOCALDB_USERS_FILE: file });
    assert.equal(r.code, 0, r.out);
    assert.equal(auth.users.get("player1@potluck.local").password, "keep-one");
    assert.equal(auth.users.get("player2@potluck.local").password, "keep-two");
  } finally {
    auth.server.close();
  }
});

test("an existing user with no stored password gets one (once), not on every run", async () => {
  const auth = await fakeAuth();
  auth.users.set("player1@potluck.local", { id: "id-x", password: "unknown" });
  const file = join(mkdtempSync(join(tmpdir(), "localdb-users-")), "users.env");
  const env = { LOCALDB_SUPABASE_URL: auth.url, LOCALDB_SERVICE_ROLE_KEY: "k", LOCALDB_USERS_FILE: file };
  try {
    let r = await run(env);
    assert.equal(r.code, 0, r.out);
    const pw = read(file).match(/PLAYER1_PASSWORD=(.*)/)[1];
    assert.equal(auth.users.get("player1@potluck.local").password, pw);
    auth.calls.length = 0;
    r = await run(env);
    assert.ok(!auth.calls.some((c) => c.startsWith("PUT")), "second run does not reset it again");
  } finally {
    auth.server.close();
  }
});

test("refuses a non-loopback URL", async () => {
  const r = await run({ LOCALDB_SUPABASE_URL: "https://db.example.com", LOCALDB_SERVICE_ROLE_KEY: "k", LOCALDB_USERS_FILE: "/dev/null" });
  assert.equal(r.code, 2);
});
