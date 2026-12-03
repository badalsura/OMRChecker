# Architect — license-issuer-cloud
- tools/license_cloud/: wrangler.toml, src/worker.js (entry), src/app.js (routes), src/license.js (format + signing + request codes), src/access.js (JWT), src/page.html.
- Boundaries: license.js is pure (no env), so Node tests and the Python cross test drive it directly.
- Failure modes: missing secret -> 503 with a clear message; Access vars missing -> 403 (fail closed); KV missing -> issue still works, log/revocations report unavailable.
- See ADR-001.
