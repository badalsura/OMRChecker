# Export speed and progress (architect)
- See ADR-001. Rows built in worker processes; writer stays in the export thread.
- Progress: export_results ticks progress() every 0.5 s (was every 500 rows); PDF table/sheets now tick too.
- Record gains `rate` (rows/s, smoothed) and `eta_s`; on completion `total = max(total, rows)`.
- Failed/cancelled XLSX discards openpyxl temp files (writers._discard_workbook).
