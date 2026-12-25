// Ensure the two LOCAL test users exist, via the local GoTrue admin API.
// Run through users.sh, which guards the target first. Passwords live in the
// shared users file (~/.potluck-localdb/users.env, mode 600; each worktree's
// .env.localdev.users links to it). A rerun never changes a password: users
// that exist are left alone, missing ones are created with the stored
// password. Only LOCALDB_ROTATE=1 (reset.sh) generates new passwords.
import { randomBytes } from "node:crypto";
import { existsSync, readFileSync, writeFileSync, renameSync, chmodSync } from "node:fs";

const base = process.env.LOCALDB_SUPABASE_URL;
const key = process.env.LOCALDB_SERVICE_ROLE_KEY;
const file = process.env.LOCALDB_USERS_FILE;
const rotate = process.env.LOCALDB_ROTATE === "1";

const host = new URL(base).hostname.replace(/^\[|\]$/g, "");
if (!["127.0.0.1", "localhost", "::1"].includes(host)) {
  console.error("localdb users: REFUSED: SUPABASE_URL is not loopback");
  process.exit(2);
}

const stored = {};
if (existsSync(file)) {
  for (const line of readFileSync(file, "utf8").split("\n")) {
    const m = line.match(/^([A-Z0-9_]+)=(.*)$/);
    if (m) stored[m[1]] = m[2];
  }
}

const users = [1, 2].map((n) => {
  const kept = rotate ? undefined : stored[`LOCALDB_PLAYER${n}_PASSWORD`];
  return {
    n,
    username: `player${n}`,
    email: `player${n}@potluck.local`,
    kept: Boolean(kept),
    password: kept || `local-${randomBytes(9).toString("base64url")}`,
  };
});

const headers = { apikey: key, authorization: `Bearer ${key}`, "content-type": "application/json" };

async function call(method, path, body) {
  const res = await fetch(`${base}/auth/v1${path}`, { method, headers, body: body && JSON.stringify(body) });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status}: ${text.slice(0, 200)}`);
  return text ? JSON.parse(text) : {};
}

const list = await call("GET", "/admin/users?per_page=1000");
const existing = new Map((list.users || []).map((u) => [u.email, u.id]));

for (const u of users) {
  const id = existing.get(u.email);
  if (id && u.kept) {
    console.log(`localdb users: ${u.email} exists, password unchanged`);
  } else if (id) {
    await call("PUT", `/admin/users/${id}`, { password: u.password, email_confirm: true });
    console.log(`localdb users: ${u.email} exists, password ${rotate ? "rotated" : "set (none was stored)"}`);
  } else {
    await call("POST", "/admin/users", {
      email: u.email,
      password: u.password,
      email_confirm: true,
      user_metadata: { username: u.username, display_name: `Player ${u.n}` },
    });
    console.log(`localdb users: created ${u.email}`);
  }
}

const out = [
  "# LOCAL test users only (scripts/localdb/users.mjs). Git-ignored. Never valid in production.",
  ...users.flatMap((u) => [`LOCALDB_PLAYER${u.n}_EMAIL=${u.email}`, `LOCALDB_PLAYER${u.n}_PASSWORD=${u.password}`]),
  "",
].join("\n");
const before = existsSync(file) ? readFileSync(file, "utf8") : null;
if (out !== before) {
  // Write then rename, so a worktree reading through its symlink never sees half a file.
  const tmp = `${file}.tmp-${process.pid}`;
  writeFileSync(tmp, out, { mode: 0o600 });
  chmodSync(tmp, 0o600);
  renameSync(tmp, file);
}
console.log(`localdb users: credentials in ${file}`);
