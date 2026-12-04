# ADR-001: Build export rows in worker processes

**Status:** Accepted
**Date:** 2026-12-04
**Feature:** export-speed
**Author:** 10x-Team (Architect + Staff Engineer)

## Context
Exports (CSV, XLSX, SQLite, SQL, PDF) ran in a thread of the API server. Per sheet the
thread parses result.json (~40-110 KB) and casts one value per column. Measured on 20,000
sheets with 217 columns: CSV ~440-630 rows/s, XLSX ~280-370 rows/s. The thread holds the
Python interpreter lock, so GUI requests went from ~3 ms to 200-400 ms while exports ran.
Data volume is up to millions of sheets (Badal's data folder is ~24 GB).

## Decision
For CSV/XLSX/SQLite/SQL exports of 2,000 sheets or more, a shared ProcessPoolExecutor
(OMR_EXPORT_WORKERS, default one per core up to 8, same start method as jobs) reads the
result.json files and builds typed rows in chunks of 250 sheets (src/export/parallel.py).
The export thread keeps the order, applies Pause/Cancel between chunks, merges cast-failure
counts and only writes the file. Output is byte-for-byte the same as a serial export.
PDF stays serial (it needs whole results and images, and is limited in size).

## Alternatives Considered
| Alternative | Pros | Cons | Why Not |
|---|---|---|---|
| Optimise RowBuilder only | Tiny change | ~10% gain measured | Doesn't fix GUI lag |
| Store export-ready rows in SQLite index | Fastest reads | Schema change, migration of 24 GB data, two sources of truth | Too big for now |
| Run whole export in a subprocess | Isolates GIL fully | Pause/Cancel/progress plumbing over IPC, single core still | Not faster |

## Consequences
### Positive
- 3.4-3.8x faster CSV/SQLite, 2.2x XLSX on 4 cores; more on 8 cores.
- GUI stays responsive (p50 205 ms -> 43 ms during two exports).
### Negative
- XLSX is now limited by openpyxl writing in one thread.
- Worker processes stay alive after the first big export (idle memory).
### Risks
- Spawn start needs guarded entry points (already true for jobs).
- A crashed worker -> pool reset and export fails with a clear message ("run again").
