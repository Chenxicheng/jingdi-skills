"""Read JSONL session files, including gzip and zstd archives."""

import gzip
import json
import zlib
from collections.abc import Callable
from pathlib import Path

try:
    from compression import zstd
except ImportError:
    zstd = None


def _open_jsonl(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    if path.suffix == ".zst":
        if zstd is None:
            raise OSError("zstd unavailable")
        return zstd.open(path, "rt", encoding="utf-8")
    return path.open(encoding="utf-8")


def read_jsonl(path: Path, valid_record: Callable[[dict], bool] | None = None, *,
               project_record: Callable[[dict], dict | None] | None = None) -> tuple[list[dict], int]:
    records, skipped = [], 0
    read_errors = (OSError, UnicodeError, EOFError, zlib.error)
    if zstd is not None:
        read_errors += (zstd.ZstdError,)
    try:
        with _open_jsonl(path) as fh:
            for line in fh:
                if line.isspace():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if not isinstance(record, dict) or (valid_record is not None and not valid_record(record)):
                    skipped += 1
                    continue
                projected = project_record(record) if project_record is not None else record
                if projected is not None:
                    records.append(projected)
    except read_errors as exc:
        raise OSError(f"cannot read session file: {path}") from exc
    return records, skipped


class Source(dict):
    def __init__(self):
        super().__init__(status="ok", files=0, skippedLines=0, errors=[])

    def error(self, path: Path | str) -> None:
        self["status"] = "error"
        self["errors"].append(str(path))

    def read(self, path: Path, valid_record: Callable[[dict], bool] | None = None, *,
             project_record: Callable[[dict], dict | None] | None = None, count_file: bool = True) -> list[dict] | None:
        try:
            records, skipped = read_jsonl(path, valid_record, project_record=project_record)
        except OSError:
            self.error(path)
            return None
        self["files"] += count_file
        self["skippedLines"] += skipped
        return records
