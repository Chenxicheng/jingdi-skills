"""Read AIPro v2 transcripts and assign child activity by dispatch ID."""

import json
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path

from ..common import (
    Activity, Session, SubagentRun, Turn, _git_commits, _in_time_range, _is_git_commit, _parse_iso, _rel_path,
    _session_path, source_paths,
)
from ..jsonl import read_jsonl


def _valid_event(event: dict) -> bool:
    if not isinstance(event.get("timestamp"), str):
        return False
    kind = event.get("type")
    if kind == "session_start":
        return isinstance(event.get("cwd", ""), str)
    if kind == "user_message":
        return isinstance(event.get("message_id"), str) and isinstance(event.get("text"), str)
    if kind == "assistant_text":
        return isinstance(event.get("text"), str)
    if kind == "tool_use":
        return (isinstance(event.get("tool_use_id"), str) and isinstance(event.get("tool_name"), str)
                and isinstance(event.get("input", {}), dict))
    if kind == "tool_result":
        return isinstance(event.get("tool_use_id"), str) and isinstance(event.get("success"), bool)
    return isinstance(kind, str)


def _read_transcript(path: Path, source: dict, tz: tzinfo) -> list[dict]:
    try:
        events, skipped = read_jsonl(path, _valid_event)
    except OSError:
        source["errors"].append(str(path))
        return []
    source["files"] += 1
    source["skippedLines"] += skipped
    valid = []
    for event in events:
        event["timestamp"] = _parse_iso(event["timestamp"], tz)
        if event["timestamp"] is None:
            source["skippedLines"] += 1
            # A bad user timestamp still breaks attribution to the previous Turn.
            if event["type"] != "user_message":
                continue
        valid.append(event)
    return valid


def _tool_results(events: list[dict]) -> dict[str, dict]:
    return {event["tool_use_id"]: event for event in events if event["type"] == "tool_result"}


def _collect_tool(event: dict, result: dict, cwd: str, home: Path,
                  activity: Activity, tools: dict[str, int]) -> None:
    name = event["tool_name"]
    tools[name] = tools.get(name, 0) + 1
    arguments = event.get("input", {})
    if name == "Skill" and isinstance(skill := arguments.get("name"), str) and skill:
        activity.skills.append(skill)
    if result.get("success") is not True:
        return
    if name in ("Edit", "Write") and isinstance(path := arguments.get("path"), str) and path:
        activity.files_changed.append(_rel_path(path, cwd, home))
    if name == "Bash" and isinstance(output := result.get("output"), str) and _is_git_commit(arguments.get("command")):
        activity.commits.extend(_git_commits(output))


def _text(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _milliseconds(value, tz: tzinfo) -> datetime | None:
    if type(value) is not int:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=tz)
    except (OSError, OverflowError, ValueError):
        return None


def _read_runs(paths: list[Path], source: dict, tz: tzinfo) -> dict[str, SubagentRun]:
    def valid_record(record: dict) -> bool:
        if record.get("type") != "agent-run.put":
            return True
        run = record.get("run")
        return isinstance(run, dict) and _text(run.get("id")) is not None

    def project_record(record: dict) -> dict | None:
        return record["run"] if record.get("type") == "agent-run.put" else None

    runs: dict[str, SubagentRun] = {}
    for path in paths:
        try:
            records, skipped = read_jsonl(path, valid_record, project_record=project_record)
        except OSError:
            source["errors"].append(str(path))
            continue
        source["skippedLines"] += skipped
        for record in records:
            task_id = record["id"]
            run = runs.get(task_id)
            if run is None:
                run = runs[task_id] = SubagentRun(task_id)
            run.parent_call_id = _text(record.get("parentCallId")) or run.parent_call_id
            run.agent = _text(record.get("agent")) or run.agent
            run.description = _text(record.get("description")) or run.description
            times = record.get("time")
            ended_at = None
            if isinstance(times, dict):
                run.started_at = _milliseconds(times.get("created"), tz) or run.started_at
                ended_at = _milliseconds(times.get("completed"), tz)
            if run.ended_at is None or (ended_at is not None and ended_at >= run.ended_at):
                run.status = _text(record.get("status")) or run.status
                run.ended_at = ended_at or run.ended_at
            if type(depth := record.get("depth")) is int and depth >= 0:
                run.depth = depth
    return runs


