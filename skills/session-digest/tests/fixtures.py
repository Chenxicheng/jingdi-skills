"""
Synthetic fixture builders for session_digest tests.
All data is invented — no real session content.
"""
import json
import os
import sqlite3
import sys
from datetime import timezone, timedelta
from pathlib import Path

try:
    from compression import zstd
    HAS_ZSTD = True
except ImportError:
    HAS_ZSTD = False

TZ8 = timezone(timedelta(hours=8))

# Fixed timestamps (all Asia/Shanghai +08:00)
T_BEFORE   = "2026-11-13T22:00:00+08:00"   # out of range: before since
T_D14_08   = "2026-11-14T08:00:00+08:00"   # in range
T_D14_12   = "2026-11-14T12:00:00+08:00"   # in range
T_D14_23   = "2026-11-14T23:50:00+08:00"   # in range, near midnight
T_D15_00   = "2026-11-15T00:30:00+08:00"   # next day, out of range
SINCE      = "2026-11-14"
UNTIL      = "2026-11-15"


def fixture_env(**overrides):
    return {**{key: value for key, value in os.environ.items() if key not in (
        "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR", "PI_CODING_AGENT_SESSION_DIR",
        "PI_CONFIG_DIR", "OMP_PROFILE", "PI_PROFILE", "XDG_DATA_HOME", "XDG_STATE_HOME",
    )}, **overrides}


