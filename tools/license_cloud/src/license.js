// License format, signing and request-code parsing for the cloud License
// Issuer. A JavaScript port of tools/vendor_lib.py (issue_license, iso_utc,
// normalize_features) and src/licensing/{model,request_code}.py.
//
// The signed bytes MUST stay identical to src/licensing/model.signing_bytes,
// or licenses stop verifying in shipped builds. src/tests/test_license_cloud.py
// signs with this file and verifies with the Python verifier to pin that.
//
// Pure: no Worker env, no I/O. Uses only WebCrypto (Workers and Node 20+).

export const SIGNING_PREFIX = "omrchecker-license.v1\n";
export const FORMAT_VERSION = 1;
export const FEATURE_CORE = "core";
export const KEY_ID = "v1";

const RSA_PSS = { name: "RSA-PSS", hash: "SHA-256" };
const PSS_SALT_LENGTH = 32; // padding.PSS.DIGEST_LENGTH for SHA-256

export class InputError extends Error {}

// ------------------------------------------------------------ canonical JSON
// Python's json.dumps(obj, sort_keys=True, separators=(",", ":"),
// ensure_ascii=False): keys sorted by code point, only '"', '\\' and control
// characters escaped, non-ASCII written as is.
const SHORT_ESCAPES = { '"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f" };

function pyString(text) {
  let out = '"';
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) throw new InputError("Text has a broken character");
      out += ch + text[i + 1];
      i++;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      throw new InputError("Text has a broken character");
    } else if (SHORT_ESCAPES[ch]) {
      out += SHORT_ESCAPES[ch];
    } else if (code < 0x20) {
      out += "\\u" + code.toString(16).padStart(4, "0");
    } else {
      out += ch;
    }
  }
  return out + '"';
}

function compareCodePoints(a, b) {
  // Python sorts str keys by code point; JS sorts by UTF-16 unit. They differ
  // only for astral vs U+E000..U+FFFF, which payload keys never contain, but
  // compare properly anyway.
  const x = Array.from(a), y = Array.from(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = x[i].codePointAt(0) - y[i].codePointAt(0);
    if (d) return d;
  }
  return x.length - y.length;
}

export function canonicalJson(value) {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isInteger(value)) throw new InputError("Only whole numbers can be signed");
    return String(value);
  }
  if (typeof value === "string") return pyString(value);
  if (Array.isArray(value)) return "[" + value.map(canonicalJson).join(",") + "]";
  if (typeof value === "object") {
    const keys = Object.keys(value).sort(compareCodePoints);
    return "{" + keys.map((k) => pyString(k) + ":" + canonicalJson(value[k])).join(",") + "}";
  }
  throw new InputError("Cannot sign this value");
}

export function signingBytes(payload) {
  return new TextEncoder().encode(SIGNING_PREFIX + canonicalJson(payload));
}