def _apply_task_event(run: SubagentRun, event: dict, transcript_starts: dict[str, datetime]) -> None:
    run.agent = run.agent or _text(event.get("agent"))
    at = event["timestamp"]
    if event["type"] == "task_start":
        earlier = transcript_starts.get(run.task_id)
        if earlier is None or at < earlier:
            transcript_starts[run.task_id] = at
            run.started_at = at
        run.description = _text(event.get("description")) or run.description
    elif run.ended_at is None or at >= run.ended_at:
        run.ended_at = at
        run.status = _text(event.get("status")) or run.status
        run.output_preview = _text(event.get("output_preview")) or run.output_preview


def _fold_subagents(session: Session, events: list[dict], source: dict, base: Path, home: Path, tz: tzinfo,
                    owners: dict[str, Turn], seen_calls: set[str], includes: Callable[[datetime | None], bool]) -> None:
    sid, cwd = session.id, session.cwd
    children = sorted((base / sid / "agents").glob("*.jsonl"))
    state = base.parent / "sessions"
    main_state = state / f"{sid}.jsonl"
    paths = [main_state] if main_state.exists() else []
    paths.extend(sorted((state / sid / "agents").glob("*/*.jsonl")))
    runs = _read_runs(paths, source, tz)
    transcript_starts: dict[str, datetime] = {}
    for event in events:
        if event["type"] in ("task_start", "task_complete") and (task_id := _text(event.get("task_id"))):
            run = runs.setdefault(task_id, SubagentRun(task_id))
            _apply_task_event(run, event, transcript_starts)

    child_dispatches: dict[str, str] = {}
    for path in children:
        child = _read_transcript(path, source, tz)
        if not child:
            continue
        run = runs.setdefault(path.stem, SubagentRun(path.stem))
        run.transcript_available = True
        direct_owner = owners.get(run.parent_call_id or "")
        # Aggregate one unresolved child at a time so its raw tool outputs can be released.
        collect_tools = direct_owner is None or includes(direct_owner.at)
        results = _tool_results(child) if collect_tools else {}
        for event in child:
            if event["type"] in ("task_start", "task_complete") and (task_id := _text(event.get("task_id"))):
                described = runs.setdefault(task_id, SubagentRun(task_id))
                _apply_task_event(described, event, transcript_starts)
            if event["type"] == "tool_use" and (call := event["tool_use_id"]) not in seen_calls:
                seen_calls.add(call)
                if event["tool_name"] == "Agent":
                    child_dispatches[call] = run.task_id
                if collect_tools:
                    _collect_tool(event, results.get(call, {}), cwd, home, run.activity, run.tools)
        if run.started_at is None:
            run.started_at = next((event["timestamp"] for event in child if event["timestamp"] is not None), None)

    for run in runs.values():
        run.parent_task_id = child_dispatches.get(run.parent_call_id or "")
    resolved: dict[str, Turn | None] = {}
    for run in runs.values():
        # Resolve a chain once, including incomplete or cyclic task records.
        trail: set[str] = set()
        cursor: SubagentRun | None = run
        owner = None
        while cursor is not None and cursor.task_id not in trail:
            if cursor.task_id in resolved:
                owner = resolved[cursor.task_id]
                break
            trail.add(cursor.task_id)
            owner = owners.get(cursor.parent_call_id or "")
            if owner is not None:
                break
            cursor = runs.get(cursor.parent_task_id or "")
        resolved.update(dict.fromkeys(trail, owner))
        if not includes(owner.at if owner is not None else run.started_at):
            continue
        if owner is not None:
            for name, count in run.tools.items():
                owner.tools[name] = owner.tools.get(name, 0) + count
        elif run.started_at is not None:
            session.unassigned_times.append(run.started_at)
        activity = owner if owner is not None else session.unassigned_activity
        activity.files_changed.extend(run.activity.files_changed)
        activity.commits.extend(run.activity.commits)
        activity.skills.extend(run.activity.skills)
        activity.subagents.add(run.task_id)
        activity.subagent_runs.append(run)


