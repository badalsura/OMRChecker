# Security — license-issuer-cloud
- Threats: key theft, unauthorised issuing, CSRF, XSS. Key: Worker secret, write-only; never returned; export_key keeps it off disk. AuthN: Access + in-Worker JWT validation (iss, aud, exp, nbf, RS256 sig, email allow-list), fail closed. CSRF: JSON content type + Origin check. XSS: DOM built with textContent only, strict CSP (no inline script). No preview URLs.
- Residual: Cloudflare account takeover exposes the key's use (not the key bytes) -> 2FA required in README. Public /check leaks only revoked yes/no for a guessed 16-hex id; off by default.
