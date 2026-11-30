"""Read Claude Code sessions and their subagent files."""
from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import datetime, tzinfo
from pathlib import Path

from ..common import Activity, Session, Turn, _git_commits, _in_time_range, _is_git_commit, _parse_iso, _rel_path, _result_text, _session_path, source_paths
from ..jsonl import read_jsonl

_CC_SKIP_TAGS = re.compile(
    r'^\s*<(?:task-notification|local-command-stdout|local-command-caveat'
    r'|bash-input|bash-stdout|bash-stderr|bash-timed-out'
    r'|system-reminder|task-id|tool-use-id|status|summary|result|usage'
    r'|output-file|note)[>\s]',
    re.S,
)
_CC_CONTEXT = re.compile(
    r'<(system-reminder|task-notification|local-command-stdout|local-command-caveat'
    r'|bash-input|bash-stdout|bash-stderr|bash-timed-out)\b[^>]*>.*?</\1>', re.S,
)
_CC_CMD_TAG   = re.compile(r'<command-name>(.*?)</command-name>', re.S)
_CC_CMD_MSG   = re.compile(r'<command-message>(.*?)</command-message>', re.S)
_CC_CMD_ARGS  = re.compile(r'<command-args>(.*?)</command-args>', re.S)
_CC_INTERRUPTED = re.compile(r'^\[Request interrupted')
_CC_RECORD_FIELDS = {
    "type", "uuid", "parentUuid", "logicalParentUuid", "sourceToolAssistantUUID",
    "timestamp", "cwd", "gitBranch", "aiTitle", "customTitle", "isMeta",
    "isSidechain", "isCompactSummary", "teamName", "toolUseResult",
}


def _valid_cc_record(record: dict) -> bool:
    if any(not isinstance(record.get(key), (str, type(None)))
           for key in ("cwd", "timestamp", "gitBranch", "aiTitle", "customTitle")):
        return False
    kind = record.get("type")
    if kind not in ("user", "assistant"):
        return True
    message = record.get("message", {})
    if not isinstance(message, dict):
        return False
    blocks = message.get("content", [])
    if kind == "user" and isinstance(blocks, str):
        return True
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if not isinstance(block, dict):
            return False
        if block.get("type") == "text" and not isinstance(block.get("text"), str):
            return False
        if kind == "assistant" and block.get("type") == "tool_use":
            arguments = block.get("input", {})
            if (not isinstance(block.get("name", ""), str)
                    or not isinstance(block.get("id", ""), str)
                    or not isinstance(arguments, dict)
                    or any(not isinstance(arguments.get(key), (str, type(None)))
                           for key in ("file_path", "notebook_path", "skill"))):
                return False
    return True


def _cc_project_record(record: dict) -> dict:
    retained = {key: value for key, value in record.items() if key in _CC_RECORD_FIELDS}
    if "toolUseResult" in retained:
        result = retained["toolUseResult"]
        retained["toolUseResult"] = ({"success": False} if isinstance(result, dict) and result.get("success") is False
                                     else bool(result))
    if record.get("type") in ("user", "assistant"):
        content = record.get("message", {}).get("content", [])
        if isinstance(content, list):
            content = [block for block in content if block.get("type") in ("text", "tool_use", "tool_result")]
            for block in content:
                if block.get("type") == "tool_result":
                    text = _result_text(block.get("content"))
                    block["content"] = text if "[" in text else ""
        retained["message"] = {"content": content}
    return retained


