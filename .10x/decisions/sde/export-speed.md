# Export speed (sde) — 2026-12-04
Built: src/export/parallel.py (ParallelRows, build_chunk), ExportManager.builder_pool/row_source/use_parallel,
Settings.export_workers (OMR_EXPORT_WORKERS), Ticker progress, PDF progress, XLSX temp cleanup,
GUI exportProgressText (rows/s, ETA, queued reason) in Export window and Jobs > Exports.
Tech debt: XLSX writing still single-threaded (openpyxl); PDF serial.
- XLSX: progress(done, 'finishing') before workbook.save, shown as 'all rows in, finishing the Excel file…' (save of a big workbook took 40 s+ at ~99%).
