# ADR-001: Host the License Issuer as a Cloudflare Worker behind Access

**Status:** Accepted · **Date:** 2026-12-03 · **Feature:** license-issuer-cloud

## Context
The Issuer runs only on Badal's PC (FastAPI app + exe). Badal wants it on the
web, free, without exposing the private key. Licenses must keep verifying in
shipped builds, so the signing format cannot change.

## Decision
Re-implement the signing path (≈200 lines) in a zero-dependency JavaScript
Worker using WebCrypto RSA-PSS; key in a Worker secret; Cloudflare Access on
the workers.dev hostname plus in-Worker JWT validation; KV for revocations and
the issued log. A cross-language test pins the format to the Python verifier.

## Alternatives considered
| Alternative | Pros | Cons | Why not |
|---|---|---|---|
| Static page, key loaded in the browser each time | No secret on any server | Key file must travel with Badal; no shared revocation list | Badal chose the server version |
| Run the existing Python FastAPI on a free host (Render/Fly) | Reuses code as is | Free tiers sleep or need a card; no built-in SSO; key on disk/env of a VM | More moving parts, weaker auth |
| Python Worker (Pyodide) | Same language | `cryptography` wheel not available; beta | Not reliable |

## Consequences
+ Free, always on, SSO in front, key never in the repo.
− Two implementations of signing (Python + JS); mitigated by the cross test.
− If the Cloudflare account is compromised, the key is exposed: protect the
  account with 2FA.
