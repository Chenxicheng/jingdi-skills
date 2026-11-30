"""Read omp sessions along their active branch."""
from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, tzinfo
from pathlib import Path
from urllib.parse import quote_from_bytes

from ..common import (
    Session, Turn, _git_commits, _in_time_range, _is_git_commit, _omp_agent_dir, _omp_registered_files,
    _parse_iso, _rel_path, _result_text, source_paths,
)
from ..jsonl import read_jsonl

_OMP_SKILL_PATH = re.compile(r'(?:^|/)([\w-]+)/SKILL\.md$')


def _valid_message(message) -> bool:
    if not isinstance(message, dict):
        return False
    role = message.get("role")
    if role not in ("user", "assistant", "toolResult"):
        return True
    content = message.get("content", [])
    if role == "user" and isinstance(content, str):
        return True
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            return False
        if block.get("type") == "text" and not isinstance(block.get("text"), str):
            return False
        if block.get("type") == "toolCall":
            args = block.get("arguments", {})
            if (not isinstance(block.get("name", ""), str) or not isinstance(args, dict)
                    or not isinstance(args.get("path", ""), str)):
                return False
    return True


def _omp_project_record(record: dict) -> dict:
    message = record.get("message")
    if isinstance(message, dict):
        for field in ("providerPayload", "contextSnapshot", "details", "usage"):
            message.pop(field, None)
        content = message.get("content")
        if message.get("role") == "toolResult" and isinstance(content, list):
            text_blocks = [block for block in content if isinstance(block, dict)
                           and block.get("type") == "text" and isinstance(block.get("text"), str)]
            if all("[" not in block["text"] for block in text_blocks):
                for block in text_blocks:
                    block["text"] = ""
    return record


