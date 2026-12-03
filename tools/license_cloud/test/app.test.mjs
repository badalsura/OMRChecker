// Route-level tests: Access JWT check, issue, inspect, KV log and revocations.
// Run: node --test tools/license_cloud/test/*.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHandler, _resetKeyCache } from "../src/app.js";
import { _resetAccessCache } from "../src/access.js";

const TEAM = "https://acme.cloudflareaccess.com";
const AUD = "aud-tag-123";
const ORIGIN = "https://omr-license-issuer.example.workers.dev";

const b64url = (bytes) => Buffer.from(bytes).toString("base64url");

const accessKeys = await crypto.subtle.generateKey(
  { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
  true, ["sign", "verify"]);
const accessJwk = { ...(await crypto.subtle.exportKey("jwk", accessKeys.publicKey)), kid: "k1" };

async function jwt(claims, { kid = "k1", key = accessKeys.privateKey } = {}) {
  const head = b64url(JSON.stringify({ alg: "RS256", kid, typ: "JWT" }));
  const body = b64url(JSON.stringify(claims));
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(`${head}.${body}`));
  return `${head}.${body}.${b64url(sig)}`;
}
const now = () => Math.floor(Date.now() / 1000);
const goodClaims = () => ({ iss: TEAM, aud: [AUD], email: "badal@example.com", exp: now() + 600, iat: now() });

