"""Serialize digest rows and the Result Contract with consistent redaction."""

import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from datetime import datetime, tzinfo
from functools import cache
from pathlib import Path, PurePath
from shutil import copyfileobj

from .common import (
    Activity, Session, SubagentRun, Turn, _codex_home, _home, _omp_agent_dir, _omp_registered_files, _project_name,
    _to_local_iso, source_paths,
)
from .file_index import index_directory

SCHEMA_VERSION = 1

_REDACT_RULES = [
    ("api-key",  re.compile(r'\bsk-[A-Za-z0-9_-]{10,}')),
    ("ghp",      re.compile(r'\b(?:ghp_|github_pat_)[A-Za-z0-9_]{10,}')),
    ("akia",     re.compile(r'\bAKIA[A-Z0-9]{16}\b')),
    ("bearer",   re.compile(r'\bBearer\s+[A-Za-z0-9\-._~+/=]{8,}')),
    ("key",      re.compile(
        r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?'
        r'-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'
    )),
    ("password", re.compile(
        r'(?:password|密码)\s*[:=]\s*[^\s\n]{4,}', re.IGNORECASE
    )),
]


def _redact(text: str, enabled: bool) -> tuple[str, int]:
    if not enabled:
        return text, 0
    count = 0
    for tag, pat in _REDACT_RULES:
        new, n = pat.subn(lambda m, t=tag: f"[REDACTED:{t}]", text)
        text = new
        count += n
    return text, count


def _redact_value(value, enabled: bool):
    """Redact every string at the JSON output boundary, including object keys."""
    if not enabled:
        return value, 0
    if isinstance(value, str):
        return _redact(value, True)
    count = 0
    if isinstance(value, list):
        items = []
        for item in value:
            clean, n = _redact_value(item, True)
            items.append(clean)
            count += n
        return items, count
    if isinstance(value, dict):
        items = {}
        for key, item in value.items():
            clean_key, key_count = _redact(key, True)
            clean, n = _redact_value(item, True)
            items[clean_key] = clean
            count += key_count + n
        return items, count
    return value, 0