def load_omp_sessions(
    home: Path,
    since: datetime | None,
    until: datetime | None,
    session_filter: set | None,
    tz: tzinfo,
    *, matches_project: Callable[[str], bool] | None = None,
) -> tuple[list[Session], dict]:
    src = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
    base, archive, registry = source_paths(home, "omp")
    if not any(root.is_dir() for root in (base, archive, registry)):
        src["status"] = "absent"
        return [], src

    recap_map: dict[str, str] = {}
    db_path = _omp_agent_dir(home) / "history.db"
    if db_path.is_file():
        try:
            encoded_path = quote_from_bytes(os.fsencode(db_path.resolve().as_posix()), safe="/:")
            with closing(sqlite3.connect(f"file:{encoded_path}?mode=ro", uri=True)) as con:
                recap_map.update(con.execute("SELECT session_id, recap FROM session_recaps"))
        except sqlite3.Error:
            pass

    sessions: list[Session] = []
    active = sorted([*base.glob("*.jsonl"), *base.glob("*/*.jsonl")])
    archived = sorted([*archive.glob("*.jsonl.gz"), *archive.glob("*/*.jsonl.gz")])
    candidates = dict.fromkeys([*active, *_omp_registered_files(registry), *archived])
    seen_ids: set[str] = set()
    for sess_file in candidates:
        if not sess_file.is_file():
            continue
        try:
            if matches_project is None and since is not None and sess_file.stat().st_mtime < since.timestamp():
                continue
        except OSError:
            continue
        try:
            records, skipped = read_jsonl(sess_file, project_record=_omp_project_record)
        except (OSError, PermissionError):
            src["errors"].append(str(sess_file))
            continue
        src["files"] += 1
        src["skippedLines"] += skipped

        valid_records = []
        for r in records:
            if any(not isinstance(r.get(key), (str, type(None))) for key in ("id", "parentId")):
                src["skippedLines"] += 1
                continue
            kind = r.get("type")
            if (
                kind == "session"
                and (not isinstance(r.get("id", sess_file.stem), str)
                     or not isinstance(r.get("cwd", ""), str)
                     or not isinstance(r.get("timestamp", ""), str)
                     or not isinstance(r.get("title", ""), str)
                     or type(r.get("version", 1)) is not int)
                or kind in ("title", "title_change") and not isinstance(r.get("title", ""), str)
                or kind == "message"
                and (not isinstance(r.get("timestamp", ""), str) or not _valid_message(r.get("message")))
            ):
                src["skippedLines"] += 1
                # Keep branch links so valid messages on either side stay connected.
                r = {"id": r.get("id"), "parentId": r.get("parentId")}
            valid_records.append(r)
        records = valid_records
        sess_rec = next((r for r in records if r.get("type") == "session"), None)
        if sess_rec is None:
            continue
        sid = sess_rec.get("id", sess_file.stem)
        if sid in seen_ids:
            continue
        cwd = sess_rec.get("cwd", "")
        project_match = matches_project is not None and matches_project(cwd)
        if session_filter and f"omp:{sid}" not in session_filter:
            continue
        if since is None and not project_match:
            continue

        slot = next((r for r in records if r.get("type") == "title"), None)
        if slot is not None:
            title = slot.get("title") or sid
        else:
            title = next((r["title"] for r in reversed(records) if r.get("type") == "title_change" and r.get("title")),
                         sess_rec.get("title") or sid)
        sess = Session("omp", sid, title, cwd, started_at=_parse_iso(sess_rec.get("timestamp", ""), tz),
                       recap=recap_map.get(sid))

        entries = [r for r in records if r.get("type") not in ("session", "title")]
        if sess_rec.get("version", 1) < 2:
            # v1 entries are linear and do not have parent ids.
            branch_records = entries
        else:
            by_id = {r["id"]: r for r in entries if r.get("id")}
            cur = next((r for r in reversed(entries) if r.get("id")), None)
            branch_records = []
            branch_ids = set()
            while cur is not None and cur["id"] not in branch_ids:
                branch_ids.add(cur["id"])
                branch_records.append(cur)
                cur = by_id.get(cur.get("parentId"))
            branch_records.reverse()

        tool_results = {}
        for r in branch_records:
            if r.get("type") == "message":
                message = r["message"]
                if message.get("role") == "toolResult" and isinstance(call_id := message.get("toolCallId"), str):
                    tool_results[call_id] = message
        user_entries: list[tuple[int, datetime, str]] = []
        for pos, r in enumerate(branch_records):
            if r.get("type") != "message":
                continue
            m = r.get("message") or {}
            if m.get("role") != "user":
                continue
            if m.get("attribution") == "agent" or m.get("synthetic"):
                continue
            ts_str = r.get("timestamp", "")
            at = _parse_iso(ts_str, tz)
            if at is None:
                ms = m.get("timestamp")
                if ms is not None:
                    try:
                        at = datetime.fromtimestamp(ms / 1000, tz=tz)
                    except (TypeError, ValueError, OverflowError, OSError):
                        src["skippedLines"] += 1
            if at is None:
                continue
            prompt = _result_text(m.get("content")).strip()
            if not prompt:
                continue
            user_entries.append((pos, at, prompt))

        for i, (start, at, prompt) in enumerate(user_entries):
            if not (project_match or _in_time_range(at, since, until)):
                continue
            end = user_entries[i + 1][0] if i + 1 < len(user_entries) else len(branch_records)
            trecs = branch_records[start:end]

            reply = ""
            for r in reversed(trecs):
                if r.get("type") != "message":
                    continue
                m = r.get("message") or {}
                if m.get("role") != "assistant":
                    continue
                for c in reversed(m.get("content", [])):
                    if c.get("type") == "text":
                        reply = c["text"]; break
                if reply:
                    break

            tools: dict[str, int] = {}
            files: list[str] = []
            commits: list[str] = []
            skills_t: list[str] = []
            seen_files: set[str] = set()
            for r in trecs:
                if r.get("type") != "message":
                    continue
                m = r.get("message") or {}
                if m.get("role") != "assistant":
                    continue
                for c in m.get("content", []):
                    if c.get("type") != "toolCall":
                        continue
                    name = c.get("name", "")
                    tools[name] = tools.get(name, 0) + 1
                    args = c.get("arguments") or {}
                    if name in ("edit", "write", "bash"):
                        call_id = c.get("id")
                        result = tool_results.get(call_id) if isinstance(call_id, str) else None
                        if result is not None and result.get("isError", False) is False:
                            if name in ("edit", "write") and (path := args.get("path")) and path not in seen_files:
                                seen_files.add(path)
                                files.append(_rel_path(path, cwd, home))
                            elif name == "bash" and _is_git_commit(args.get("command")):
                                commits.extend(_git_commits(_result_text(result.get("content"))))
                    if name == "read":
                        path = args.get("path", "")
                        if path.startswith("skill://"):
                            skill = path.removeprefix("skill://").partition("/")[0]
                        else:
                            match = _OMP_SKILL_PATH.search(path)
                            skill = match[1] if match else ""
                        if skill:
                            skills_t.append(skill)

            sess.skills = list(dict.fromkeys(sess.skills + skills_t))
            sess.turns.append(Turn(at, prompt, reply, tools, files, list(dict.fromkeys(commits))))

        if sess.turns:
            seen_ids.add(sid)
            sessions.append(sess)

    if src["errors"]:
        src["status"] = "error"
    return sessions, src
