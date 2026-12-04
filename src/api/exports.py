"""
Exports through the API: run src.export over a job or any Results filter in a
background thread, keep the file under <data_dir>/exports/ for download, and
store reusable export profiles under <data_dir>/export_profiles/.
"""

import multiprocessing
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from src.api.accounts import request_user
from src.api.fs_routes import FolderError, checked_folder, folder_scope
from src.api.results import DEFAULT_USER, ResultsError
from src.api.storage import new_id, read_json, slugify, write_json_atomic
from src.export import (
    EXTENSIONS,
    FORMATS,
    MEDIA_TYPES,
    ExportError,
    ExportProfile,
    export_results,
    plan_columns,
)
from src.export.parallel import ParallelRows
from src.export.rows import RowBuilder
from src.logger import logger

FILTER_KEYS = ("template_id", "job_id", "status", "view", "name", "flag", "file")


class ExportFilters(BaseModel):
    template_id: Optional[str] = None
    job_id: Optional[str] = None
    status: Optional[str] = None
    view: Optional[str] = Field(
        None, description="all, flagged, reviewed, not_reviewed, corrected, errors"
    )
    name: Optional[str] = None
    flag: Optional[str] = None
    file: Optional[str] = None
    scan_ids: Optional[List[str]] = Field(None, description="Only these scans")


class ExportRequest(BaseModel):
    format: str = Field(..., description="csv, xlsx, pdf, sqlite or sql")
    filters: ExportFilters = Field(default_factory=ExportFilters)
    profile: Optional[Dict[str, Any]] = Field(
        None, description="Export profile (see docs/engine-guide.md)"
    )
    profile_name: Optional[str] = Field(None, description="A saved profile instead")
    sql_url: Optional[str] = Field(
        None, description="format=sql: SQLAlchemy URL, e.g. postgresql+psycopg://..."
    )
    folder: Optional[str] = Field(
        None,
        description="Write the file straight into this folder on the server "
        "(an allowed folder) instead of the exports store; it can still be downloaded",
    )
    wait: bool = Field(False, description="Run in the request and return when done")


class ExportCancelled(Exception):
    """Someone pressed Cancel on a running export."""


ACTIVE = ("queued", "running", "paused")
# Below this many sheets an export is built in the server thread: starting
# worker processes would take longer than the work
PARALLEL_MIN_SHEETS = 2000
# Formats whose rows come from worker processes (PDF needs the results)
PARALLEL_FORMATS = ("csv", "xlsx", "sqlite", "sql")


