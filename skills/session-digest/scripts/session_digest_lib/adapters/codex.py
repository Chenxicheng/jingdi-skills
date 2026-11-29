"""Codex session adapter for session_digest."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from pathlib import Path

from ..common import Activity, Session, Turn, _git_commits, _is_git_commit, _parse_iso, _rel_path, source_paths
from ..jsonl import read_jsonl

_CODEX_WRAP = re.compile(r'^\s*<([a-z_][\w-]*)(?:\s[^>]*)?>.*</\1>\s*$', re.S)
_CODEX_AGMD = re.compile(r'^# AGENTS\.md instructions')
_CODEX_PATCH_HDR = re.compile(r'^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$', re.M)
_CODEX_SKILL_NM = re.compile(r'<skill>\s*<name>(.*?)</name>', re.S)
_CODEX_SKILL_PTH = re.compile(r'/([\w-]+)/SKILL\.md')
_CODEX_TOOL_CALL = re.compile(r'\btools\.([A-Za-z_]\w*)\s*\(')
_JS_STRING = re.compile(r'''//[^\r\n]*|/\*[\s\S]*?\*/|(?P<quote>["'`])(?P<body>(?:\\[\s\S]|(?!(?P=quote))[^\\])*)(?P=quote)''')
_JS_ESCAPE = re.compile(r'\\(?:u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r?\n|.)')
@dataclass(slots=True)
class _Task:
    at: datetime | None
    task_id: str | None = None
    parent_turn_id: str | None = None
    ended_at: datetime | None = None
    turns: list[Turn] = field(default_factory=list)
    activity: Activity = field(default_factory=Activity)


def _valid_codex_record(record: dict) -> bool:
    payload = record.get("payload", {})
    if not isinstance(payload, dict):
        return False
    if record.get("type") == "session_meta":
        git = payload.get("git")
        return (isinstance(payload.get("id"), str) and bool(payload["id"])
                and isinstance(payload.get("cwd", ""), str)
                and isinstance(payload.get("timestamp", ""), str)
                and isinstance(payload.get("parent_thread_id"), (str, type(None)))
                and (git is None or isinstance(git, dict)
                     and isinstance(git.get("branch"), (str, type(None)))))

    kind = payload.get("type")
    if kind == "message" and payload.get("role") in ("user", "assistant"):
        if payload["role"] == "user" and not isinstance(record.get("timestamp", ""), str):
            return False
        content = payload.get("content", [])
        return isinstance(content, list) and all(
            isinstance(part, dict) and (
                part.get("type") not in ("input_text", "output_text") or isinstance(part.get("text"), str))
            for part in content
        )
    if kind == "custom_tool_call" and payload.get("name") == "exec":
        return isinstance(payload.get("input", ""), str)
    if kind == "custom_tool_call_output" and isinstance(output := payload.get("output"), list):
        return all(isinstance(item.get("text", ""), str) for item in output if isinstance(item, dict))
    if kind in ("task_started", "task_complete", "item_completed"):
        if not isinstance(record.get("timestamp", ""), str):
            return False
        if not isinstance(payload.get("turn_id"), (str, type(None))):
            return False
    if kind == "task_complete":
        return isinstance(payload.get("last_agent_message"), (str, type(None)))
    if kind == "item_completed":
        return isinstance(payload.get("item"), dict)
    return True


def _codex_user_text(payload: dict) -> str:
    return "\n".join(
        part["text"] for part in payload.get("content", [])
        if part.get("type") == "input_text"
        and not _CODEX_WRAP.fullmatch(part["text"])
        and not _CODEX_AGMD.match(part["text"])
    ).strip()


def _codex_patch_paths(code: str) -> list[str]:
    """Decode static JS string literals without evaluating session code."""
    def unescape(match):
        value = match.group()[1:]
        if value[0] in ("u", "x") and len(value) > 1:
            return chr(int(value[1:], 16))
        return {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f",
                "v": "\v", "0": "\0", "\n": "", "\r\n": ""}.get(value, value)

    paths = []
    for literal in _JS_STRING.finditer(code):
        if literal["body"] is None:
            continue
        text = _JS_ESCAPE.sub(unescape, literal["body"])
        paths.extend(match.group(1).strip() for match in _CODEX_PATCH_HDR.finditer(text))
    return list(dict.fromkeys(paths))


def _collect_activity(records: list[dict], cwd: str, home: Path, activity: Activity) -> dict[str, int]:
    tools: dict[str, int] = {}
    native_commands = False
    legacy_commits: list[str] = []
    for record in records:
        payload = record.get("payload") or {}
        kind = payload.get("type")
        if kind == "custom_tool_call" and payload.get("name") == "exec":
            code = payload.get("input", "")
            for match in _CODEX_TOOL_CALL.finditer(code):
                name = match[1]
                tools[name] = tools.get(name, 0) + 1
            for path in _codex_patch_paths(code):
                absolute = str(Path(cwd) / path) if not os.path.isabs(path) else path
                activity.files_changed.append(_rel_path(absolute, cwd, home))
            activity.skills.extend(m[1] for m in _CODEX_SKILL_PTH.finditer(code))
        elif kind == "custom_tool_call_output":
            output = payload.get("output", [])
            text = ("\n".join(item.get("text", "") for item in output if isinstance(item, dict))
                    if isinstance(output, list) else str(output))
            legacy_commits.extend(_git_commits(text))
        elif kind == "item_completed":
            item = payload["item"]
            if item.get("type") == "CommandExecution":
                native_commands = True
                exit_code = item.get("exit_code")
                text = item.get("aggregated_output")
                if (type(exit_code) is not int or exit_code != 0
                        or item.get("status") != "completed" or not isinstance(text, str)):
                    continue
                if (commits := _git_commits(text)) and _is_git_commit(item.get("command")):
                    activity.commits.extend(commits)
            elif (item.get("type") == "McpToolCall" and item.get("tool") == "github.merge_pull_request"
                  and item.get("status") == "completed"):
                arguments = item.get("arguments")
                result = item.get("result")
                if not isinstance(arguments, dict) or not isinstance(result, dict) or result.get("isError"):
                    continue
                merged = result.get("structuredContent")
                repository, number = arguments.get("repository_full_name"), arguments.get("pr_number")
                if (isinstance(merged, dict) and merged.get("merged") is True
                        and isinstance(repository, str) and repository and type(number) is int and number > 0):
                    activity.merged_pull_requests.append((repository, number))
    if not native_commands:
        activity.commits.extend(legacy_commits)
    return tools


def _parse_tasks(records: list[dict], session: Session, child: bool, home: Path, tz: tzinfo) -> list[_Task]:
    tasks: list[_Task] = []
    starts = {index for index, record in enumerate(records)
              if record.get("type") == "event_msg" and record.get("payload", {}).get("type") == "task_started"}
    boundaries = sorted({0, *starts, len(records)})
    leading_skills: list[str] = []
    for start, end in zip(boundaries, boundaries[1:]):
        # A native child task starts at its own marker. Earlier rows may be inherited context.
        if child and starts and start not in starts:
            continue
        group = records[start:end]
        first_event = group[0]["payload"] if start in starts else {}
        attribution = first_event.get("turn_attribution")
        parent_turn_id = attribution.get("parent_turn_id") if isinstance(attribution, dict) else None
        task = _Task(
            _parse_iso(group[0].get("timestamp") or "", tz) if first_event else session.started_at,
            first_event.get("turn_id"),
            parent_turn_id if isinstance(parent_turn_id, str) else None,
        )
        prompts: list[tuple[int, datetime, str, list[str]]] = []
        active_skills: list[str] | None = None
        leading_records = []
        for index, record in enumerate(group):
            payload = record.get("payload") or {}
            if record.get("type") == "event_msg" and payload.get("type") == "task_complete":
                task.ended_at = _parse_iso(record.get("timestamp") or "", tz)
                active_skills = None
            if (record.get("type") == "response_item" and payload.get("type") == "message"
                    and payload.get("role") == "user"):
                text = _codex_user_text(payload)
                at = _parse_iso(record.get("timestamp") or "", tz)
                if text and at is not None:
                    active_skills, leading_skills = leading_skills, []
                    prompts.append((index, at, text, active_skills))
                target = active_skills if active_skills is not None else leading_skills
                for part in payload.get("content", []):
                    if part.get("type") == "input_text":
                        target.extend(m[1].strip() for m in _CODEX_SKILL_NM.finditer(part["text"]))
            if not prompts:
                leading_records.append(record)

        for index, (offset, at, prompt, skills) in enumerate(prompts):
            next_offset = prompts[index + 1][0] if index + 1 < len(prompts) else len(group)
            turn_records = group[offset:next_offset]
            reply = ""
            for phase in ("final_answer", None):
                for record in reversed(turn_records):
                    payload = record.get("payload") or {}
                    if (payload.get("type") == "message" and payload.get("role") == "assistant"
                            and payload.get("phase") == phase):
                        reply = next((part["text"] for part in reversed(payload.get("content", []))
                                      if part.get("type") in ("input_text", "output_text") and part["text"]), "")
                        if reply:
                            break
                if reply:
                    break
            if not reply:
                reply = next((r["payload"]["last_agent_message"] for r in reversed(turn_records)
                              if r.get("type") == "event_msg" and r.get("payload", {}).get("type") == "task_complete"
                              and r["payload"].get("last_agent_message") and not r["payload"].get("error")), "")
            turn = Turn(at, prompt, reply, skills=skills)
            turn.tools = _collect_activity(turn_records, session.cwd, home, turn)
            task.turns.append(turn)

        dispatched = next((index for index, record in enumerate(leading_records)
                           if record.get("type") == "response_item"
                           and record.get("payload", {}).get("type") == "agent_message"), None)
        if child and (first_event or dispatched is not None):
            prefix = leading_records if first_event else leading_records[dispatched:]
            _collect_activity(prefix, session.cwd, home, task.activity)
            if not prompts:
                task.activity.skills.extend(leading_skills)
                leading_skills = []
        if prompts or first_event or child and dispatched is not None:
            if not first_event and prompts and not child:
                task.at = task.turns[0].at
            if task.at is None and prompts:
                task.at = task.turns[0].at
            if task.turns and task.ended_at is not None and task.ended_at < task.turns[-1].at:
                task.ended_at = None
            tasks.append(task)
    return tasks


def _parent_activity(tasks: list[_Task], child: _Task) -> Activity | None:
    if child.parent_turn_id:
        matches = [task for task in tasks if task.task_id == child.parent_turn_id]
    elif child.at is not None:
        matches = []
        for index, task in enumerate(tasks):
            next_start = tasks[index + 1].at if index + 1 < len(tasks) else None
            if (task.at is not None and task.at <= child.at
                    and (task.ended_at is None or child.at <= task.ended_at)
                    and (next_start is None or next_start <= task.at or child.at < next_start)):
                matches.append(task)
    else:
        return None
    if len(matches) != 1:
        return None
    task = matches[0]
    if not task.turns:
        return task.activity
    if child.parent_turn_id and len(task.turns) == 1:
        return task.turns[0]
    if child.at is None:
        return None
    previous = [turn for turn in task.turns if turn.at <= child.at]
    if not previous:
        return None
    nearest = max(turn.at for turn in previous)
    nearest_turns = [turn for turn in previous if turn.at == nearest]
    return nearest_turns[0] if len(nearest_turns) == 1 else None


def load_codex_sessions(
    home: Path,
    since: datetime,
    until: datetime,
    session_filter: set | None,
    tz: tzinfo,
) -> tuple[list[Session], dict]:
    src = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
    roots = source_paths(home, "codex")
    if not any(root.is_dir() for root in roots):
        src["status"] = "absent"
        return [], src

    title_map: dict[str, str] = {}
    index = home / ".codex/session_index.jsonl"
    if index.is_file():
        try:
            entries, _ = read_jsonl(index)
        except OSError:
            entries = []
        title_map = {entry["id"]: entry.get("thread_name", "") for entry in entries
                     if isinstance(entry.get("id"), str) and isinstance(entry.get("thread_name", ""), str)}

    records_by_id: dict[str, list[dict]] = {}
    metadata: dict[str, dict] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("rollout-*")):
            if not path.name.endswith((".jsonl", ".jsonl.zst")) or not path.is_file():
                continue
            try:
                if path.stat().st_mtime < since.timestamp():
                    continue
                records, skipped = read_jsonl(path)
            except OSError:
                src["errors"].append(str(path))
                continue
            src["files"] += 1
            valid_records = [r for r in records if _valid_codex_record(r)]
            src["skippedLines"] += skipped + len(records) - len(valid_records)
            meta = next((r["payload"] for r in valid_records
                         if r.get("type") == "session_meta"), {})
            sid = meta.get("id")
            if not sid:
                continue
            metadata.setdefault(sid, meta)
            current = [r for r in valid_records if r.get("type") != "session_meta"]
            previous = records_by_id.get(sid)
            if previous is None or current[:len(previous)] == previous:
                records_by_id[sid] = current
            elif previous[:len(current)] != current:
                previous.extend(current)

    children: dict[str, list[str]] = {}
    for sid, meta in metadata.items():
        if meta.get("thread_source") == "subagent" and meta.get("parent_thread_id"):
            children.setdefault(meta["parent_thread_id"], []).append(sid)

    def parse_session(sid: str) -> tuple[Session, list[_Task]]:
        meta = metadata[sid]
        is_child = meta.get("thread_source") == "subagent"
        parent = Session("codex", sid, title_map.get(sid) or sid, meta.get("cwd", ""),
                         branch=(meta.get("git") or {}).get("branch"),
                         started_at=_parse_iso(meta.get("timestamp", ""), tz))
        tasks = _parse_tasks(records_by_id.pop(sid), parent, is_child, home, tz)
        parent.turns = [turn for task in tasks for turn in task.turns]
        for child_id in children.get(sid, []):
            child, child_tasks = parse_session(child_id)
            for task in child_tasks:
                activity = _parent_activity(tasks, task)
                if activity is None or (not isinstance(activity, Turn) and not is_child):
                    if task.at is None or not since <= task.at < until:
                        continue
                    parent.unassigned_times.append(task.at)
                    activity = parent.unassigned_activity
                activity.include(task.activity, child.cwd, parent.cwd, home)
                for turn in task.turns:
                    activity.include(turn, child.cwd, parent.cwd, home)
                activity.subagents.add(child_id)
            if child.unassigned_times:
                parent.unassigned_times.extend(child.unassigned_times)
                parent.unassigned_activity.include(child.unassigned_activity, child.cwd, parent.cwd, home)
        return parent, tasks

    sessions = []
    for sid, meta in metadata.items():
        if meta.get("thread_source") == "subagent":
            continue
        if session_filter and f"codex:{sid}" not in session_filter:
            continue
        session, _ = parse_session(sid)
        session.turns = [turn for turn in session.turns if since <= turn.at < until]
        activities = [*session.turns, session.unassigned_activity]
        session.skills = list(dict.fromkeys(skill for activity in activities for skill in activity.skills))
        session.subagent_count = len(set().union(*(activity.subagents for activity in activities)))
        if session.turns or session.unassigned_times:
            sessions.append(session)
    if src["errors"]:
        src["status"] = "error"
    return sessions, src
