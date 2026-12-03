# QA — license-issuer-cloud
- pytest src/tests/test_license_cloud.py (17): Worker-signed licenses verify with src/licensing/verify.py; payload keys/types equal the desktop Issuer's; issued_at parses on Python 3.8 rules; unicode/escapes canonicalise identically both ways; tamper/expiry/wrong machine; request parsing equals request_code.py on 140 inputs incl. typos and 0/1/8; export_key round trip; filenames.
- node --test (6): Access JWT (missing, forged, wrong aud/iss/email, expired, unconfigured), issue/inspect/log/re-download/duplicate id, 400s, CSRF, revocations and /check.
- E2E in real workerd (wrangler dev) + Chromium: export_key piped key, issued via the UI, downloaded file verified by the app verifier with machine binding; desktop-issued license shows valid in Check.
