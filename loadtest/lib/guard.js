// Target guard: decides whether a BASE_URL may receive load.
//
// Pure ES module with no k6 imports, so k6 (lib/config.js) and plain Node
// (lib/guard.test.mjs, tokens/provision.mjs) run the exact same rule.
//
// The rule (issue #21, CLAUDE.md): production is never a load-test target.
// Production is the free-tier Supabase project behind the Vercel deploy; it
// pauses on inactivity, has the smallest connection limits, and holds real
// users' data.
//
//   1. The production hostnames are refused unconditionally. There is no
//      override, because there is no legitimate reason to load them.
//   2. Any other *.vercel.app host (a preview deploy) is refused unless
//      LOADTEST_ALLOW_VERCEL_HOST names that exact hostname. A preview of
//      this repo shares production's env vars by default — i.e. production's
//      database — so the override exists only for a preview whose env was
//      deliberately pointed at a test project.
//   3. Hosts listed in LOADTEST_EXTRA_FORBIDDEN_HOSTS (comma-separated) are
//      refused unconditionally, for custom production domains added later.
//   4. Any Supabase host (*.supabase.co, *.supabase.com, *.supabase.in) is
//      refused unconditionally. The load test targets the API, never a
//      database or auth service directly, and the only Supabase project this
//      repo talks to is production.

export const PRODUCTION_HOSTS = Object.freeze([
  "potluck-poker.vercel.app",
  // The pre-rebrand URL. It redirects to production, and a load tester
  // follows redirects.
  "hcwk-wizard.vercel.app",
]);

export const SUPABASE_DOMAINS = Object.freeze(["supabase.co", "supabase.com", "supabase.in"]);

export const OVERRIDE_ENV = "LOADTEST_ALLOW_VERCEL_HOST";
export const EXTRA_FORBIDDEN_ENV = "LOADTEST_EXTRA_FORBIDDEN_HOSTS";

function hostnameOf(baseUrl) {
  // k6's goja runtime has no WHATWG URL, so parse by hand. Only scheme and
  // host matter here.
  const match = /^(https?):\/\/([^/?#]+)/i.exec(String(baseUrl || "").trim());
  if (!match) return null;
  let host = match[2].toLowerCase();
  const at = host.lastIndexOf("@");
  if (at >= 0) host = host.slice(at + 1); // userinfo@host
  if (host.startsWith("[")) return host.slice(0, host.indexOf("]") + 1); // IPv6
  host = host.replace(/:\d+$/, ""); // port
  return host.replace(/\.$/, ""); // trailing-dot FQDN form
}

/**
 * @param {string} baseUrl
 * @param {Record<string, string | undefined>} env
 * @returns {{ ok: true, host: string } | { ok: false, host: string | null, reason: string }}
 */
export function checkTarget(baseUrl, env = {}) {
  const host = hostnameOf(baseUrl);
  // Percent-encoding and empty labels are not hostnames any resolver would
  // use, but they would slip past the suffix checks below ("abc.supabase.co%2e"
  // does not end with ".supabase.co"). Refuse rather than try to normalise.
  if (host && !host.startsWith("[") && (host.includes("%") || host.includes("..") || host.endsWith(".") || !/^[a-z0-9.-]+$/.test(host))) {
    return {
      ok: false,
      host,
      reason:
        `BASE_URL host ${JSON.stringify(host)} is not a plain hostname (percent-encoding, ` +
        "empty labels or unusual characters). Use the literal host, e.g. http://localhost:8088.",
    };
  }
  if (!host) {
    return {
      ok: false,
      host: null,
      reason:
        `BASE_URL ${JSON.stringify(baseUrl)} is not an http(s) URL. ` +
        "Set BASE_URL to the API origin under test, e.g. http://localhost:8813.",
    };
  }

  if (PRODUCTION_HOSTS.includes(host)) {
    return {
      ok: false,
      host,
      reason:
        `${host} is PotLuck production. Production is never a load-test target: ` +
        "it runs on the free-tier Supabase project that holds real users' data. " +
        "There is no override for this host. Point BASE_URL at the local k3d cluster " +
        "(http://localhost:8088, its throwaway Postgres and stand-in issuer — loadtest/EXPLAINER.md).",
    };
  }

  const supabase = SUPABASE_DOMAINS.find((domain) => host === domain || host.endsWith(`.${domain}`));
  if (supabase) {
    return {
      ok: false,
      host,
      reason:
        `${host} is a Supabase host. A load test targets the PotLuck API, never ` +
        "Supabase directly, and this repo's Supabase project is production. " +
        "There is no override for this host.",
    };
  }

  const extra = String(env[EXTRA_FORBIDDEN_ENV] || "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
  if (extra.includes(host)) {
    return {
      ok: false,
      host,
      reason: `${host} is listed in ${EXTRA_FORBIDDEN_ENV}; refusing to load it.`,
    };
  }

  if (host === "vercel.app" || host.endsWith(".vercel.app")) {
    const allowed = String(env[OVERRIDE_ENV] || "").trim().toLowerCase();
    if (allowed !== host) {
      return {
        ok: false,
        host,
        reason:
          `${host} is a Vercel deployment. Vercel previews inherit production's ` +
          "environment — production's database — unless someone changed it, and " +
          "a Vercel function is not the deployment #21 measures (the cluster is). " +
          `If this preview really is wired to a test Supabase project, set ` +
          `${OVERRIDE_ENV}=${host} to confirm that exact host.`,
      };
    }
  }

  return { ok: true, host };
}