class ExportManager:
    def __init__(self, ctx):
        self.ctx = ctx
        self.root = ctx.data.exports
        self.profiles = ctx.data.root / "export_profiles"
        self.profiles.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="omr-export")
        # Worker processes that read result.json files and build rows,
        # shared by the running exports; started on first use
        self.builders = None
        self.builders_lock = threading.Lock()
        self.lock = threading.Lock()
        self.cancelled = set()
        # Paused exports: id -> Event, cleared while paused
        self.gates = {}
        # The record dict of each export being run, shared with pause/resume
        self.live = {}
        self.mark_interrupted()

    def mark_interrupted(self):
        """Exports left queued or running when the server stopped never finish."""
        for path in self.root.glob("*.json"):
            record = read_json(path)
            if record and record.get("state") in ACTIVE:
                self.file_of(record).unlink(missing_ok=True)
                record.update(
                    state="interrupted",
                    error="The server stopped before this export finished; run it again",
                    finished_at=record.get("finished_at") or time.time(),
                )
                write_json_atomic(path, record)

    def cancel(self, export_id):
        """Stop a queued or running export; its partial file is removed."""
        record = self.get(export_id)
        if record is None:
            return None
        if record.get("state") in ACTIVE:
            self.cancelled.add(export_id)
        return record

    def pause(self, export_id, paused=True):
        """Pause (or resume) a queued or running export. The file stays open
        and the export carries on where it stopped; a server stop in between
        ends it as interrupted."""
        with self.lock:
            record = self.live.get(export_id) or self.get(export_id)
            if record is None:
                return None
            if record.get("state") not in ACTIVE:
                raise ExportError(f"The export is {record.get('state')}")
            gate = self.gates.setdefault(export_id, threading.Event())
            if paused:
                gate.clear()
            started = export_id in self.live
            record["state"] = (
                "paused" if paused else ("running" if started else "queued")
            )
            if paused:
                record["paused_at"] = time.time()
            write_json_atomic(self.record_path(export_id), record)
            snapshot = dict(record)
            if not paused:
                # Released last: a resumed export can finish at once, and its
                # "completed" must not be overwritten by this "running"
                gate.set()
            return snapshot

    def wait_if_paused(self, export_id):
        gate = self.gates.get(export_id)
        while gate is not None and not gate.wait(0.5):
            if export_id in self.cancelled:
                raise ExportCancelled()

    def rerun(self, export_id, user, scope=None):
        """The same export again (for one interrupted, cancelled or failed)."""
        record = self.get(export_id)
        if record is None:
            return None
        request = record.get("request")
        if not request:
            raise ExportError(
                "This export was made before Run again existed; start it from Results"
            )
        return self.create(ExportRequest(**request), user, scope)

    # ---- profiles --------------------------------------------------------
    def profile_path(self, name):
        return self.profiles / f"{slugify(name, 'profile')}.json"

    def list_profiles(self):
        items = []
        for path in sorted(self.profiles.glob("*.json")):
            data = read_json(path)
            if data:
                items.append({"name": data.get("name") or path.stem, "profile": data})
        return items

    def save_profile(self, name, profile):
        ExportProfile.from_dict(profile)
        profile = {**profile, "name": name}
        # A database URL can hold a password: it is typed for each export
        if isinstance(profile.get("sql"), dict) and profile["sql"].get("url"):
            profile["sql"] = {k: v for k, v in profile["sql"].items() if k != "url"}
        write_json_atomic(self.profile_path(name), profile)
        return profile

    # ---- exports ----------------------------------------------------------
    def record_path(self, export_id):
        if not export_id.isalnum():
            raise KeyError(export_id)
        return self.root / f"{export_id}.json"

    def get(self, export_id):
        try:
            return read_json(self.record_path(export_id))
        except KeyError:
            return None

    def list(self, limit=50):
        records = []
        for path in sorted(
            self.root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )[:limit]:
            record = read_json(path)
            if record:
                records.append(record)
        return records

    def filters_of(self, filters):
        values = {k: getattr(filters, k) for k in FILTER_KEYS if getattr(filters, k)}
        if filters.scan_ids:
            values["scan_ids"] = [s for s in filters.scan_ids if s.isalnum()][:5000]
        values.setdefault("view", "all")
        return values

    def results_factory(self, filters):
        index, scans = self.ctx.index, self.ctx.data

        def factory():
            for row in index.iter_results(**filters):
                result = read_json(scans.scan_dir(row["id"]) / "result.json")
                if result:
                    yield result

        return factory

    def template_infos(self, filters):
        infos = []
        for template_id in self.ctx.index.distinct_templates(**filters):
            infos.append(self.ctx.results.template_info({"template_id": template_id}))
        return infos

    def image_provider(self, result):
        try:
            return self.ctx.results.render(result["scan_id"])["image"]
        except (ResultsError, KeyError) as error:
            logger.warning(f"No image for {result.get('file_id')}: {error}")
            return None

    def resolve_profile(self, body):
        data = body.profile
        if data is None and body.profile_name:
            data = read_json(self.profile_path(body.profile_name))
            if data is None:
                raise ExportError(f"No saved profile '{body.profile_name}'")
        return ExportProfile.from_dict(data or {})

    def preview(self, body, limit=5):
        profile = self.resolve_profile(body)
        filters = self.filters_of(body.filters)
        sample = []
        for result in self.results_factory(filters)():
            sample.append(result)
            if len(sample) >= limit:
                break
        columns, warnings, custom_labels = plan_columns(
            profile, self.template_infos(filters), sample
        )
        builder = RowBuilder(columns, profile, custom_labels)
        rows, errors = [], []
        for result in sample:
            try:
                values, _ = builder.build(result)
                rows.append([_jsonable(v) for v in values])
            except ExportError as error:
                errors.append(str(error))
        return {
            "columns": [
                {"key": c.key, "field": c.name, "source": c.source, "type": c.type}
                for c in columns
            ],
            "rows": rows,
            "warnings": warnings + builder.failure_examples,
            "errors": errors,
            "total": self.ctx.index.count_results(**filters),
        }

    def target_path(self, folder, file_name):
        """A free file name in the chosen folder: results.csv, results (2).csv, ..."""
        stem, dot, ext = file_name.rpartition(".")
        candidate, number = folder / file_name, 2
        while candidate.exists():
            candidate = folder / f"{stem} ({number}){dot}{ext}"
            number += 1
        return candidate

    def create(self, body, user, scope=None):
        if body.format not in FORMATS:
            raise ExportError(f"format must be one of {list(FORMATS)}")
        profile = self.resolve_profile(body)
        filters = self.filters_of(body.filters)
        if body.format == "sql" and not self.ctx.settings.export_sql:
            raise ExportError(
                "Database exports are disabled on this server (OMR_EXPORT_SQL=0)"
            )
        if body.format == "pdf":
            # Server ceiling for per-sheet PDF pages (OMR_PDF_SHEET_LIMIT)
            limit = self.ctx.settings.pdf_sheet_limit
            asked = int(profile.pdf.get("maxSheets") or 500)
            profile.pdf["maxSheets"] = min(asked, limit) if limit > 0 else asked
        folder = None
        if body.folder:
            try:
                folder = checked_folder(scope, body.folder)
            except FolderError as error:
                raise ExportError(str(error))
        export_id = new_id()
        file_name = self.file_name(body.format, filters)
        record = {
            "id": export_id,
            "format": body.format,
            "filters": filters,
            "profile": profile.name or None,
            "state": "queued",
            "user": user,
            "created_at": time.time(),
            "finished_at": None,
            "rows": 0,
            "total": self.ctx.index.count_results(**filters),
            "warnings": [],
            "error": None,
            "file_name": file_name,
            "download_url": None,
            # What Run again repeats (a database URL is not kept)
            "request": {
                "format": body.format,
                "filters": body.filters.model_dump(exclude_none=True),
                "profile": body.profile,
                "profile_name": body.profile_name,
                "folder": body.folder,
            },
        }
        if folder is not None:
            target = self.target_path(folder, file_name)
            # Claim the name so two exports to one folder do not collide
            target.touch()
            record["path"] = str(target)
            record["file_name"] = target.name
        write_json_atomic(self.record_path(export_id), record)
        job = (record, profile, body.sql_url)
        if body.wait:
            self.run(*job)
            return self.get(export_id)
        self.pool.submit(self.run, *job)
        return record

    def file_name(self, fmt, filters):
        stem = "results"
        if filters.get("job_id"):
            job = self.ctx.jobs.get(filters["job_id"]) or {}
            stem = slugify(job.get("name") or f"job-{filters['job_id'][:8]}", "results")
        elif filters.get("template_id"):
            stem = slugify(filters["template_id"], "results")
        return f"{stem}.{EXTENSIONS[fmt]}"

    # ---- worker processes ------------------------------------------------
    def builder_workers(self):
        configured = getattr(self.ctx.settings, "export_workers", 0) or 0
        if configured > 0:
            return configured
        from src.utils.cpu import default_workers

        return max(1, min(default_workers(), 8))

    def builder_pool(self):
        with self.builders_lock:
            if self.builders is None:
                from src.utils.cpu import prepare_worker_environment

                prepare_worker_environment()
                context = multiprocessing.get_context(self.ctx.settings.mp_start_method)
                self.builders = ProcessPoolExecutor(
                    max_workers=self.builder_workers(), mp_context=context
                )
            return self.builders

    def reset_builder_pool(self, broken):
        with self.builders_lock:
            if self.builders is broken and broken is not None:
                broken.shutdown(wait=False, cancel_futures=True)
                self.builders = None

    def use_parallel(self, record):
        return (
            record["format"] in PARALLEL_FORMATS
            and (record.get("total") or 0) >= PARALLEL_MIN_SHEETS
            and self.builder_workers() > 1
        )

    def row_source(self, record, profile, check):
        """Rows built in worker processes (see src.export.parallel)."""
        index, scans = self.ctx.index, self.ctx.data
        filters = record["filters"]
        pool = self.builder_pool()

        def paths():
            for row in index.iter_results(**filters):
                yield str(scans.scan_dir(row["id"]) / "result.json")

        def source(builder):
            parallel = ParallelRows(
                pool, paths(), builder.columns, profile, builder.custom_labels
            )
            try:
                yield from parallel.rows(builder, check)
            except BrokenProcessPool:
                self.reset_builder_pool(pool)
                raise ExportError(
                    "An export worker process stopped unexpectedly; run the export again"
                ) from None

        return source

    def run(self, record, profile, sql_url):
        export_id = record["id"]
        path = self.file_of(record)
        rows_of = self.results_factory(record["filters"])

        def check():
            # Pause blocks here; Cancel raises
            self.wait_if_paused(export_id)
            if export_id in self.cancelled:
                raise ExportCancelled()

        def results():
            # Checked on every sheet, so Cancel and Pause act promptly
            for result in rows_of():
                check()
                yield result

        if export_id in self.cancelled:
            return self._cancelled(record, path)
        with self.lock:
            self.live[export_id] = record
            gate = self.gates.get(export_id)
            record["state"] = (
                "paused" if gate is not None and not gate.is_set() else "running"
            )
            record["started_at"] = time.time()
            write_json_atomic(self.record_path(export_id), record)

        last = {"t": None, "rows": 0}

        def progress(done, phase=None):
            now = time.time()
            with self.lock:
                # Rows per second, smoothed; time spent paused is not counted
                # because no progress arrives while paused
                if last["t"] is not None and now > last["t"] and done > last["rows"]:
                    speed = (done - last["rows"]) / (now - last["t"])
                    previous = record.get("rate")
                    record["rate"] = round(
                        speed if not previous else 0.7 * previous + 0.3 * speed, 1
                    )
                    total = max(record.get("total") or 0, done)
                    record["eta_s"] = (
                        round((total - done) / record["rate"])
                        if record["rate"]
                        else None
                    )
                last["t"], last["rows"] = now, done
                record["rows"] = done
                if phase:
                    record["phase"] = phase
                    record["eta_s"] = None
                write_json_atomic(self.record_path(export_id), record)

        try:
            report = export_results(
                results,
                record["format"],
                path,
                profile,
                self.template_infos(record["filters"]),
                image_provider=self.image_provider,
                total=record["total"],
                title=record["file_name"],
                sql_url=sql_url,
                progress=progress,
                row_source=(
                    self.row_source(record, profile, check)
                    if self.use_parallel(record)
                    else None
                ),
            )
            outcome = dict(
                eta_s=None,
                phase=None,
                state="completed",
                rows=report["rows"],
                # Sheets added while it ran (a job still reading) are counted
                total=max(record.get("total") or 0, report["rows"]),
                columns=report["columns"],
                warnings=report["warnings"],
                download_url=f"/exports/{export_id}/download",
            )
        except ExportCancelled:
            return self._cancelled(record, path)
        except ExportError as error:
            # Refused (e.g. a lossy cast): no partial file is left behind
            path.unlink(missing_ok=True)
            outcome = dict(state="failed", error=str(error))
        except Exception as error:  # keep the record readable
            logger.error(f"Export {export_id} failed: {error}")
            if path.exists():
                path.unlink()
            outcome = dict(state="failed", error=f"{type(error).__name__}: {error}")
        with self.lock:  # not interleaved with a Pause / Resume writing the record
            record.update(outcome, finished_at=time.time())
            write_json_atomic(self.record_path(export_id), record)
        self._forget(export_id)
        return record

    def _forget(self, export_id):
        with self.lock:
            self.live.pop(export_id, None)
            self.gates.pop(export_id, None)

    def _cancelled(self, record, path):
        self.cancelled.discard(record["id"])
        self._forget(record["id"])
        path.unlink(missing_ok=True)
        record.update(state="cancelled", error="Cancelled", finished_at=time.time())
        write_json_atomic(self.record_path(record["id"]), record)
        return record

    def file_of(self, record):
        if record.get("path"):
            return Path(record["path"])
        return self.root / f"{record['id']}.{EXTENSIONS[record['format']]}"

    def delete(self, export_id):
        record = self.get(export_id)
        if record is None:
            return None
        if record.get("state") in ACTIVE:
            return False
        # A file written into the user's own folder stays there
        if not record.get("path"):
            self.file_of(record).unlink(missing_ok=True)
        self.record_path(export_id).unlink(missing_ok=True)
        return record

    def stop(self):
        self.pool.shutdown(wait=False)
        with self.builders_lock:
            if self.builders is not None:
                self.builders.shutdown(wait=False, cancel_futures=True)
                self.builders = None