def _trunc(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"…[+{len(text) - limit}]"


def _merged_pull_requests(activities: list[Activity]) -> list[dict]:
    pairs = dict.fromkeys(pair for activity in activities for pair in activity.merged_pull_requests)
    return [{"repository": repository, "number": number} for repository, number in pairs]


def _subagent_rows(runs: list[SubagentRun], tz: tzinfo) -> list[dict]:
    rows = []
    for run in runs:
        start, end = run.started_at, run.ended_at
        duration_ms = round((end.timestamp() - start.timestamp()) * 1000) if start and end else None
        rows.append({
            "taskId": run.task_id,
            "parentCallId": run.parent_call_id,
            "parentTaskId": run.parent_task_id,
            "agent": run.agent,
            "description": run.description,
            "status": run.status,
            "depth": run.depth,
            "startedAt": _to_local_iso(start, tz) if start is not None else None,
            "endedAt": _to_local_iso(end, tz) if end is not None else None,
            "durationMs": duration_ms if duration_ms is not None and duration_ms >= 0 else None,
            "outputPreview": run.output_preview,
            "transcriptAvailable": run.transcript_available,
            "tools": run.tools,
            "filesChanged": list(dict.fromkeys(run.activity.files_changed)),
            "commits": list(dict.fromkeys(run.activity.commits)),
            "skills": list(dict.fromkeys(run.activity.skills)),
        })
    return rows


def _trim_subagent_text(rows: list[dict]) -> None:
    for row in rows:
        row["description"] = _trunc(row["description"], 500)
        row["outputPreview"] = _trunc(row["outputPreview"], 500)


def _session_row(sess: Session, tz: tzinfo, project: str, redact: bool, *, level: str = "index") -> tuple[dict, int]:
    unassigned = sess.unassigned_activity
    activities = [*sess.turns, unassigned]
    row: dict = {
        "type":         "session",
        "agent":        sess.agent,
        "id":           sess.id,
        "title":        sess.title,
        "project":      project,
        "cwd":          sess.cwd,
        "branch":       sess.branch,
        "startedAt":    _to_local_iso(sess.started_at, tz) if sess.started_at else None,
        "activeFrom":   _to_local_iso(sess.active_from, tz),
        "activeTo":     _to_local_iso(sess.active_to, tz),
        "turnCount":    len(sess.turns),
        "firstPrompt":  sess.turns[0].prompt if sess.turns else "",
        "skills":       sess.skills,
        "filesChanged": list(dict.fromkeys(path for activity in activities for path in activity.files_changed)),
        "commits":      list(dict.fromkeys(commit for activity in activities for commit in activity.commits)),
        "subagentCount": sess.subagent_count,
    }
    if sess.agent == "omp":
        row["recap"] = sess.recap
    if sess.status is not None:
        row["status"] = sess.status
        row["endedAt"] = _to_local_iso(sess.ended_at, tz) if sess.ended_at is not None else None
        row["lastEventAt"] = _to_local_iso(sess.last_event_at, tz) if sess.last_event_at is not None else None
    if merged := _merged_pull_requests(activities):
        row["mergedPullRequests"] = merged
    if sess.unassigned_times or unassigned.subagent_runs:
        row["unassignedActivity"] = {
            "filesChanged": list(dict.fromkeys(unassigned.files_changed)),
            "commits": list(dict.fromkeys(unassigned.commits)),
            "skills": list(dict.fromkeys(unassigned.skills)),
            "mergedPullRequests": _merged_pull_requests([unassigned]),
            "subagentCount": len(unassigned.subagents),
        }
        if level == "turns" and unassigned.subagent_runs:
            tools = Counter()
            for run in unassigned.subagent_runs:
                tools.update(run.tools)
            row["unassignedActivity"]["tools"] = dict(tools)
            row["unassignedActivity"]["subagents"] = _subagent_rows(unassigned.subagent_runs, tz)
    row, total_redactions = _redact_value(row, redact)
    row["firstPrompt"] = _trunc(row["firstPrompt"], 200)
    _trim_subagent_text(row.get("unassignedActivity", {}).get("subagents", []))
    return row, total_redactions


def _turn_row(t: Turn, sess: Session, level: str, tz: tzinfo, redact: bool) -> tuple[dict, int]:
    row: dict = {
        "type":      "turn",
        "agent":     sess.agent,
        "sessionId": sess.id,
        "at":        _to_local_iso(t.at, tz),
        "prompt":    t.prompt,
    }
    if level == "turns":
        row["reply"]        = t.reply
        row["tools"]        = t.tools
        row["filesChanged"] = list(dict.fromkeys(t.files_changed))
        row["commits"]      = list(dict.fromkeys(t.commits))
        if t.merged_pull_requests:
            row["mergedPullRequests"] = _merged_pull_requests([t])
        if t.subagent_runs:
            row["subagents"] = _subagent_rows(t.subagent_runs, tz)
    row, total_redactions = _redact_value(row, redact)
    row["prompt"] = _trunc(row["prompt"], 500)
    if level == "turns":
        row["reply"] = _trunc(row["reply"], 1000)
        _trim_subagent_text(row.get("subagents", []))
    return row, total_redactions


def _is_existing_digest(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open(encoding="utf-8") as stream:
            meta = json.loads(stream.readline(1024 * 1024))
    except (UnicodeError, ValueError):
        return False
    if not isinstance(meta, dict) or not {"since", "until"}.issubset(meta):
        return False
    since, until = meta["since"], meta["until"]
    has_time = isinstance(since, str) and isinstance(until, str)
    project_only = since is None and until is None and isinstance(meta.get("projectPath"), str)
    return (
        meta.get("type") == "meta" and meta.get("schemaVersion") == SCHEMA_VERSION
        and meta.get("level") in ("index", "prompts", "turns")
        and (has_time or project_only) and isinstance(meta.get("timezone"), str)
        and isinstance(meta.get("counts"), dict) and isinstance(meta.get("sources"), dict)
        and all(type(meta["counts"].get(key)) is int for key in ("sessions", "turns", "redactions"))
    )


def _publish_digest(rows, data: dict, out_path: str | None) -> str:
    if out_path:
        target = Path(out_path)
        if target.is_symlink():
            raise OSError("output path must not be a symlink")
        resolved = target.resolve()
        home = _home()
        source_dirs = {root for agent in ("claude-code", "codex", "omp", "aipro") for root in source_paths(home, agent)}
        omp_data = _omp_agent_dir(home)
        source_dirs.update((home / ".claude/projects", home / ".codex", home / ".omp/agent", omp_data / "sessions",
                            home / ".aipro", index_directory(home)))
        registered = _omp_registered_files(source_paths(home, "omp")[2])
        protected = {
            (_codex_home(home) / "session_index.jsonl").resolve(),
            (omp_data / "history.db").resolve(),
            *(path.resolve() for path in registered),
        }
        if resolved in protected or any(
            resolved.is_relative_to(root.resolve()) for root in source_dirs
        ):
            raise OSError("output path must be outside session storage")
        exists = target.exists()
        if exists and not _is_existing_digest(target):
            raise OSError("output path already exists and is not a session digest")
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target = None

    staging = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="session-digest-",
                                         suffix=".jsonl", dir=target.parent if target else None,
                                         delete=False) as stream:
            staging = Path(stream.name)
            stream.write(json.dumps({"type": "meta", **data}) + "\n")
            rows.seek(0)
            copyfileobj(rows, stream)
        if target is None:
            result = str(staging)
            staging = None
            return result
        if exists:
            if not _is_existing_digest(target):
                raise OSError("output path changed while preparing the digest")
            staging.replace(target)
        else:
            os.link(staging, target)
        return out_path
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def write_digest(sessions: list[Session], sources: dict, *, level: str, since: datetime | None,
                 until: datetime | None, tz: tzinfo, redact: bool, out_path: str | None,
                 project_path: PurePath | None = None, project_name: Callable[[str], str] | None = None) -> dict:
    """Write the metadata first, followed by rows from matching sessions."""
    sessions.sort(key=lambda sess: sess.active_from)
    if project_name is None:
        project_name = cache(_project_name)
    total_turns = total_redactions = 0
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8") as rows:
        for sess in sessions:
            row, count = _session_row(sess, tz, project_name(sess.cwd), redact, level=level)
            total_redactions += count
            rows.write(json.dumps(row) + "\n")
            if level != "index":
                for turn in sess.turns:
                    row, count = _turn_row(turn, sess, level, tz, redact)
                    total_turns += 1
                    total_redactions += count
                    rows.write(json.dumps(row) + "\n")

        data = {
            "schemaVersion": SCHEMA_VERSION,
            "level": level,
            "since": _to_local_iso(since, tz) if since is not None else None,
            "until": _to_local_iso(until, tz) if until is not None else None,
            "timezone": getattr(tz, "key", str(tz)),
            "counts": {"sessions": len(sessions), "turns": total_turns,
                       "redactions": total_redactions},
            "sources": sources,
        }
        if project_path is not None:
            data["projectPath"] = str(project_path)
        data, metadata_redactions = _redact_value(data, redact)
        data["counts"]["redactions"] += metadata_redactions

        out_path = _publish_digest(rows, data, out_path)
    return {**data, "path": out_path}
