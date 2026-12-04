"""
Build export rows in worker processes.

Reading each sheet's result.json and turning it into typed cells is CPU work
(JSON parsing plus one cast per column). Done in a thread of the server it
uses one core and holds the interpreter lock, so the whole GUI slows down
while an export runs. Here worker processes read and build chunks of sheets;
the caller gets the rows back in the same order as a serial export and only
writes them, so the file is byte for byte the same.

    source = ParallelRows(pool, paths, columns, profile, custom_labels)
    for values, states in source.rows(builder, check=...):
        ...

Workers are plain functions over picklable data (Column, ExportProfile and
dicts), so any start method works, including Windows' spawn.
"""

import json
from collections import deque
from pathlib import Path

from src.export.rows import RowBuilder

# Sheets per task: big enough that the pickling round trip is small next to
# the work, small enough that progress, Pause and Cancel act within a moment
CHUNK = 250


def _read(path):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def build_chunk(paths, columns, profile, custom_labels):
    """
    Worker side: (rows, cast_failures, failure_examples) for a list of
    result.json paths. A missing or unreadable file is skipped, as in a serial
    export. LossyCastError / ExportError travel back to the caller.
    """
    builder = RowBuilder(columns, profile, custom_labels)
    rows = []
    for path in paths:
        result = _read(path)
        if result:
            rows.append(builder.build(result))
    return rows, builder.cast_failures, builder.failure_examples


def chunks(items, size=None):
    size = size or CHUNK
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


class ParallelRows:
    """Ordered rows from a pool; at most `ahead` chunks are in flight."""

    def __init__(self, pool, paths, columns, profile, custom_labels, ahead=None):
        self.pool = pool
        self.paths = paths
        self.args = (columns, profile, custom_labels)
        workers = getattr(pool, "_max_workers", 4) or 4
        self.ahead = ahead or workers * 2

    def rows(self, builder, check=None):
        """
        Yield (values, states). check() runs before each chunk is handed out
        and before each chunk's rows are passed on: it may block (Pause) or
        raise (Cancel); pending chunks are then dropped.
        Cast failures found by the workers are added to `builder`, so the
        report reads the same as a serial export's.
        """
        pending = deque()
        source = chunks(self.paths)
        try:
            while True:
                while len(pending) < self.ahead:
                    batch = next(source, None)
                    if batch is None:
                        break
                    if check:
                        check()
                    pending.append(self.pool.submit(build_chunk, batch, *self.args))
                if not pending:
                    return
                rows, failures, examples = pending.popleft().result()
                if check:
                    check()
                builder.cast_failures += failures
                room = 10 - len(builder.failure_examples)
                if room > 0:
                    builder.failure_examples.extend(examples[:room])
                builder.rows += len(rows)
                yield from rows
        finally:
            for future in pending:
                future.cancel()