def _jsonable(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def register(app, ctx, secured):
    manager = ctx.exports

    def fail(error, status=422):
        raise HTTPException(status, str(error)) from None

    @app.post("/exports", tags=["exports"], dependencies=secured, status_code=201)
    def create_export(body: ExportRequest, request: Request):
        """
        Export a job's (filters.job_id) or any Results filter's sheets as CSV,
        XLSX, PDF, a SQLite file or into a database (format=sql + sql_url).
        Runs in the background unless wait=true; poll GET /exports/{id}.
        """
        user = request_user(request, None, DEFAULT_USER)
        try:
            return manager.create(body, user, folder_scope(ctx.settings, request))
        except ExportError as error:
            fail(error)

    @app.post("/exports/preview", tags=["exports"], dependencies=secured)
    def preview_export(body: ExportRequest):
        """Columns, warnings and the first rows a profile produces."""
        try:
            return manager.preview(body)
        except ExportError as error:
            fail(error)

    @app.get("/exports", tags=["exports"], dependencies=secured)
    def list_exports(limit: int = Query(50, ge=1, le=500)):
        return {"exports": manager.list(limit)}

    @app.get("/exports/{export_id}", tags=["exports"], dependencies=secured)
    def get_export(export_id: str):
        record = manager.get(export_id)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        return record

    @app.post("/exports/{export_id}/cancel", tags=["exports"], dependencies=secured)
    def cancel_export(export_id: str):
        """Stop a queued or running export (its partial file is removed)."""
        record = manager.cancel(export_id)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        return record

    @app.post("/exports/{export_id}/pause", tags=["exports"], dependencies=secured)
    def pause_export(export_id: str):
        """Pause a queued or running export; resume carries on where it stopped."""
        try:
            record = manager.pause(export_id, True)
        except ExportError as error:
            fail(error, 409)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        return record

    @app.post("/exports/{export_id}/resume", tags=["exports"], dependencies=secured)
    def resume_export(export_id: str):
        try:
            record = manager.pause(export_id, False)
        except ExportError as error:
            fail(error, 409)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        return record

    @app.post(
        "/exports/{export_id}/rerun",
        tags=["exports"],
        dependencies=secured,
        status_code=201,
    )
    def rerun_export(export_id: str, request: Request):
        """Start the same export again (same sheets, format, profile and folder)."""
        try:
            record = manager.rerun(
                export_id,
                request_user(request, None, DEFAULT_USER),
                folder_scope(ctx.settings, request),
            )
        except ExportError as error:
            fail(error)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        return record

    @app.get("/exports/{export_id}/download", tags=["exports"], dependencies=secured)
    def download_export(export_id: str):
        record = manager.get(export_id)
        if record is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        path = manager.file_of(record)
        if record.get("state") != "completed" or not path.exists():
            raise HTTPException(409, f"Export is {record.get('state')}")
        return FileResponse(
            path, media_type=MEDIA_TYPES[record["format"]], filename=record["file_name"]
        )

    @app.delete("/exports/{export_id}", tags=["exports"], dependencies=secured)
    def delete_export(export_id: str):
        deleted = manager.delete(export_id)
        if deleted is None:
            raise HTTPException(404, f"Export '{export_id}' not found")
        if deleted is False:
            raise HTTPException(409, "The export is still running: cancel it first")
        return {"deleted": export_id}

    @app.get("/export-profiles", tags=["exports"], dependencies=secured)
    def list_profiles():
        return {"profiles": manager.list_profiles()}

    @app.put("/export-profiles/{name}", tags=["exports"], dependencies=secured)
    def put_profile(name: str, profile: Dict[str, Any] = Body(...)):
        try:
            return manager.save_profile(name, profile)
        except ExportError as error:
            fail(error)

    @app.delete("/export-profiles/{name}", tags=["exports"], dependencies=secured)
    def delete_profile(name: str):
        path = manager.profile_path(name)
        if not path.exists():
            raise HTTPException(404, f"No profile '{name}'")
        path.unlink()
        return {"deleted": name}

    return manager