const signingKey = await crypto.subtle.generateKey(
  { name: "RSA-PSS", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
const pkcs8 = Buffer.from(await crypto.subtle.exportKey("pkcs8", signingKey.privateKey)).toString("base64");
const PEM = `-----BEGIN PRIVATE KEY-----\n${pkcs8.match(/.{1,64}/g).join("\n")}\n-----END PRIVATE KEY-----\n`;

class MemoryKV {
  constructor() { this.data = new Map(); }
  async get(k) { return this.data.has(k) ? this.data.get(k).value : null; }
  async put(k, value, opts = {}) { this.data.set(k, { value, metadata: opts.metadata }); }
  async delete(k) { this.data.delete(k); }
  async list({ prefix = "" } = {}) {
    const keys = [...this.data.keys()].filter((k) => k.startsWith(prefix)).sort()
      .map((name) => ({ name, metadata: this.data.get(name).metadata }));
    return { keys, list_complete: true };
  }
}

const fetchImpl = async (url) => {
  assert.equal(String(url), `${TEAM}/cdn-cgi/access/certs`);
  return new Response(JSON.stringify({ keys: [accessJwk] }));
};

function env(extra = {}) {
  return { TEAM_DOMAIN: TEAM, POLICY_AUD: AUD, ALLOWED_EMAILS: "Badal@example.com", LICENSE_PRIVATE_KEY: PEM, LICENSES: new MemoryKV(), PUBLIC_CHECK: "false", ...extra };
}

async function call(handler, e, path, { method = "GET", body, token, origin = ORIGIN, type = "application/json" } = {}) {
  const headers = {};
  if (token !== null) headers["cf-access-jwt-assertion"] = token ?? (await jwt(goodClaims()));
  if (body !== undefined) headers["content-type"] = type;
  if (origin) headers.origin = origin;
  const res = await handler(new Request(ORIGIN + path, { method, headers, body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body) }), e);
  const text = await res.text();
  let data; try { data = JSON.parse(text); } catch { data = text; }
  return { status: res.status, data, headers: res.headers };
}

const handler = createHandler({ "/": { body: "<html>", headers: { "content-type": "text/html" } } }, { fetchImpl });

test("Access: no token, bad token, wrong aud/iss/email/expiry, unconfigured are refused", async () => {
  _resetAccessCache();
  const e = env();
  assert.equal((await call(handler, e, "/", { token: null })).status, 403);
  assert.equal((await call(handler, e, "/", { token: "a.b.c" })).status, 403);
  assert.equal((await call(handler, e, "/", { token: await jwt({ ...goodClaims(), aud: ["other"] }) })).status, 403);
  assert.equal((await call(handler, e, "/", { token: await jwt({ ...goodClaims(), iss: "https://evil.cloudflareaccess.com" }) })).status, 403);
  assert.equal((await call(handler, e, "/", { token: await jwt({ ...goodClaims(), email: "someone@else.com" }) })).status, 403);
  assert.equal((await call(handler, e, "/", { token: await jwt({ ...goodClaims(), exp: now() - 3600 }) })).status, 403);
  const forged = await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign"]);
  assert.equal((await call(handler, e, "/", { token: await jwt(goodClaims(), { key: forged.privateKey }) })).status, 403);
  assert.equal((await call(handler, env({ POLICY_AUD: "" }), "/")).status, 503);
  const ok = await call(handler, e, "/");
  assert.equal(ok.status, 200);
  assert.equal(ok.data, "<html>");
});

test("issue, then inspect, list, re-download", async () => {
  _resetKeyCache();
  const e = env();
  const st = await call(handler, e, "/api/state");
  assert.equal(st.data.key_loaded, true);
  assert.match(st.data.key_fingerprint, /^[0-9a-f]{64}$/);
  assert.equal(st.data.user, "badal@example.com");

  const issued = await call(handler, e, "/api/issue", { method: "POST", body: {
    customer: "Acme", request: "Request code: OMR1-AERUK-Z4JVP-G66AJ-DIVTY-TK6N5-5J5W\nComputer: LAB-1", seats: 2 } });
  assert.equal(issued.status, 200, JSON.stringify(issued.data));
  assert.equal(issued.data.machine_name, "LAB-1");
  assert.equal(issued.data.logged, true);
  const id = issued.data.document.payload.license_id;

  const insp = await call(handler, e, "/api/inspect", { method: "POST", body: { text: issued.data.text } });
  assert.equal(insp.data.signature_ok, true);
  assert.equal(insp.data.revoked, false);

  const tampered = JSON.parse(issued.data.text);
  tampered.payload.seats = 50;
  const bad = await call(handler, e, "/api/inspect", { method: "POST", body: { text: JSON.stringify(tampered) } });
  assert.equal(bad.data.signature_ok, false);

  const list = await call(handler, e, "/api/issued");
  assert.equal(list.data.items.length, 1);
  assert.equal(list.data.items[0].customer, "Acme");
  assert.equal(list.data.items[0].machine_name, "LAB-1");
  const again = await call(handler, e, "/api/issued/" + id);
  assert.equal(again.data.text, issued.data.text);

  const dup = await call(handler, e, "/api/issue", { method: "POST", body: { customer: "B", floating: true, license_id: id } });
  assert.equal(dup.status, 409);
});

test("bad input gives a 400 with a reason, nothing is logged", async () => {
  const e = env();
  for (const body of [
    { customer: "", floating: true },
    { customer: "A" },
    { customer: "A", request: "OMR1-AERUK-Z4JVQ-G66AJ-DIVTY-TK6N5-5J5W" },
    { customer: "A", floating: true, seats: 0 },
    { customer: "A", floating: true, expires: "2027-02-30" },
    { customer: "A", floating: true, features: "core,<script>" },
  ]) {
    const r = await call(handler, e, "/api/issue", { method: "POST", body });
    assert.equal(r.status, 400, JSON.stringify(body));
    assert.ok(r.data.detail);
  }
  assert.equal((await e.LICENSES.list({ prefix: "issued:" })).keys.length, 0);
});

test("cross-site and non-JSON POSTs are refused", async () => {
  const e = env();
  assert.equal((await call(handler, e, "/api/issue", { method: "POST", body: { customer: "A", floating: true }, origin: "https://evil.example" })).status, 403);
  assert.equal((await call(handler, e, "/api/issue", { method: "POST", body: "customer=A", type: "text/plain" })).status, 400);
});

test("revoke, list, restore; public /check off by default and on when enabled", async () => {
  const e = env();
  assert.equal((await call(handler, e, "/api/revocations", { method: "POST", body: { license_id: "abc123", reason: "refund" } })).status, 200);
  const list = await call(handler, e, "/api/revocations");
  assert.equal(list.data.revoked.abc123.reason, "refund");
  assert.equal((await call(handler, e, "/api/revocations", { method: "POST", body: { license_id: "../x" } })).status, 400);

  const check = (ev, id) => handler(new Request(ORIGIN + "/check", { method: "POST", body: JSON.stringify({ license_id: id, machine: null, product: "OMRChecker" }) }), ev);
  assert.equal((await check(e, "abc123")).status, 404);
  const on = { ...e, PUBLIC_CHECK: "true" };
  assert.deepEqual(await (await check(on, "abc123")).json(), { revoked: true });
  assert.deepEqual(await (await check(on, "zzz")).json(), { revoked: false });

  assert.equal((await call(handler, e, "/api/revocations/abc123", { method: "DELETE" })).status, 200);
  assert.deepEqual(await (await check(on, "abc123")).json(), { revoked: false });
});

test("no key uploaded: state says so, issue is 503", async () => {
  _resetKeyCache();
  const e = env({ LICENSE_PRIVATE_KEY: undefined });
  assert.equal((await call(handler, e, "/api/state")).data.key_loaded, false);
  assert.equal((await call(handler, e, "/api/issue", { method: "POST", body: { customer: "A", floating: true } })).status, 503);
});
