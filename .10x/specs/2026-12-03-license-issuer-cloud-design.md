# Cloud License Issuer — design

**Feature slug:** `license-issuer-cloud` · **Date:** 2026-12-03 · **Asked by:** Badal

## Goal
Issue OMRChecker licenses from any browser, free, without a PC running the
local Issuer. Licenses must verify in every existing build (Oct 25, Nov 2 and
later) with no app change.

## Chosen approach (Badal chose "server version" over a browser-only page)
A Cloudflare Worker (free plan) holds the RSA private key as a Worker
**secret** and signs licenses with WebCrypto. Cloudflare Access (free, up to
50 users) sits in front of the workers.dev URL and lets only Badal's email in;
the Worker also validates the Access JWT itself, so it fails closed if Access
is ever switched off. A KV namespace keeps the revocation list and a log of
issued licenses.

## Compatibility contract (must match tools/vendor_lib.py byte-for-byte where signed)
- Document: `{"payload": {...}, "signature": b64, "key_id": "v1"}`.
- Signed bytes: `b"omrchecker-license.v1\n"` + canonical JSON (sorted keys,
  `,`/`:` separators, UTF-8, non-ASCII raw, Python escaping rules).
- RSA-PSS, SHA-256, MGF1-SHA-256, salt length 32.
- `issued_at`: `YYYY-MM-DDTHH:MM:SS.ffffff+00:00` (six-digit fraction so
  Python 3.8's `fromisoformat` on the Windows 7 build parses it).
- `expires_at`: `YYYY-MM-DDT00:00:00+00:00` or null. `license_id`: 16 hex.
- Features always include `core`; seats integer >= 1; edition free text.
- Request input: OMR1 code anywhere in text (checksum checked, 0/1/8 typo
  forgiveness), request file text, old JSON with `code` or `fingerprint`, bare
  32-hex fingerprint. Same rules as `src/licensing/request_code.py`.

## Pages / endpoints
- `GET /` issuer page (Issue, Check a license, Issued, Revoked).
- `GET /api/state`, `POST /api/issue`, `POST /api/inspect`,
  `GET/POST /api/revocations`, `DELETE /api/revocations/:id`, `GET /api/issued`.
- `POST /check` (public, no Access) answers `{"revoked": bool}` for the dormant
  `src/licensing/online.py` check-in. Off unless `PUBLIC_CHECK = "true"`.

## Key handling
Badal decrypts the passphrase-protected PEM on their own PC with
`tools/license_cloud/export_key.py` and pipes it straight into
`wrangler secret put LICENSE_PRIVATE_KEY` (never written to disk). We do not
store the passphrase as a second secret: it would sit next to the encrypted key
in the same secret store, so it adds code without adding protection.

## Out of scope
Key generation in the cloud, multi-user roles, emailing licenses.

## Testing
Node unit tests for request-code parsing and canonical JSON; a cross-language
pytest that signs with the Worker code and verifies with
`src/licensing/verify.py` (the same verifier the builds use), including
non-ASCII customer names, expiries, floating and request-code binding.