def _w(path: Path, records: list):
    """Write records as JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _wz(path: Path, records: list):
    """Write records as compressed JSONL (.zst)."""
    data = ("\n".join(json.dumps(r) for r in records) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with zstd.open(path, "wb") as f:
        f.write(data)


def _encode_cwd(cwd: str) -> str:
    """Encode cwd the same way Claude Code and omp do: strip leading '/', replace '/' with '-'."""
    return cwd.lstrip("/").replace("/", "-")


# ---------------------------------------------------------------------------
# Claude Code helpers
# ---------------------------------------------------------------------------

def cc_user(text, ts=T_D14_08, *, is_meta=False, is_sidechain=False,
            tool_use_result=False, git_branch="main", cwd=None):
    r = {
        "type": "user",
        "timestamp": ts,
        "uuid": "u-" + ts[11:19].replace(":", ""),
        "message": {"role": "user", "content": text},
        "isMeta": is_meta,
        "isSidechain": is_sidechain,
        "gitBranch": git_branch,
        "entrypoint": "cli",
    }
    if cwd is not None:
        r["cwd"] = cwd
    if tool_use_result:
        r["toolUseResult"] = True
        r["sourceToolAssistantUUID"] = "asst-001"
    return r


def cc_assistant(text=None, tools=None, ts=T_D14_08, *, thinking=None, is_sidechain=False):
    content = []
    if thinking:
        content.append({"type": "thinking", "thinking": thinking})
    if tools:
        for t in tools:
            content.append({"type": "tool_use", "id": t["id"], "name": t["name"], "input": t.get("input", {})})
    if text:
        content.append({"type": "text", "text": text})
    return {
        "type": "assistant",
        "timestamp": ts,
        "uuid": "a-" + ts[11:19].replace(":", ""),
        "message": {"role": "assistant", "content": content},
        "isSidechain": is_sidechain,
    }


def cc_title(title, ts=T_D14_08):
    return {"type": "ai-title", "aiTitle": title, "timestamp": ts, "sessionId": "s1"}


def cc_tool_result(tool_id, content="ok", ts=T_D14_08, *, error=False):
    return cc_user([{"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": error}], ts)


# ---------------------------------------------------------------------------
# Claude Code session fixtures
# ---------------------------------------------------------------------------

def write_cc_sessions(home: Path, proj_cwd: str):
    base = home / ".claude" / "projects" / _encode_cwd(proj_cwd)
    base.mkdir(parents=True, exist_ok=True)

    # --- session A: normal turns in range, with subagent, redactable content ---
    tool_use_id_agent = "tool_AGENT001"
    tool_use_id_edit  = "tool_EDIT001"
    tool_use_id_write = "tool_WRITE001"
    tool_use_id_skill = "tool_SKILL001"
    tool_use_id_ask   = "tool_ASK001"

    sess_a = [
        cc_title("Main session title"),
        cc_user("before-range prompt", T_BEFORE, cwd=proj_cwd),
        # inject: isMeta=True — must be skipped
        cc_user("<system-reminder>injected</system-reminder>", T_D14_08, is_meta=True),
        # inject: task-notification — must be skipped (non-meta but tag)
        cc_user("<task-notification><task-id>t1</task-id><summary>s</summary></task-notification>", T_D14_08),
        # inject: local-command-stdout — must be skipped
        cc_user("<local-command-stdout>output</local-command-stdout>", T_D14_08),
        # inject: bash-input — must be skipped
        cc_user("<bash-input>cmd</bash-input>", T_D14_08),
        # real user prompt #1
        cc_user("first real prompt", T_D14_08),
        # slash command: <command-name>/<command-message> → /skill-name args
        cc_user("<command-name>atomic-commit</command-name>", T_D14_12),
        # tool_use_result for AskUserQuestion — must be skipped
        cc_user("my answer to agent question", T_D14_12, tool_use_result=True),
        # real user prompt #2 — with a secret
        cc_user("use token sk-abcdefghijklmnopqrstuvwxyz1234567890 please", T_D14_12),
        # assistant: thinking + tools + text
        cc_assistant(
            text="Done." * 60,          # will be truncated at turns level
            thinking="private thought",
            tools=[
                {"id": tool_use_id_skill, "name": "Skill", "input": {"skill": "atomic-commit"}},
                {"id": tool_use_id_edit,  "name": "Edit",  "input": {"file_path": f"{proj_cwd}/src/main.py"}},
                {"id": tool_use_id_write, "name": "Write", "input": {"file_path": f"{proj_cwd}/src/util.py"}},
                {"id": tool_use_id_agent, "name": "Agent", "input": {"description": "run subtask"}},
                {"id": tool_use_id_ask,   "name": "AskUserQuestion", "input": {"question": "?"}},
            ],
            ts=T_D14_12,
        ),
        cc_tool_result(tool_use_id_edit, ts=T_D14_12),
        cc_tool_result(tool_use_id_write, ts=T_D14_12),
        # tool_result for AskUserQuestion (must be skipped — same as above, different shape)
        {
            "type": "user", "timestamp": T_D14_12,
            "uuid": "u-ask-result",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_use_id_ask, "content": "Yes"}
            ]},
            "isMeta": False, "isSidechain": False, "gitBranch": "main", "toolUseResult": True,
            "sourceToolAssistantUUID": "a-120000",
        },
        # out-of-range prompt: after until
        cc_user("after-range prompt", T_D15_00),
    ]
    _w(base / "sess-aaa.jsonl", sess_a)

    # subagent for the Agent tool_use above
    sub_dir = base / "sess-aaa" / "subagents"
    sub_dir.mkdir(parents=True, exist_ok=True)
    sub_records = [
        cc_user("subagent context", T_D14_12, is_sidechain=True),
        cc_assistant(
            text="subagent reply",
            tools=[
                {"id": "tool_SUB_EDIT", "name": "Edit",
                 "input": {"file_path": f"{proj_cwd}/src/sub.py"}},
            ],
            ts=T_D14_12,
            is_sidechain=True,
        ),
        cc_tool_result("tool_SUB_EDIT", ts=T_D14_12),
    ]
    _w(sub_dir / "agent-sub1.jsonl", sub_records)
    (sub_dir / "agent-sub1.meta.json").write_text(json.dumps({
        "agentType": "general-purpose",
        "toolUseId": tool_use_id_agent,
        "parentAgentId": "sess-aaa",
        "spawnDepth": 1,
        "isBuiltIn": True,
        "launchedWithDefaults": True,
        "requestNonInteractive": True,
        "requestShape": "default",
        "pickedEffortModel": "opus",
        "description": "subtask",
    }))

    # --- session B: entirely out of range (must NOT appear in output) ---
    sess_b = [
        cc_title("OOR session"),
        cc_user("only before-range", T_BEFORE, cwd=proj_cwd),
        cc_user("only after-range",  T_D15_00),
    ]
    _w(base / "sess-bbb.jsonl", sess_b)

    # --- session C: midnight-crossing — prompt at 23:50 on 11-14 ---
    sess_c = [
        cc_title("midnight session"),
        cc_user("midnight prompt", T_D14_23, git_branch="feature", cwd=proj_cwd),
        cc_assistant(text="late reply", ts=T_D15_00),   # reply after midnight
    ]
    _w(base / "sess-ccc.jsonl", sess_c)


# ---------------------------------------------------------------------------
# Codex helpers
# ---------------------------------------------------------------------------

def _cri(role, content_text, ts, phase=None, name=None, payload_id="ri-001"):
    """response_item: message."""
    p = {"type": "message", "role": role, "id": payload_id,
         "status": "completed",
         "content": [{"type": "input_text", "text": content_text}]}
    if phase:
        p["phase"] = phase
    r = {"type": "response_item", "timestamp": ts, "payload": p}
    return r


def _exec(code, ts, out_items=None, payload_id="exec-001"):
    call = {"type": "response_item", "timestamp": ts, "payload": {
        "type": "custom_tool_call", "name": "exec", "id": payload_id,
        "call_id": payload_id, "status": "completed",
        "input": code,
        "internal_chat_message_metadata_passthrough": {},
    }}
    out = {"type": "response_item", "timestamp": ts, "payload": {
        "type": "custom_tool_call_output",
        "output": out_items or [{"type": "input_text", "text": "ok"}],
    }}
    return call, out


def codex_meta(session_id, ts, cwd, *, thread_source="user", parent_thread_id=None,
               git_branch=None, history_base=None):
    p = {
        "type": "session_meta", "id": session_id, "timestamp": ts,
        "cwd": cwd, "thread_source": thread_source,
        "session_id": session_id, "cli_version": "0.0.1",
        "source": '"vscode"', "originator": "user",
        "model_provider": "anthropic", "context_window": 200000,
        "history_mode": "timeline", "creator_account_id": "acct",
        "creator_user_id": "uid", "runtime_workspace_roots": [],
        "account_scoped": True,
    }
    if parent_thread_id:
        p["parent_thread_id"] = parent_thread_id
    if git_branch:
        p["git"] = {"branch": git_branch, "commit_hash": "abc1234",
                    "repository_url": "https://example.com/repo.git"}
    if history_base:
        p["history_base"] = history_base
    return {"type": "session_meta", "timestamp": ts, "payload": p}


def write_codex_sessions(home: Path, proj_cwd: str):
    sess_dir = home / ".codex" / "sessions" / "2026" / "11" / "14"
    arch_dir = home / ".codex" / "archived_sessions"

    # --- session B: main user session ---
    SID_B = "01ab0000-0000-7000-8000-000000000001"
    b_records = [
        codex_meta(SID_B, T_D14_08, proj_cwd, git_branch="main"),
        # real prompt
        _cri("user", "first codex prompt", T_D14_08),
        # inject: environment_context wrapped — must be skipped
        {"type": "response_item", "timestamp": T_D14_08, "payload": {
            "type": "message", "role": "user", "id": "ri-env",
            "status": "completed",
            "content": [{"type": "input_text",
                         "text": "<environment_context>...</environment_context>"}]}},
        # inject: AGENTS.md prefix — must be skipped (single part)
        {"type": "response_item", "timestamp": T_D14_08, "payload": {
            "type": "message", "role": "user", "id": "ri-agmd",
            "status": "completed",
            "content": [
                {"type": "input_text", "text": "# AGENTS.md instructions\ndo stuff"},
            ]}},
        # inject: skill-wrapped — must be skipped
        {"type": "response_item", "timestamp": T_D14_08, "payload": {
            "type": "message", "role": "user", "id": "ri-skill",
            "status": "completed",
            "content": [{"type": "input_text",
                         "text": "<skill><name>atomic-commit</name></skill>"}]}},
        # inject: send_user_message_question_reply — must be skipped
        {"type": "response_item", "timestamp": T_D14_12, "payload": {
            "type": "message", "role": "user", "id": "ri-qr",
            "status": "completed",
            "content": [{"type": "input_text",
                         "text": "<send_user_message_question_reply>yes</send_user_message_question_reply>"}]}},
        # exec call: apply_patch + exec_command tool
        *_exec(
            'tools.apply_patch(' + json.dumps('*** Begin Patch\n*** Update File: src/main.py\n@@\n-old\n+new\n*** End Patch') + ');\ntools.exec_command({cmd: "pytest"})',
            T_D14_12,
            out_items=[{"type": "input_text", "text": "[main abc1234] feat: add feature\n1 file changed"}],
        ),
        # assistant final_answer
        _cri("assistant", "All done! " * 20, T_D14_12, phase="final_answer"),
        # event_msg task_complete
        {"type": "event_msg", "timestamp": T_D14_12,
         "payload": {"type": "task_complete", "last_agent_message": "task done"}},
    ]
    _w(sess_dir / f"rollout-2026-11-14T02-00-00-{SID_B}.jsonl", b_records)

    # --- session C: subagent (must NOT appear in output as a top-level session) ---
    SID_C = "01ab0000-0000-7000-8000-000000000002"
    c_records = [
        codex_meta(SID_C, T_D14_12, proj_cwd,
                   thread_source="subagent", parent_thread_id=SID_B),
        _cri("user", "subagent prompt injected", T_D14_12),
        _cri("assistant", "subagent reply", T_D14_12, phase="final_answer"),
        *_exec('tools.apply_patch(' + json.dumps('*** Begin Patch\n*** Add File: src/sub.py\n+new\n*** End Patch') + ')', T_D14_12),
    ]
    if HAS_ZSTD:
        _wz(sess_dir / f"rollout-2026-11-14T02-30-00-{SID_C}.jsonl.zst", c_records)
    else:
        _w(sess_dir / f"rollout-2026-11-14T02-30-00-{SID_C}.jsonl", c_records)

    # --- archived session D: in range ---
    SID_D = "01ab0000-0000-7000-8000-000000000003"
    d_records = [
        codex_meta(SID_D, T_D14_08, proj_cwd),
        _cri("user", "archived session prompt", T_D14_08),
        _cri("assistant", "archived reply", T_D14_08, phase="final_answer"),
    ]
    _w(arch_dir / f"rollout-2026-11-14T02-00-00-{SID_D}.jsonl", d_records)

    # --- session E: entirely OOR ---
    SID_E = "01ab0000-0000-7000-8000-000000000004"
    e_records = [
        codex_meta(SID_E, T_BEFORE, proj_cwd),
        _cri("user", "out-of-range codex", T_BEFORE),
        _cri("assistant", "oor reply", T_BEFORE, phase="final_answer"),
    ]
    _w(sess_dir / f"rollout-2026-11-13T22-00-00-{SID_E}.jsonl", e_records)

    # session_index.jsonl
    idx = home / ".codex" / "session_index.jsonl"
    idx.parent.mkdir(parents=True, exist_ok=True)
    for sid, name in [(SID_B, "Main session"), (SID_C, "Subagent"), (SID_D, "Archived")]:
        with idx.open("a") as f:
            f.write(json.dumps({"id": sid, "thread_name": name, "updated_at": T_D14_12}) + "\n")


# ---------------------------------------------------------------------------
# omp helpers
# ---------------------------------------------------------------------------

def omp_session_entry(session_id, ts, cwd):
    return {"type": "session", "version": 3, "id": session_id, "timestamp": ts, "cwd": cwd}


def omp_title_entry(title, ts):
    return {"type": "title", "v": 1, "title": title, "source": "auto",
            "updatedAt": ts, "pad": ""}


def omp_msg(role, text, entry_id, parent_id, ts, *, attribution="user", steering=False):
    content = [{"type": "text", "text": text}]
    base = {
        "type": "message", "id": entry_id, "parentId": parent_id,
        "timestamp": ts,
        "message": {
            "role": role, "attribution": attribution,
            "timestamp": int("1794629700000"),
            "content": content,
        },
    }
    if role == "user" and steering:
        base["message"]["steering"] = True
    return base


def omp_custom(custom_type, entry_id, parent_id, ts):
    return {
        "type": "custom", "id": entry_id, "parentId": parent_id,
        "timestamp": ts,
        "customType": custom_type,
    }


def omp_tool_call(tool_name, args, entry_id, parent_id, ts):
    return {
        "type": "message", "id": entry_id, "parentId": parent_id,
        "timestamp": ts,
        "message": {
            "role": "assistant",
            "timestamp": int("1794629710000"),
            "completedAt": ts,
            "content": [{
                "type": "toolCall",
                "id": "tc-" + entry_id,
                "name": tool_name,
                "arguments": args,
                "intent": "",
                "partialArgs": {},
                "streamIndex": 0,
            }],
            "api": {}, "model": "claude", "provider": "anthropic",
            "responseId": "resp-" + entry_id,
            "stopReason": "tool_use",
            "duration": 1000, "ttft": 100, "usage": {}, "contextSnapshot": {},
        },
    }


def omp_tool_result(call_entry_id, entry_id, parent_id, ts, text="ok", *, error=False):
    entry = omp_msg("toolResult", text, entry_id, parent_id, ts)
    entry["message"].update(toolCallId="tc-" + call_entry_id, isError=error)
    return entry


def write_omp_sessions(home: Path, proj_cwd: str):
    sess_dir = home / ".omp" / "agent" / "sessions" / _encode_cwd(proj_cwd)
    sess_dir.mkdir(parents=True, exist_ok=True)

    SID = "01ab0000-omp0-7000-8000-000000000001"
    # Build a tree:
    #   session-entry (root, no id)
    #   title-entry
    #   msg-001 (user, in-range, main branch) — parentId = SID (session)
    #   msg-002 (assistant, main branch)       — parentId = msg-001
    #   msg-003 (custom, date-cwd-reminder)    — parentId = msg-002  [skip]
    #   msg-004 (user, in-range, main branch)  — parentId = msg-003
    #   msg-005 (assistant with write tool)    — parentId = msg-004
    #   msg-006 (user, ABANDONED branch)       — parentId = msg-002  [different child of msg-002 → not on main branch]
    #   msg-007 (assistant, abandoned branch)  — parentId = msg-006
    #   (last entry on main branch is msg-005)

    records = [
        omp_title_entry("omp session", T_D14_08),
        omp_session_entry(SID, T_D14_08, proj_cwd),
        omp_msg("user",      "first omp prompt",    "msg-001", SID,       T_D14_08),
        omp_msg("assistant", "omp reply 1",          "msg-002", "msg-001", T_D14_08, attribution="agent"),
        omp_custom("date-cwd-reminder",              "msg-003", "msg-002", T_D14_12),
        omp_msg("user",      "second omp prompt",   "msg-004", "msg-003", T_D14_12),
        omp_msg("assistant", "omp reply 2",          "msg-005", "msg-004", T_D14_12, attribution="agent"),
        # abandoned branch: same parentId=msg-002 but NOT the last entry's ancestor
        omp_msg("user",      "abandoned branch msg","msg-006", "msg-002", T_D14_12),
        omp_msg("assistant", "abandoned reply",      "msg-007", "msg-006", T_D14_12, attribution="agent"),
        # tool call on main branch (child of msg-005)
        omp_tool_call("write", {"path": f"{proj_cwd}/src/omp_file.py", "content": "x", "i": 0},
                      "msg-008", "msg-005", T_D14_12),
        omp_tool_result("msg-008", "msg-009", "msg-008", T_D14_12),
    ]
    fname = "2026-11-14T00-00-00-000Z_" + SID + ".jsonl"
    _w(sess_dir / fname, records)

    # history.db with session_recaps
    db_path = home / ".omp" / "agent" / "history.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.execute("""CREATE TABLE IF NOT EXISTS session_recaps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        cwd TEXT NOT NULL,
        recap TEXT NOT NULL,
        created_at INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER))
    )""")
    con.execute("INSERT INTO session_recaps(session_id, cwd, recap) VALUES (?,?,?)",
                (SID, proj_cwd, "summary of omp session"))
    con.commit()
    con.close()


# ---------------------------------------------------------------------------
# Git repo helpers
# ---------------------------------------------------------------------------

def make_git_repo(path: Path) -> Path:
    """Init a bare-minimum git repo at path; return .git dir."""
    import subprocess
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(path)], capture_output=True, check=True)
    subprocess.run(["git", "-C", str(path), "commit", "--no-gpg-sign", "--allow-empty", "-m", "init"],
                   capture_output=True, check=True, env={**__import__("os").environ,
                   "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    return path / ".git"


def make_git_worktree(main_repo: Path, worktree: Path) -> Path:
    """Create a linked worktree; return its path."""
    import subprocess
    worktree.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(main_repo), "worktree", "add", str(worktree), "HEAD"],
        capture_output=True, check=True,
    )
    return worktree
