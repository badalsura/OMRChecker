# Export speed (qa) — 2026-12-04
- New tests: src/tests/test_export_parallel.py (parallel == serial bytes and cast-failure report,
  strictCast refusal from a worker, Pause/Cancel check between chunks, XLSX temp cleanup, PDF progress
  in table/sheets/both, API parallel export identical to serial).
- Existing test_export, test_results, test_api pass.
- Benchmark (20,000 copies of Bundelkhand results widened to 217 columns, 4 cores):
  CSV 439 -> 1,647 rows/s; SQLite 474 -> 1,621; XLSX 281 -> 624. CSV/XLSX sheet XML/SQLite rows identical.