def _cc_extract_text(r: dict) -> str | None:
    if r.get("isMeta") or r.get("isSidechain") or r.get("isCompactSummary") or r.get("teamName"):
        return None
    if r.get("toolUseResult") or r.get("sourceToolAssistantUUID"):
        return None
    content = r.get("message", {}).get("content", "")
    if isinstance(content, list):
        text = "\n".join(block["text"] for block in content if block.get("type") == "text")
    else:
        text = content or ""
    text = _CC_CONTEXT.sub("", text).strip()
    if not text or _CC_SKIP_TAGS.match(text) or _CC_INTERRUPTED.match(text):
        return None
    m = _CC_CMD_TAG.search(text)
    if m:
        name = m.group(1).strip().lstrip("/")
        mm = _CC_CMD_MSG.search(text)
        ma = _CC_CMD_ARGS.search(text)
        args = ""
        if ma:
            args = ma.group(1).strip()
        elif mm:
            args = re.sub(r'^/?' + re.escape(name) + r'(?:\s+|$)', '', mm.group(1).strip())
        return f"/{name}" + (f" {args}" if args else "")
    return text


def _cc_last_text(records: list[dict]) -> str:
    for r in reversed(records):
        if r.get("type") == "assistant" and not r.get("isSidechain"):
            for b in reversed(r.get("message", {}).get("content", [])):
                if b.get("type") == "text":
                    return b["text"]
    return ""


def _cc_turn_records(records: list[dict]) -> list[tuple[str, list[dict]]]:
    """Keep historical prompts and assign messages through their recorded ancestry."""
    positions = {uuid: i for i, r in enumerate(records) if isinstance(uuid := r.get("uuid"), str)}
    owners: dict[int, int | None] = {}
    parents: dict[int, int | None] = {}
    groups: dict[int, tuple[str, list[dict]]] = {}
    previous_prompt = None
    for index, record in enumerate(records):
        prompt = _cc_extract_text(record) if record.get("type") == "user" else None
        if prompt is not None:
            groups[index] = (prompt, [record])
            owners[index] = previous_prompt = index
            continue
        parent = record.get("sourceToolAssistantUUID")
        if isinstance(parent, str) and parent in positions:
            parents[index] = positions[parent]
        elif "parentUuid" in record or "logicalParentUuid" in record:
            parent = record.get("parentUuid") or record.get("logicalParentUuid")
            parents[index] = positions.get(parent) if isinstance(parent, str) else None
        else:
            owners[index] = previous_prompt

    for index, record in enumerate(records):
        if record.get("type") not in ("user", "assistant"):
            continue
        if record.get("isMeta") or record.get("isSidechain") or record.get("teamName"):
            continue
        path = []
        ancestor = index
        while ancestor is not None and ancestor not in owners:
            owners[ancestor] = None
            path.append(ancestor)
            ancestor = parents[ancestor]
        owner = owners.get(ancestor)
        for traversed in path:
            owners[traversed] = owner
        if owner is not None and owner != index:
            groups[owner][1].append(record)
    return list(groups.values())


def _cc_tool_results(records: list[dict]) -> dict[str, dict]:
    results = {}
    for record in records:
        if record.get("type") != "user":
            continue
        blocks = record.get("message", {}).get("content", [])
        if isinstance(blocks, list):
            for block in blocks:
                if block.get("type") == "tool_result" and isinstance(tool_id := block.get("tool_use_id"), str):
                    metadata = record.get("toolUseResult")
                    if isinstance(metadata, dict) and metadata.get("success") is False:
                        block = {**block, "is_error": True}
                    results[tool_id] = block
    return results


def _cc_tool_activity(records: list[dict], results: dict[str, dict], cwd: str, home: Path,
                      activity: Activity) -> dict[str, int]:
    tools: dict[str, int] = {}
    for record in records:
        if record.get("type") != "assistant":
            continue
        for block in record.get("message", {}).get("content", []):
            if block.get("type") != "tool_use":
                continue
            name = block.get("name", "unknown")
            tool_id = block.get("id", "")
            arguments = block.get("input", {})
            tools[name] = tools.get(name, 0) + 1
            if name == "Skill" and arguments.get("skill"):
                activity.skills.append(arguments["skill"])
            result = results.get(tool_id)
            if result is None or result.get("is_error", False) is not False:
                continue
            if name in ("Edit", "Write", "MultiEdit") and (path := arguments.get("file_path")):
                activity.files_changed.append(_rel_path(path, cwd, home))
            elif name == "NotebookEdit" and (path := arguments.get("notebook_path")):
                activity.files_changed.append(_rel_path(path, cwd, home))
            elif name == "Bash" and _is_git_commit(arguments.get("command")):
                activity.commits.extend(_git_commits(_result_text(result.get("content"))))
    return tools


