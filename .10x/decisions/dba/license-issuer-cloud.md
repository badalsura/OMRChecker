# DBA — license-issuer-cloud
- KV namespace LICENSES. Keys `issued:<license_id>` (value = .omrlic text, metadata = customer, dates, machine prefix/name, edition, seats, by) and `revoked:<license_id>` (value and metadata = {reason, at, by}).
- Listing uses metadata only (no per-key reads). KV is eventually consistent (~60 s) which is fine for a single operator; public /check caches 5 min.
- Free tier: 1,000 writes/day (one per issue or revoke).