def load_aipro_sessions(
    home: Path,
    since: datetime | None,
    until: datetime | None,
    session_filter: set | None,
    tz: tzinfo,
    *, matches_project: Callable[[str], bool] | None = None, use_project_index: bool = False,
) -> tuple[list[Session], dict]:
    source = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
    base = source_paths(home, "aipro")[0]
    if not base.is_dir():
        source["status"] = "absent"
        return [], source

    root = base.parent
    session_files = sorted(path for path in base.glob("*.jsonl")
                           if not session_filter or matches_project is not None or f"aipro:{path.stem}" in session_filter)
    session_ids = {path.stem for path in session_files}
    metadata = {}
    for path in sorted((root / "storage/session").glob("*/*.json")):
        if path.stem not in session_ids:
            continue
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            source["errors"].append(str(path))
            continue
        if not isinstance(entry, dict) or entry.get("id") != path.stem:
            source["errors"].append(str(path))
            continue
        metadata.setdefault(path.stem, entry)

    sessions = []
    for path in session_files:
        sid = path.stem
        selected = not session_filter or f"aipro:{sid}" in session_filter
        entry = metadata.get(sid, {})
        cwd = _text(entry.get("directory")) or ""
        indexed_directory = "\x00" not in cwd and _session_path(cwd).is_absolute()
        project_match = False
        use_index = indexed_directory and use_project_index and matches_project is not None
        if use_index:
            if not selected:
                continue
            project_match = matches_project(cwd)
            if since is None and not project_match:
                continue
        events = _read_transcript(path, source, tz)
        if not events:
            continue
        header = next((event for event in events if event["type"] == "session_start"), {})
        if not indexed_directory:
            cwd = header.get("cwd", "")
        if not use_index:
            project_match = matches_project is not None and matches_project(cwd)
        if not selected or (since is None and not project_match):
            continue
        title = entry.get("title")
        started_at = header.get("timestamp") or next((event["timestamp"] for event in events
                                                      if event["timestamp"] is not None), None)
        session = Session("aipro", sid, title if isinstance(title, str) and title else sid, cwd, started_at=started_at)
        session.status = "unknown"

        def includes(at: datetime | None) -> bool:
            return project_match or (at is not None and _in_time_range(at, since, until))

        turns: dict[str, Turn] = {}
        results: dict[str, dict] | None = None
        owners: dict[str, Turn] = {}
        seen_calls: set[str] = set()
        current: Turn | None = None
        lifecycle_at = None
        for event in events:
            kind = event["type"]
            at = event["timestamp"]
            if at is not None and (session.last_event_at is None or at > session.last_event_at):
                session.last_event_at = at
            if event.get("task_id"):
                continue
            if (kind in ("session_start", "user_message", "session_end") and at is not None
                    and (lifecycle_at is None or at >= lifecycle_at)):
                lifecycle_at = at
                session.status = (_text(event.get("reason")) or "unknown") if kind == "session_end" else "unknown"
                session.ended_at = at if kind == "session_end" else None
            if kind == "user_message" and event["text"].strip():
                if at is None:
                    current = None
                    continue
                current = turns.get(event["message_id"])
                if current is None:
                    current = Turn(at, event["text"].strip())
                    turns[event["message_id"]] = current
            elif current is not None and kind == "assistant_text" and event["text"].strip():
                current.reply = event["text"].strip()
            elif current is not None and kind == "tool_use":
                call = event["tool_use_id"]
                if call in seen_calls:
                    continue
                seen_calls.add(call)
                if event["tool_name"] == "Agent":
                    owners[call] = current
                if includes(current.at):
                    if results is None:
                        results = _tool_results(events)
                    _collect_tool(event, results.get(call, {}), cwd, home, current, current.tools)

        session.turns = sorted((turn for turn in turns.values() if includes(turn.at)), key=lambda turn: turn.at)
        _fold_subagents(session, events, source, base, home, tz, owners, seen_calls, includes)

        if session.unassigned_activity.subagent_runs and not session.turns and not session.unassigned_times:
            if session.started_at is not None:
                session.unassigned_times.append(session.started_at)
        if session.turns or session.unassigned_times:
            activities = [*session.turns, session.unassigned_activity]
            session.subagent_count = len(set().union(*(activity.subagents for activity in activities)))
            session.skills = list(dict.fromkeys(skill for activity in activities for skill in activity.skills))
            sessions.append(session)

    if source["errors"]:
        source["status"] = "error"
    return sessions, source