def _cc_subagents(directory: Path, session: Session, roots: list[tuple[Turn | None, list[dict]]],
                  results: dict[str, dict], home: Path, tz: tzinfo, source: dict) -> None:
    by_call: dict[str, Path] = {}
    by_id = {path.stem.removeprefix("agent-"): path for path in sorted(directory.rglob("agent-*.jsonl"))}
    by_name: dict[str, Path | None] = {}
    for meta_path in sorted(directory.rglob("*.meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            source["errors"].append(str(meta_path))
            continue
        tool_id = meta.get("toolUseId") if isinstance(meta, dict) else None
        if not isinstance(meta, dict) or (tool_id is not None and not isinstance(tool_id, str)):
            source["errors"].append(str(meta_path))
            continue
        path = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".jsonl")
        if tool_id:
            by_call[tool_id] = path
        if isinstance(name := meta.get("name"), str) and name:
            by_name[name] = None if name in by_name else path

    earliest = datetime.min.replace(tzinfo=tz)
    launches: dict[Path, tuple[datetime, Turn | Path | None]] = {}
    resumes: dict[Path, list[tuple[datetime, Turn | Path | None]]] = defaultdict(list)
    pending: deque[Path] = deque()
    discovered: set[Path] = set()

    def register_calls(records: list[dict], tool_results: dict[str, dict], owner: Turn | Path | None) -> None:
        for record in records:
            if record.get("type") != "assistant":
                continue
            for block in record.get("message", {}).get("content", []):
                if block.get("type") != "tool_use":
                    continue
                call = block.get("id", "")
                name = block.get("name")
                if name in ("Agent", "Task") and (path := by_call.get(call)) is not None:
                    at = _parse_iso(record.get("timestamp") or "", tz) or earliest
                    launches.setdefault(path, (at, owner))
                elif name == "SendMessage" and (result := tool_results.get(call)) is not None and not result.get("is_error"):
                    target = block.get("input", {}).get("to")
                    path = (by_id.get(target) or by_name.get(target)) if isinstance(target, str) else None
                    at = _parse_iso(record.get("timestamp") or "", tz)
                    if path is None or path == owner or at is None:
                        continue
                    resumes[path].append((at, owner))
                else:
                    continue
                if path not in discovered:
                    discovered.add(path)
                    pending.append(path)

    for turn, records in roots:
        register_calls(records, results, turn)

    activity_by_child: dict[Path, tuple[str, list[tuple[datetime, Activity]]]] = {}
    while pending:
        path = pending.popleft()
        try:
            records, skipped = read_jsonl(path, _valid_cc_record, project_record=_cc_project_record)
        except OSError:
            source["errors"].append(str(path))
            continue
        source["files"] += 1
        source["skippedLines"] += skipped
        child_cwd = next((r["cwd"] for r in records if r.get("cwd")), session.cwd)
        tool_results = _cc_tool_results(records)
        register_calls(records, tool_results, path)
        timed_activity: list[tuple[datetime, Activity]] = []
        for record in records:
            if record.get("type") != "assistant":
                continue
            activity = Activity()
            _cc_tool_activity([record], tool_results, child_cwd, home, activity)
            if activity.files_changed or activity.commits or activity.skills:
                at = _parse_iso(record.get("timestamp") or "", tz) or earliest
                timed_activity.append((at, activity))
        activity_by_child[path] = child_cwd, timed_activity

    for path, routes in resumes.items():
        # A subagent reporting to its launcher does not redirect the launcher's work.
        routes[:] = [(at, sender) for at, sender in routes
                     if not isinstance(sender, Path) or sender not in launches or launches[sender][1] != path]
        routes.sort(key=lambda route: route[0])

    def owner_at(path: Path, at: datetime) -> Turn | None:
        visited: set[tuple[Path, datetime]] = set()
        while (path, at) not in visited:
            visited.add((path, at))
            routes = resumes.get(path, [])
            index = bisect_right(routes, at, key=lambda route: route[0]) - 1
            route = routes[index] if index >= 0 else launches.get(path)
            if route is None:
                break
            at, owner = route
            if not isinstance(owner, Path):
                return owner
            path = owner
        return None

    for path, (child_cwd, activity) in activity_by_child.items():
        timestamps = [earliest, *(at for at, _ in resumes.get(path, []))]
        if any(owner_at(path, at) is not None for at in timestamps):
            session.subagent_count += 1
        for at, item in activity:
            if (owner := owner_at(path, at)) is not None:
                owner.include(item, child_cwd, session.cwd, home)


def load_cc_sessions(
    home: Path,
    since: datetime | None,
    until: datetime | None,
    session_filter: set | None,
    tz: tzinfo,
    *, matches_project: Callable[[str], bool] | None = None,
) -> tuple[list[Session], dict]:
    src = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
    base = source_paths(home, "claude-code")[0]
    if not base.is_dir():
        src["status"] = "absent"
        return [], src

    sessions: list[Session] = []
    for proj_dir in sorted(base.iterdir()):
        if not proj_dir.is_dir():
            continue
        for sess_file in sorted(proj_dir.glob("*.jsonl")):
            if not sess_file.is_file():
                continue
            sid = sess_file.stem
            selected = not session_filter or f"claude-code:{sid}" in session_filter
            if matches_project is None and not selected:
                continue
            try:
                records, skipped = read_jsonl(sess_file, _valid_cc_record, project_record=_cc_project_record)
            except (OSError, PermissionError):
                src["errors"].append(str(sess_file))
                continue
            src["files"] += 1
            src["skippedLines"] += skipped

            root_records = [r for r in records if not r.get("isSidechain") and not r.get("teamName")]
            cwd = next((value for r in root_records if (value := r.get("cwd")) and _session_path(value).is_absolute()), "")
            project_match = matches_project is not None and matches_project(cwd)
            if not selected or (since is None and not project_match):
                continue
            if not project_match and not any(
                r.get("type") == "user" and (at := _parse_iso(r.get("timestamp") or "", tz)) is not None
                and _in_time_range(at, since, until) for r in root_records
            ):
                continue
            if not cwd:
                cwd = "/" + proj_dir.name.replace("-", "/")

            title = ""
            for r in reversed(records):
                if r.get("type") in ("ai-title", "custom-title"):
                    title = r.get("aiTitle") or r.get("customTitle") or ""
                    if title:
                        break

            started_at = None
            for r in records:
                if r.get("timestamp"):
                    started_at = _parse_iso(r["timestamp"], tz)
                    break

            sess = Session("claude-code", sid, title or sid, cwd, started_at=started_at)
            results = _cc_tool_results(root_records)
            roots: list[tuple[Turn | None, list[dict]]] = []
            for prompt, trecs in _cc_turn_records(records):
                r0 = trecs[0]
                at = _parse_iso(r0.get("timestamp") or "", tz)
                if at is None or not (project_match or _in_time_range(at, since, until)):
                    roots.append((None, trecs))
                    continue
                turn = Turn(at, prompt, _cc_last_text(trecs))
                turn.tools = _cc_tool_activity(trecs, results, cwd, home, turn)
                roots.append((turn, trecs))
                sess.branch = r0.get("gitBranch") or None
                sess.turns.append(turn)
                if prompt.startswith("/"):
                    turn.skills.append(prompt.split()[0].lstrip("/"))

            if sess.turns:
                _cc_subagents(proj_dir / sid / "subagents", sess, roots, results, home, tz, src)
                sess.skills = list(dict.fromkeys(skill for turn in sess.turns for skill in turn.skills))
                sessions.append(sess)

    if src["errors"]:
        src["status"] = "error"
    return sessions, src
