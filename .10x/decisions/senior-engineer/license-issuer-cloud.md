# Senior engineer — license-issuer-cloud
- Canonical JSON: own serializer (sorted by code point, Python escapes), reject lone surrogates.
- issued_at with 6-digit microseconds (Python 3.8 fromisoformat).
- CSRF: POSTs need application/json and same Origin.
