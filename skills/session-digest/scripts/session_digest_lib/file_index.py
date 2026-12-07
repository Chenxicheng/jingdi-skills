"""Cache validated JSONL metadata by file identity, independent of the query."""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

from .jsonl import Source


def index_directory(home: Path) -> Path:
    return home / ".cache/session-digest"


def _fingerprint(path: Path) -> str | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"


class FileIndex:
    def __init__(self, home: Path, source_name: str):
        self.directory = index_directory(home)
        self.source_name = source_name
        self.db: sqlite3.Connection | None = None
        self.pending: list[tuple[str, str, str, str, int]] = []

    def __enter__(self):
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Bump the filename version when a source's indexed metadata or validation changes.
            self.db = sqlite3.connect(self.directory / "files-v1.sqlite3", timeout=0.05)
            self.db.execute("""CREATE TABLE IF NOT EXISTS files (
                source TEXT, path TEXT, fingerprint TEXT, metadata TEXT, skipped INTEGER,
                PRIMARY KEY (source, path))""")
        except (OSError, sqlite3.Error):
            if self.db is not None:
                self.db.close()
            self.db = None
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.db is not None:
            try:
                if exc_type is None and self.pending:
                    with self.db:
                        self.db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?)", self.pending)
            except (sqlite3.Error, UnicodeError):
                pass
            finally:
                self.db.close()

    def inspect(self, path: Path, source: Source, valid_record: Callable[[dict], bool],
                summarize: Callable[[list[dict]], dict], *,
                project_record: Callable[[dict], dict | None]) -> tuple[dict, list[dict] | None] | None:
        key = (self.source_name, str(path.absolute()))
        fingerprint = _fingerprint(path) if self.db is not None else None
        if self.db is not None and fingerprint is not None:
            try:
                hit = self.db.execute("SELECT metadata, skipped FROM files WHERE source = ? AND path = ? AND fingerprint = ?",
                                      (*key, fingerprint)).fetchone()
                if hit is not None:
                    encoded, skipped = hit
                    metadata = json.loads(encoded)
                    if isinstance(metadata, dict) and type(skipped) is int and skipped >= 0:
                        source["files"] += 1
                        source["skippedLines"] += skipped
                        return metadata, None
            except sqlite3.Error:
                self.db.close()
                self.db = None
                fingerprint = None
            except (ValueError, TypeError):
                pass

        skipped_before = source["skippedLines"]
        records = source.read(path, valid_record, project_record=project_record)
        if records is None:
            return None
        metadata = summarize(records)
        if fingerprint is not None and fingerprint == _fingerprint(path):
            self.pending.append((*key, fingerprint, json.dumps(metadata), source["skippedLines"] - skipped_before))
        return metadata, records
