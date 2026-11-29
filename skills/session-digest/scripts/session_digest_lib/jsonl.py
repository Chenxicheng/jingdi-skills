"""Read JSONL session files, including zstd archives."""

import json
from collections.abc import Callable
from pathlib import Path

try:
    from compression import zstd
except ImportError:
    zstd = None


def _open_jsonl(path: Path):
    if path.suffix == ".zst":
        if zstd is None:
            raise OSError("zstd unavailable")
        return zstd.open(path, "rt", encoding="utf-8")
    return path.open(encoding="utf-8")


def read_jsonl(path: Path, valid_record: Callable[[dict], bool] | None = None, *,
               project_record: Callable[[dict], dict] | None = None) -> tuple[list[dict], int]:
    records, skipped = [], 0
    read_errors = (OSError, UnicodeError, EOFError)
    if zstd is not None:
        read_errors += (zstd.ZstdError,)
    try:
        with _open_jsonl(path) as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if not isinstance(record, dict) or (valid_record is not None and not valid_record(record)):
                    skipped += 1
                    continue
                records.append(project_record(record) if project_record is not None else record)
    except read_errors as exc:
        raise OSError(f"cannot read session file: {path}") from exc
    return records, skipped
