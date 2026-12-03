// Routes for the cloud License Issuer. worker.js wires in the static assets;
// tests import createHandler() directly.

import { checkAccess } from "./access.js";
import {
  InputError,
  importPrivateKey,
  issueLicense,
  licenseFileText,
  licenseFilename,
  publicKeyFingerprint,
  publicKeyOf,
  publicKeyPem,
  verifySignature,
} from "./license.js";

const JSON_HEADERS = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };
const ID_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const MAX_BODY = 64 * 1024;

let keyCache = { pem: null, privateKey: null, publicKey: null, fingerprint: null };

async function signingKey(env) {
  const pem = env.LICENSE_PRIVATE_KEY;
  if (!pem) return null;
  if (keyCache.pem !== pem) {
    const privateKey = await importPrivateKey(pem);
    const publicKey = await publicKeyOf(privateKey);
    keyCache = { pem, privateKey, publicKey, fingerprint: await publicKeyFingerprint(publicKey) };
  }
  return keyCache;
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: JSON_HEADERS });
}

function fail(status, message) {
  return json({ detail: message }, status);
}

async function readJson(request) {
  const type = request.headers.get("content-type") || "";
  if (!type.toLowerCase().startsWith("application/json")) throw new InputError("Send JSON");
  const text = await request.text();
  if (text.length > MAX_BODY) throw new InputError("Request is too large");
  try {
    const body = JSON.parse(text);
    if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error();
    return body;
  } catch {
    throw new InputError("Request is not valid JSON");
  }
}

function sameOrigin(request) {
  const origin = request.headers.get("origin");
  return !origin || origin === new URL(request.url).origin;
}

// --------------------------------------------------------------- KV helpers
const REVOKED = "revoked:";
const ISSUED = "issued:";

async function listAll(kv, prefix, maxPages = 10) {
  const out = [];
  let cursor;
  for (let page = 0; page < maxPages; page++) {
    const res = await kv.list({ prefix, cursor });
    out.push(...res.keys);
    if (res.list_complete) break;
    cursor = res.cursor;
  }
  return out;
}

