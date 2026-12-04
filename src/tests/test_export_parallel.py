"""Export rows built in worker processes, progress, and Excel temp-file cleanup."""

import glob
import json
import multiprocessing
import random
import tempfile
from concurrent.futures import ProcessPoolExecutor

import pytest

import src.api.exports as exports_module
import src.export.parallel as parallel
from src.export import ExportProfile, LossyCastError, export_results
from src.export.parallel import ParallelRows
from src.export.profile import Column
from src.export.writers import write_xlsx
from src.synth.render import default_spec, random_answers, render_sheet
from src.tests.test_api import make_client, png_bytes, wait_for_job
from src.tests.test_export import INFO, fake_result

# q1 holds letters: as int it fails to cast (left empty and counted, or
# refused with strictCast), so the failure bookkeeping is exercised too
PROFILE = {"fields": [{"field": "Roll"}, {"field": "q1", "type": "int"}]}


@pytest.fixture(scope="module")
def pool():
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=2, mp_context=context) as executor:
        yield executor


def write_results(tmp_path, count):
    results, paths = [], []
    for index in range(count):
        result = fake_result(
            index,
            roll=f"{index % 1000:03d}",
            q1="7" if index % 3 else "A",
            flagged=index % 5 == 0,
            corrected=index % 7 == 0,
        )
        path = tmp_path / f"r{index}.json"
        path.write_text(json.dumps(result))
        results.append(result)
        paths.append(str(path))
    # A sheet whose result.json is gone is skipped, as in a serial export
    paths.insert(3, str(tmp_path / "missing.json"))
    return results, paths


def export(tmp_path, name, results, profile, row_source=None, fmt="csv"):
    out = tmp_path / name
    report = export_results(
        lambda: iter(results),
        fmt,
        out,
        ExportProfile.from_dict(profile),
        [INFO],
        row_source=row_source,
    )
    return out, report


def test_parallel_rows_match_serial(tmp_path, pool, monkeypatch):
    monkeypatch.setattr(parallel, "CHUNK", 7)
    results, paths = write_results(tmp_path, 60)
    profile = ExportProfile.from_dict(PROFILE)

    def source(builder):
        rows = ParallelRows(
            pool, iter(paths), builder.columns, profile, builder.custom_labels, ahead=3
        )
        return rows.rows(builder)

    serial, serial_report = export(tmp_path, "serial.csv", results, PROFILE)
    fast, fast_report = export(tmp_path, "fast.csv", results, PROFILE, source)
    assert fast.read_bytes() == serial.read_bytes()
    assert fast_report["rows"] == serial_report["rows"] == 60
    assert fast_report["cast_failures"] == serial_report["cast_failures"] == 20
    assert fast_report["warnings"] == serial_report["warnings"]


def test_parallel_refusal_reaches_the_caller(tmp_path, pool):
    results, paths = write_results(tmp_path, 10)
    strict = {**PROFILE, "strictCast": True}
    profile = ExportProfile.from_dict(strict)

    def source(builder):
        return ParallelRows(
            pool, iter(paths), builder.columns, profile, builder.custom_labels
        ).rows(builder)

    with pytest.raises(LossyCastError, match="not a whole number"):
        export(tmp_path, "x.csv", results, strict, source)


def test_parallel_check_stops_between_chunks(tmp_path, pool, monkeypatch):
    monkeypatch.setattr(parallel, "CHUNK", 5)
    results, paths = write_results(tmp_path, 40)
    profile = ExportProfile.from_dict(PROFILE)
    calls = []

    class Stop(Exception):
        pass

    def check():
        calls.append(1)
        if len(calls) > 4:
            raise Stop()

    def source(builder):
        return ParallelRows(
            pool, iter(paths), builder.columns, profile, builder.custom_labels, ahead=2
        ).rows(builder, check)

    with pytest.raises(Stop):
        export(tmp_path, "x.csv", results, PROFILE, source)


def test_failed_xlsx_leaves_no_temp_file(tmp_path):
    pattern = tempfile.gettempdir() + "/openpyxl.*"
    before = set(glob.glob(pattern))

    def rows():
        for index in range(5000):
            if index == 4000:
                raise RuntimeError("cancelled")
            yield [str(index)], [None]

    with pytest.raises(RuntimeError):
        write_xlsx(tmp_path / "x.xlsx", [Column("a", "field", "a")], rows(), {})
    assert set(glob.glob(pattern)) - before == set()


@pytest.mark.parametrize("mode", ["table", "sheets", "both"])
def test_pdf_reports_progress(tmp_path, mode):
    seen = []
    export_results(
        lambda: iter([fake_result(i) for i in range(4)]),
        "pdf",
        tmp_path / "x.pdf",
        ExportProfile.from_dict({"pdf": {"mode": mode}}),
        [INFO],
        total=4,
        progress=seen.append,
    )
    assert seen and seen[0] == 0


def test_api_parallel_export_is_identical(tmp_path, monkeypatch):
    spec = default_spec(questions=6, roll_digits=3, with_zones=False)
    rng = random.Random(11)
    with make_client(tmp_path, export_workers=2) as client:
        template = spec.to_template(pre_processors=[])
        template_id = client.post(
            "/templates",
            files=[
                ("files", ("template.json", json.dumps(template), "application/json"))
            ],
            data={"name": "Par"},
        ).json()["id"]
        files = []
        for i in range(4):
            image, _ = render_sheet(spec, random_answers(spec, rng), rng=rng)
            files.append(("files", (f"p{i}.png", png_bytes(image), "image/png")))
        job = client.post(
            "/jobs", data={"template_id": template_id}, files=files
        ).json()
        job = wait_for_job(client, job["id"])
        body = {"format": "csv", "filters": {"job_id": job["id"]}, "wait": True}

        serial = client.post("/exports", json=body).json()
        monkeypatch.setattr(exports_module, "PARALLEL_MIN_SHEETS", 1)
        assert client.app.state.ctx.exports.use_parallel(serial)
        fast = client.post("/exports", json=body).json()

        assert serial["state"] == fast["state"] == "completed", (serial, fast)
        assert fast["rows"] == serial["rows"] == 4
        assert (
            client.get(fast["download_url"]).content
            == client.get(serial["download_url"]).content
        )


def test_xlsx_says_when_it_is_finishing(tmp_path):
    calls = []
    export_results(
        lambda: iter([fake_result(i) for i in range(3)]),
        "xlsx",
        tmp_path / "x.xlsx",
        ExportProfile.from_dict({}),
        [INFO],
        progress=lambda done, phase=None: calls.append((done, phase)),
    )
    assert calls[-1] == (3, "finishing")