// Python json.dumps(document, indent=2) (ensure_ascii=True): what the desktop
// Issuer writes to the .omrlic file. Not signed, but keep files looking alike.
export function licenseFileText(document) {
  return JSON.stringify(document, null, 2).replace(
    /[\u0080-￿]/g,
    (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"),
  );
}

// ---------------------------------------------------------------- base64
export function b64encode(bytes) {
  let bin = "";
  const view = new Uint8Array(bytes);
  for (let i = 0; i < view.length; i += 0x8000) bin += String.fromCharCode(...view.subarray(i, i + 0x8000));
  return btoa(bin);
}

export function b64decode(text) {
  const bin = atob(text);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function hex(bytes) {
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
}

// ------------------------------------------------------------------ keys
function pemBody(pem, label) {
  const match = new RegExp(`-----BEGIN ${label}-----([\\s\\S]+?)-----END ${label}-----`).exec(pem || "");
  return match ? b64decode(match[1].replace(/\s+/g, "")) : null;
}

/** Import the PKCS#8 PEM held in the LICENSE_PRIVATE_KEY secret. */
export async function importPrivateKey(pem) {
  if (/BEGIN ENCRYPTED PRIVATE KEY/.test(pem || "")) {
    throw new InputError(
      "The stored key is still passphrase-protected. Upload it with tools/license_cloud/export_key.py, which removes the passphrase on your PC.",
    );
  }
  if (/BEGIN RSA PRIVATE KEY/.test(pem || "")) {
    throw new InputError("The stored key is in the old PKCS#1 format. Upload it with tools/license_cloud/export_key.py.");
  }
  const der = pemBody(pem, "PRIVATE KEY");
  if (!der) throw new InputError("The stored key is not a PEM private key.");
  return crypto.subtle.importKey("pkcs8", der, RSA_PSS, true, ["sign"]);
}

/** The public half of a private key, for verifying (Check tab). */
export async function publicKeyOf(privateKey) {
  const jwk = await crypto.subtle.exportKey("jwk", privateKey);
  return crypto.subtle.importKey("jwk", { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: jwk.alg, ext: true }, RSA_PSS, true, ["verify"]);
}

/** SHA-256 of the SubjectPublicKeyInfo DER, as export_key.py prints it. */
export async function publicKeyFingerprint(publicKey) {
  const spki = await crypto.subtle.exportKey("spki", publicKey);
  return hex(await crypto.subtle.digest("SHA-256", spki));
}

export async function publicKeyPem(publicKey) {
  const spki = b64encode(await crypto.subtle.exportKey("spki", publicKey));
  return `-----BEGIN PUBLIC KEY-----\n${spki.match(/.{1,64}/g).join("\n")}\n-----END PUBLIC KEY-----\n`;
}

export async function signPayload(payload, privateKey) {
  const sig = await crypto.subtle.sign({ name: "RSA-PSS", saltLength: PSS_SALT_LENGTH }, privateKey, signingBytes(payload));
  return b64encode(sig);
}

export async function verifySignature(payload, signatureB64, publicKey) {
  try {
    return await crypto.subtle.verify(
      { name: "RSA-PSS", saltLength: PSS_SALT_LENGTH },
      publicKey,
      b64decode(signatureB64),
      signingBytes(payload),
    );
  } catch {
    return false;
  }
}

// ----------------------------------------------------------------- dates
const pad = (n, w = 2) => String(n).padStart(w, "0");

/** datetime.now(timezone.utc).isoformat(): always six fraction digits here,
 * which Python 3.8's fromisoformat (Windows 7 build) also accepts. */
export function isoNowUtc(date = new Date()) {
  return (
    `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}` +
    `T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}` +
    `.${pad(date.getUTCMilliseconds() * 1000, 6)}+00:00`
  );
}

/** vendor_lib.iso_utc for the expiry field: 'YYYY-MM-DD' -> midnight UTC. */
export function expiryIso(text) {
  const value = String(text || "").trim();
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!m) throw new InputError(`Expiry date must look like 2027-03-31 (got '${value}')`);
  const [y, mo, d] = [+m[1], +m[2], +m[3]];
  const check = new Date(Date.UTC(y, mo - 1, d));
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== d || y < 2000) {
    throw new InputError(`'${value}' is not a real date`);
  }
  return `${m[1]}-${m[2]}-${m[3]}T00:00:00+00:00`;
}

// -------------------------------------------------------------- features
export function normalizeFeatures(features) {
  const items = (Array.isArray(features) ? features : String(features ?? "").split(","))
    .map((f) => String(f).trim())
    .filter(Boolean);
  for (const f of items) {
    if (!/^[A-Za-z0-9_.-]{1,40}$/.test(f)) throw new InputError(`Feature '${f}' may use only letters, digits, . _ -`);
  }
  if (!items.includes(FEATURE_CORE)) items.unshift(FEATURE_CORE);
  return items;
}

// ----------------------------------------------------------- request codes
const PREFIX = "OMR1";
const CODE_RE = /OMR1(?:[\s-]*[A-Z2-7018]){29}/i;
const FINGERPRINT_RE = /\b[0-9a-f]{32}\b/i;
const B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

