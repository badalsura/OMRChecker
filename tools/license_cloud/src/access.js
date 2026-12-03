// Cloudflare Access check, done inside the Worker as well as at the edge.
//
// Access puts a signed JWT in the Cf-Access-Jwt-Assertion header of every
// request it lets through. Cloudflare's docs say to validate it in the Worker:
// if Access were ever switched off, or someone reached the Worker another way,
// this still refuses. Fails closed: no config means no entry.

let jwksCache = { url: "", at: 0, keys: [] };
const JWKS_TTL_MS = 10 * 60 * 1000;

function b64urlBytes(text) {
  const b64 = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  const bin = atob(b64);
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
}

function b64urlJson(text) {
  return JSON.parse(new TextDecoder().decode(b64urlBytes(text)));
}

export function teamOrigin(env) {
  let domain = String(env.TEAM_DOMAIN || "").trim().replace(/\/+$/, "");
  // https only; plain http is accepted for a local test server alone
  if (domain && !/^https:\/\//.test(domain) && !/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(domain)) {
    domain = "https://" + domain.replace(/^[a-z]+:\/\//i, "");
  }
  return domain;
}

async function signingKeys(team, fetchImpl, force) {
  const url = `${team}/cdn-cgi/access/certs`;
  if (!force && jwksCache.url === url && Date.now() - jwksCache.at < JWKS_TTL_MS) return jwksCache.keys;
  const res = await fetchImpl(url);
  if (!res.ok) throw new Error(`Could not fetch Access keys (${res.status})`);
  const body = await res.json();
  jwksCache = { url, at: Date.now(), keys: Array.isArray(body.keys) ? body.keys : [] };
  return jwksCache.keys;
}

/**
 * Returns { ok: true, email } or { ok: false, status, message }.
 * env: TEAM_DOMAIN (https://<team>.cloudflareaccess.com), POLICY_AUD (the
 * Access application's AUD tag), ALLOWED_EMAILS (comma list, optional but
 * recommended: a second lock if the Access policy is ever widened).
 */
export async function checkAccess(request, env, fetchImpl = fetch) {
  const team = teamOrigin(env);
  const aud = String(env.POLICY_AUD || "").trim();
  if (!team || !aud) {
    return { ok: false, status: 503, message: "Access is not configured yet: set TEAM_DOMAIN and POLICY_AUD (see tools/license_cloud/README.md)." };
  }
  const token = request.headers.get("cf-access-jwt-assertion");
  if (!token) return { ok: false, status: 403, message: "Sign in through Cloudflare Access." };

  const parts = token.split(".");
  if (parts.length !== 3) return { ok: false, status: 403, message: "Bad Access token." };
  let header, claims;
  try {
    header = b64urlJson(parts[0]);
    claims = b64urlJson(parts[1]);
  } catch {
    return { ok: false, status: 403, message: "Bad Access token." };
  }
  if (header.alg !== "RS256") return { ok: false, status: 403, message: "Bad Access token." };

  let keys = await signingKeys(team, fetchImpl, false);
  let jwk = keys.find((k) => k.kid === header.kid);
  if (!jwk) {
    keys = await signingKeys(team, fetchImpl, true); // keys rotate
    jwk = keys.find((k) => k.kid === header.kid);
  }
  if (!jwk) return { ok: false, status: 403, message: "Access token signed by an unknown key." };

  const key = await crypto.subtle.importKey(
    "jwk",
    { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: "RS256", ext: true },
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  const valid = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64urlBytes(parts[2]), signed);
  if (!valid) return { ok: false, status: 403, message: "Access token signature is invalid." };

  const now = Math.floor(Date.now() / 1000);
  const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== team) return { ok: false, status: 403, message: "Access token is for another team." };
  if (!audiences.includes(aud)) return { ok: false, status: 403, message: "Access token is for another application." };
  if (typeof claims.exp !== "number" || claims.exp < now - 30) return { ok: false, status: 403, message: "Access session expired: reload the page." };
  if (typeof claims.nbf === "number" && claims.nbf > now + 30) return { ok: false, status: 403, message: "Access token not valid yet." };

  const email = String(claims.email || "").toLowerCase();
  const allowed = String(env.ALLOWED_EMAILS || "")
    .split(",")
    .map((e) => e.trim().toLowerCase())
    .filter(Boolean);
  if (allowed.length && !allowed.includes(email)) {
    return { ok: false, status: 403, message: "This account may not issue licenses." };
  }
  return { ok: true, email };
}

// For tests
export function _resetAccessCache() {
  jwksCache = { url: "", at: 0, keys: [] };
}