function clip(text, n) {
  const s = String(text ?? "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// --------------------------------------------------------------- handlers
async function state(env, user) {
  let key = null;
  let keyError = null;
  try {
    const k = await signingKey(env);
    if (k) key = { fingerprint: k.fingerprint };
  } catch (error) {
    keyError = error.message;
  }
  return json({
    user: user.email,
    key_loaded: Boolean(key),
    key_fingerprint: key ? key.fingerprint : null,
    key_error: keyError,
    storage: Boolean(env.LICENSES),
    public_check: env.PUBLIC_CHECK === "true",
  });
}

async function issue(request, env, user) {
  const key = await signingKey(env);
  if (!key) return fail(503, "No signing key yet. Upload it with export_key.py (see the README).");
  const body = await readJson(request);
  const { document, machineName } = await issueLicense(key.privateKey, {
    customer: body.customer,
    request: body.request,
    machine: body.machine,
    floating: body.floating,
    expires: body.expires,
    features: body.features,
    seats: body.seats,
    edition: body.edition,
    note: body.note,
    license_id: body.license_id,
  });
  const text = licenseFileText(document);
  const p = document.payload;
  let logged = false;
  if (env.LICENSES) {
    if (body.license_id && (await env.LICENSES.get(ISSUED + p.license_id)) !== null) {
      return fail(409, `License id ${p.license_id} was already issued. Leave the id blank for a new one.`);
    }
    await env.LICENSES.put(ISSUED + p.license_id, text, {
      metadata: {
        customer: clip(p.customer, 120),
        issued_at: p.issued_at,
        expires_at: p.expires_at,
        machine: p.machine ? p.machine.slice(0, 8) : null,
        machine_name: machineName ? clip(machineName, 60) : null,
        edition: clip(p.edition, 40),
        seats: p.seats,
        by: clip(user.email, 80),
      },
    });
    logged = true;
  }
  return json({ document, text, filename: licenseFilename(p.customer), machine_name: machineName, logged });
}

async function inspect(request, env) {
  const body = await readJson(request);
  let document;
  try {
    document = JSON.parse(String(body.text || ""));
  } catch {
    return fail(400, "That is not a license file: paste the whole .omrlic contents.");
  }
  if (!document || typeof document !== "object" || typeof document.payload !== "object" || !document.payload) {
    return fail(400, "That is not a license file: it has no payload.");
  }
  const key = await signingKey(env).catch(() => null);
  let signatureOk = null;
  if (key && typeof document.signature === "string") {
    signatureOk = await verifySignature(document.payload, document.signature, key.publicKey);
  } else if (key) {
    signatureOk = false;
  }
  let revoked = null;
  const id = document.payload.license_id;
  if (env.LICENSES && typeof id === "string" && ID_RE.test(id)) {
    const raw = await env.LICENSES.get(REVOKED + id);
    revoked = raw ? JSON.parse(raw) : false;
  }
  return json({ payload: document.payload, key_id: document.key_id ?? null, signature_ok: signatureOk, revoked });
}

async function listIssued(env) {
  if (!env.LICENSES) return fail(503, "Storage is not set up (KV binding LICENSES).");
  const keys = await listAll(env.LICENSES, ISSUED);
  const items = keys.map((k) => ({ license_id: k.name.slice(ISSUED.length), ...(k.metadata || {}) }));
  items.sort((a, b) => String(b.issued_at || "").localeCompare(String(a.issued_at || "")));
  return json({ items, truncated: keys.length >= 10000 });
}

async function getIssued(env, id) {
  if (!env.LICENSES) return fail(503, "Storage is not set up (KV binding LICENSES).");
  if (!ID_RE.test(id)) return fail(400, "Bad license id");
  const text = await env.LICENSES.get(ISSUED + id);
  if (text === null) return fail(404, "No license with that id in the log");
  const doc = JSON.parse(text);
  return json({ text, filename: licenseFilename(doc.payload.customer) });
}

async function listRevoked(env) {
  if (!env.LICENSES) return fail(503, "Storage is not set up (KV binding LICENSES).");
  const keys = await listAll(env.LICENSES, REVOKED);
  const revoked = {};
  for (const k of keys) revoked[k.name.slice(REVOKED.length)] = k.metadata || {};
  // Same shape as the desktop tool's revocations.json
  return json({ revoked });
}

async function addRevoked(request, env, user) {
  if (!env.LICENSES) return fail(503, "Storage is not set up (KV binding LICENSES).");
  const body = await readJson(request);
  const id = String(body.license_id || "").trim();
  if (!ID_RE.test(id)) return fail(400, "Enter the license id (letters, digits, . _ -)");
  const record = {
    reason: clip(String(body.reason || "").trim(), 200),
    at: typeof body.at === "string" && body.at.length <= 40 ? body.at : new Date().toISOString(),
    by: clip(user.email, 80),
  };
  await env.LICENSES.put(REVOKED + id, JSON.stringify(record), { metadata: record });
  return json({ ok: true, license_id: id });
}

async function removeRevoked(env, id) {
  if (!env.LICENSES) return fail(503, "Storage is not set up (KV binding LICENSES).");
  if (!ID_RE.test(id)) return fail(400, "Bad license id");
  await env.LICENSES.delete(REVOKED + id);
  return json({ ok: true });
}

async function publicKey(env) {
  const key = await signingKey(env);
  if (!key) return fail(503, "No signing key yet.");
  return new Response(await publicKeyPem(key.publicKey), {
    headers: {
      "content-type": "application/x-pem-file",
      "content-disposition": 'attachment; filename="public_key.pem"',
      "cache-control": "no-store",
    },
  });
}

/** Public endpoint for the app's dormant online check (src/licensing/online.py). */
async function publicCheck(request, env) {
  if (env.PUBLIC_CHECK !== "true" || !env.LICENSES) return fail(404, "Not found");
  let id = "";
  try {
    const body = JSON.parse((await request.text()).slice(0, 4096));
    id = String(body.license_id || "");
  } catch {
    return fail(400, "Bad request");
  }
  if (!ID_RE.test(id)) return fail(400, "Bad request");
  const raw = await env.LICENSES.get(REVOKED + id, { cacheTtl: 300 });
  return json({ revoked: raw !== null });
}

// --------------------------------------------------------------- router
export function createHandler(assets = {}, { fetchImpl } = {}) {
  return async function handle(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;
    const method = request.method;

    if (pathname === "/check" && method === "POST") return publicCheck(request, env);

    const access = await checkAccess(request, env, fetchImpl || fetch);
    if (!access.ok) return fail(access.status, access.message);

    if (method !== "GET" && !sameOrigin(request)) return fail(403, "Cross-site request refused");

    try {
      if (method === "GET" && assets[pathname]) {
        const asset = assets[pathname];
        return new Response(asset.body, { headers: asset.headers });
      }
      if (pathname === "/api/state" && method === "GET") return await state(env, access);
      if (pathname === "/api/issue" && method === "POST") return await issue(request, env, access);
      if (pathname === "/api/inspect" && method === "POST") return await inspect(request, env);
      if (pathname === "/api/issued" && method === "GET") return await listIssued(env);
      if (pathname.startsWith("/api/issued/") && method === "GET") {
        return await getIssued(env, decodeURIComponent(pathname.slice("/api/issued/".length)));
      }
      if (pathname === "/api/revocations" && method === "GET") return await listRevoked(env);
      if (pathname === "/api/revocations" && method === "POST") return await addRevoked(request, env, access);
      if (pathname.startsWith("/api/revocations/") && method === "DELETE") {
        return await removeRevoked(env, decodeURIComponent(pathname.slice("/api/revocations/".length)));
      }
      if (pathname === "/api/public-key" && method === "GET") return await publicKey(env);
      return fail(404, "Not found");
    } catch (error) {
      if (error instanceof InputError) return fail(400, error.message);
      console.error(JSON.stringify({ msg: "unhandled", path: pathname, error: String(error && error.stack || error) }));
      return fail(500, "Something went wrong. Nothing was issued.");
    }
  };
}

export function _resetKeyCache() {
  keyCache = { pem: null, privateKey: null, publicKey: null, fingerprint: null };
}
