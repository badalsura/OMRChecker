# SDE — license-issuer-cloud (built 2026-12-03)
- tools/license_cloud/src: license.js (format, canonical JSON, RSA-PSS, request codes), access.js (Access JWT, RS256 via WebCrypto, JWKS cached 10 min, refetch on unknown kid), app.js (routes), worker.js (entry, CSP), page.html/page.css/page.js.txt (UI; .txt so wrangler bundles it as text, served at /page.js).
- export_key.py: decrypts PEM in memory, pipes PKCS#8 to `wrangler secret put`, refuses to print to a terminal, prints SPKI SHA-256 fingerprint (same as the page).
- Deviations from desktop Issuer: no keygen/load-key (key is a secret); expiry in the past refused; manual fingerprint must be 32 hex; old JSON `fingerprint` also checked to be 32 hex (desktop lowercased anything).
- Debt: issued log lists at most 10 KV pages (10,000 licenses) per view.