function base32Decode(body) {
  let bits = 0, value = 0;
  const out = [];
  for (const c of body) {
    value = (value << 5) | B32.indexOf(c);
    bits += 5;
    if (bits >= 8) {
      out.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return new Uint8Array(out);
}

async function requestChecksum(raw) {
  const data = new Uint8Array(11 + raw.length);
  data.set(new TextEncoder().encode("omr-request"), 0);
  data.set(raw, 11);
  return new Uint8Array(await crypto.subtle.digest("SHA-256", data)).subarray(0, 2);
}

/** request_code.decode: the fingerprint in an OMR1 code. */
export async function decodeRequestCode(code) {
  const text = String(code || "").replace(/[\s-]/g, "").toUpperCase();
  if (!text.startsWith(PREFIX)) throw new InputError("A request code starts with OMR1");
  const body = text.slice(PREFIX.length).replace(/0/g, "O").replace(/1/g, "I").replace(/8/g, "B");
  if (body.length !== 29 || !/^[A-Z2-7]+$/.test(body)) {
    throw new InputError("That request code is incomplete or has a wrong character");
  }
  const data = base32Decode(body);
  const raw = data.subarray(0, 16), check = data.subarray(16, 18);
  const expected = await requestChecksum(raw);
  if (check.length !== 2 || expected[0] !== check[0] || expected[1] !== check[1]) {
    throw new InputError("That request code has a typo: check it against the one shown in the app");
  }
  return hex(raw);
}

/** request_code.fingerprint_from_text: code anywhere in pasted text, the
 * request file, an older JSON request, or a bare fingerprint. */
export async function fingerprintFromText(input) {
  const text = String(input || "").trim();
  if (!text) throw new InputError("Paste the customer's request code");
  const match = CODE_RE.exec(text);
  if (match) return decodeRequestCode(match[0]);
  if (text.startsWith("{")) {
    let request;
    try {
      request = JSON.parse(text);
    } catch {
      throw new InputError("That request is not readable");
    }
    if (request && typeof request === "object" && !Array.isArray(request)) {
      if (request.code) return decodeRequestCode(String(request.code));
      if (request.fingerprint) return checkFingerprint(String(request.fingerprint).toLowerCase());
    }
    throw new InputError("The request has no request code");
  }
  const fp = FINGERPRINT_RE.exec(text);
  if (fp) return fp[0].toLowerCase();
  const at = text.toUpperCase().indexOf("OMR1");
  if (at >= 0) await decodeRequestCode(text.slice(at).split(/\s+/)[0]);
  throw new InputError("No request code found: it looks like OMR1-XXXXX-XXXXX-…");
}

/** The computer name in a pasted request file, if any (request_code.describe). */
export function describeRequest(text) {
  const m = /^Computer:\s*(.+)$/m.exec(text || "");
  if (m) return m[1].trim();
  try {
    const r = JSON.parse(text);
    return r && typeof r === "object" && typeof r.hostname === "string" ? r.hostname : null;
  } catch {
    return null;
  }
}

function checkFingerprint(fp) {
  if (!/^[0-9a-f]{32}$/.test(fp)) throw new InputError("A machine fingerprint is 32 hex digits");
  return fp;
}

// ----------------------------------------------------------------- issue
function randomHex(bytes) {
  return hex(crypto.getRandomValues(new Uint8Array(bytes)));
}

function cleanText(value, field, max) {
  const text = String(value ?? "").trim();
  if (text.length > max) throw new InputError(`${field} is too long (max ${max} characters)`);
  return text;
}

/**
 * vendor_lib.issue_license. `request` is whatever the customer sent (code,
 * request file text, old JSON); `machine` a bare fingerprint. Returns
 * { document, machineName }.
 */
export async function issueLicense(privateKey, opts, now = new Date()) {
  const customer = cleanText(opts.customer, "Customer", 200);
  if (!customer) throw new InputError("Customer name is required");
  const floating = Boolean(opts.floating);
  let machine = null;
  let machineName = null;
  if (!floating) {
    if (String(opts.request || "").trim()) {
      machine = await fingerprintFromText(opts.request);
      machineName = describeRequest(opts.request);
    } else if (String(opts.machine || "").trim()) {
      machine = checkFingerprint(String(opts.machine).trim().toLowerCase());
    } else {
      throw new InputError("Paste the customer's request code, or tick Floating");
    }
  }
  const seats = Number(opts.seats ?? 1);
  if (!Number.isInteger(seats) || seats < 1 || seats > 100000) throw new InputError("Seats must be a whole number, 1 or more");
  const expires = String(opts.expires || "").trim();
  const licenseId = cleanText(opts.license_id, "License id", 64) || randomHex(8);
  if (!/^[A-Za-z0-9_.-]+$/.test(licenseId)) throw new InputError("License id may use only letters, digits, . _ -");

  const payload = {
    format: FORMAT_VERSION,
    license_id: licenseId,
    customer,
    issued_at: isoNowUtc(now),
    expires_at: expires ? expiryIso(expires) : null,
    machine,
    features: normalizeFeatures(opts.features ?? FEATURE_CORE),
    seats,
    edition: cleanText(opts.edition, "Edition", 80) || "standard",
    note: cleanText(opts.note, "Note", 500),
  };
  if (payload.expires_at && payload.expires_at <= payload.issued_at) {
    throw new InputError("Expiry date is in the past");
  }
  const document = { payload, signature: await signPayload(payload, privateKey), key_id: KEY_ID };
  return { document, machineName };
}

/** The desktop Issuer's download name: <customer-slug>.omrlic */
export function licenseFilename(customer) {
  const slug = Array.from(String(customer || "").toLowerCase().replace(/ /g, "-"))
    .filter((c) => c === "-" || /[\p{L}\p{N}]/u.test(c))
    .join("");
  return `${slug || "license"}.omrlic`;
}
