"""Synthetic regressions for reviewed session-digest defects."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import fixtures as f

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from session_digest_lib.adapters.claude_code import _cc_extract_text, load_cc_sessions
from session_digest_lib.adapters.codex import _codex_patch_paths, load_codex_sessions
from session_digest_lib.adapters.omp import load_omp_sessions
from session_digest_lib.common import Session, Turn, _parse_iso, _sys_tz
from session_digest_lib.jsonl import Source, read_jsonl
from session_digest_lib.output import _session_row, _turn_row, write_digest

SINCE = datetime(2026, 11, 14, tzinfo=f.TZ8)
UNTIL = SINCE + timedelta(days=1)
CWD = "/workspace/synthetic-project"


def codex_event(kind, timestamp, **payload):
    return {"type": "event_msg", "timestamp": timestamp,
            "payload": {"type": kind, **payload}}


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="session-digest-test-")
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.dict(os.environ, f.fixture_env(), clear=True))
        self.home = Path(self.temp.name)

    def cli(self, *args, with_time=True):
        time_args = ("--since", "2026-11-14", "--until", "2026-11-15") if with_time else ()
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(ROOT / "scripts/session_digest.py"),
             *time_args,
             "--out", str(self.home / "result.jsonl"), *args],
            env={**os.environ, "HOME": str(self.home), "TZ": "Asia/Shanghai"},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(len(result.stdout.splitlines()), 1)
        contract = json.loads(result.stdout)
        rows = []
        if contract["ok"]:
            rows = [json.loads(line) for line in Path(contract["data"]["path"]).read_text().splitlines()]
        return contract, rows

    def codex(self, sid, records, parent=None, timestamp=f.T_D14_08, compressed=False, cwd=CWD):
        path = self.home / ".codex/sessions" / f"rollout-{sid}.jsonl"
        metadata = f.codex_meta(sid, timestamp, cwd,
                                thread_source="subagent" if parent else "user",
                                parent_thread_id=parent)
        if compressed:
            f._wz(path.with_suffix(".jsonl.zst"), [metadata, *records])
        else:
            f._w(path, [metadata, *records])
        return path

    def test_minute_precision_and_space_separator(self):
        for value in ("2026-11-14T08:00", "2026-11-14 08:00:00"):
            with self.subTest(value=value):
                contract, _ = self.cli("--since", value)
                self.assertTrue(contract["ok"])
                self.assertEqual(contract["data"]["since"], "2026-11-14T08:00:00+08:00")

    def test_local_timezone_preserves_summer_offset(self):
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            local = _sys_tz()
            parsed = _parse_iso("2026-07-01T08:00", local)
        self.assertEqual(parsed.utcoffset(), timedelta(hours=-4))

    def test_invalid_arguments_return_failure_contract(self):
        for args in (("--level",), ("--unexpected",), ("--out",),
                     ("--session", "codxe:sample"), ("--session", "codex"), ("--session", "omp:")):
            with self.subTest(args=args):
                contract, _ = self.cli(*args)
                self.assertFalse(contract["ok"])
                self.assertIn("nextStep", contract["error"])

    def test_output_write_failure_returns_the_failure_contract(self):
        contract, rows = self.cli("--out", str(self.home))
        self.assertFalse(contract["ok"])
        self.assertIsNone(contract["data"])
        self.assertIn("output", contract["error"]["message"])
        self.assertTrue(contract["error"]["nextStep"])
        self.assertEqual(rows, [])

    def test_out_only_replaces_an_existing_digest(self):
        transcript = self.codex("protected", [f._cri("user", "keep", f.T_D14_08)])
        unrelated = self.home / "other.jsonl"
        unrelated.write_text('{"type":"meta"}\n')
        alias = self.home / "alias.jsonl"
        alias.symlink_to(transcript)
        for path in (transcript, unrelated, alias):
            before = path.read_bytes()
            contract, rows = self.cli("--out", str(path))
            self.assertFalse(contract["ok"])
            self.assertEqual(rows, [])
            self.assertEqual(path.read_bytes(), before)
        self.assertTrue(alias.is_symlink())
        contract, _ = self.cli()
        path = Path(contract["data"]["path"])
        contract, rows = self.cli("--level", "turns", "--out", str(path))
        self.assertTrue(contract["ok"])
        self.assertEqual(rows[0]["level"], "turns")
        self.assertEqual(list(self.home.glob("session-digest-*.jsonl")), [])

    def test_redaction_covers_every_output_text_field(self):
        secret = "sk-" + "synthetic" * 5
        sess = Session("omp", secret, secret, "/nonexistent/" + secret,
                          branch=secret, recap=secret)
        sess.skills = [secret]
        sess.turns = [Turn(SINCE, secret, secret, {secret: 1},
                              [secret], ["[main abc1234] " + secret])]
        session, count_s = _session_row(sess, f.TZ8, Path(sess.cwd).name, True)
        turn, count_t = _turn_row(sess.turns[0], sess, "turns", f.TZ8, True)
        serialized = json.dumps([session, turn])
        self.assertNotIn(secret, serialized)
        self.assertEqual(count_s + count_t, serialized.count("[REDACTED:api-key]"))
        raw, count = _session_row(sess, f.TZ8, Path(sess.cwd).name, False)
        self.assertIn(secret, json.dumps(raw))
        self.assertEqual(count, 0)

    def test_redaction_counts_only_serialized_fields(self):
        sess = Session("claude-code", "example", "example", CWD)
        sess.turns = [Turn(SINCE, "visible"), Turn(SINCE, "sk-" + "example" * 4)]
        _, count = _session_row(sess, f.TZ8, Path(sess.cwd).name, True)
        self.assertEqual(count, 0)

    def test_all_redaction_patterns_and_truncation_order(self):
        examples = [
            "sk-" + "example" * 4, "ghp_" + "example" * 4,
            "github_pat_" + "example" * 4, "AKIA" + "A" * 16,
            "Bearer " + "example" * 4, "password=synthetic-value", "密码=synthetic-value",
            "-----BEGIN PRIVATE KEY-----\n" + "x" * 1200 + "\n-----END PRIVATE KEY-----",
        ]
        for secret in examples:
            with self.subTest(pattern=secret.split()[0][:8]):
                sess = Session("omp", "synthetic", secret, CWD, recap=secret)
                sess.turns = [Turn(SINCE, secret, secret)]
                row, count = _session_row(sess, f.TZ8, Path(sess.cwd).name, True)
                self.assertNotIn(secret, json.dumps(row, ensure_ascii=False))
                self.assertEqual(count, 3)
                self.assertNotIn("…[+", row["firstPrompt"])

    def test_failure_and_source_paths_are_redacted(self):
        secret = "sk-" + "synthetic" * 5
        contract, _ = self.cli("--level", secret)
        self.assertFalse(contract["ok"])
        self.assertNotIn(secret, json.dumps(contract))
        bad = self.home / ".codex/sessions" / f"rollout-{secret}.jsonl"
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"\xff\xfe")
        contract, rows = self.cli()
        self.assertTrue(contract["ok"])
        self.assertEqual(contract["data"]["sources"]["codex"]["status"], "error")
        self.assertEqual(contract["data"]["counts"]["redactions"], 1)
        self.assertNotIn(secret, json.dumps([contract, rows]))

    def test_sensitive_output_path_is_rejected_without_disclosure(self):
        secret = "sk-" + "synthetic" * 5
        contract, _ = self.cli("--out", str(self.home / (secret + ".jsonl")))
        self.assertFalse(contract["ok"])
        self.assertNotIn(secret, json.dumps(contract))

    def test_cc_keeps_user_text_around_context_blocks(self):
        for content in (
            "<system-reminder>context</system-reminder>\nBuild the feature",
            "Build <system-reminder>context</system-reminder>the feature",
            "Build the feature\n<system-reminder>context</system-reminder>",
        ):
            with self.subTest(content=content):
                self.assertEqual(_cc_extract_text(f.cc_user(content)), "Build the feature")
        self.assertIsNone(_cc_extract_text(f.cc_user("<system-reminder>context</system-reminder>")))

    def test_cc_slash_command_order_and_arguments(self):
        for content in (
            "<command-name>/demo</command-name><command-args>check</command-args>",
            "<command-message>demo</command-message><command-name>/demo</command-name><command-args>check</command-args>",
            "<command-name>demo</command-name><command-message>/demo check</command-message>",
        ):
            with self.subTest(content=content):
                self.assertEqual(_cc_extract_text(f.cc_user(content)), "/demo check")

    def test_claude_xml_prompt_and_bad_metadata_stay_isolated(self):
        base = self.home / ".claude/projects/repo"
        f._w(base / "session.jsonl", [
            f.cc_user("first"),
            f.cc_assistant("first reply"),
            f.cc_user("<example>Validate this XML</example>"),
            {"type": "assistant", "message": None},
            f.cc_assistant("XML reply"),
        ])
        meta = base / "session/subagents/bad.meta.json"
        meta.parent.mkdir(parents=True)
        meta.write_text("null")
        contract, rows = self.cli("--level", "turns")
        source = contract["data"]["sources"]["claude-code"]
        self.assertEqual(source["skippedLines"], 1)
        self.assertEqual(source["errors"], [str(meta)])
        self.assertEqual([(r["prompt"], r["reply"]) for r in rows if r["type"] == "turn"],
                         [("first", "first reply"), ("<example>Validate this XML</example>", "XML reply")])

    def test_claude_branch_replies_follow_ancestry_and_compaction_is_not_a_prompt(self):
        def entry(record, uid, parent):
            return {**record, "uuid": uid, "parentUuid": parent}
        f._w(self.home / ".claude/projects/project/branch.jsonl", [
            entry(f.cc_user("first"), "first", None),
            entry(f.cc_user("forked"), "fork", "first"),
            entry(f.cc_assistant("fork reply"), "fork-reply", "fork"),
            {"type": "system", "subtype": "compact_boundary", "uuid": "compact",
             "parentUuid": None, "logicalParentUuid": "first"},
            entry({**f.cc_user("automatic summary"), "isCompactSummary": True}, "summary", "compact"),
            entry(f.cc_assistant("first reply"), "reply", "summary"),
            entry(f.cc_assistant("reply with missing parent"), "orphan", "missing"),
        ])
        _, (_, _, first, forked) = self.cli("--level", "turns")
        self.assertEqual([(first["prompt"], first["reply"]), (forked["prompt"], forked["reply"])],
                         [("first", "first reply"), ("forked", "fork reply")])

    def test_claude_tool_results_keep_only_confirmed_changes_and_array_commits(self):
        tools = [
            {"id": "edit", "name": "Edit", "input": {"file_path": f"{CWD}/failed.py"}},
            {"id": "pending", "name": "Write", "input": {"file_path": f"{CWD}/pending.py"}},
            {"id": "write", "name": "Write", "input": {"file_path": f"{CWD}/written.py"}},
            {"id": "bash", "name": "Bash", "input": {"command": "git commit"}},
            {"id": "failed-commit", "name": "Bash", "input": {"command": "git commit"}},
            {"id": "read", "name": "Read", "input": {"file_path": f"{CWD}/old.log"}},
        ]
        f._w(self.home / ".claude/projects/project/edits.jsonl", [
            f.cc_user("run tools", cwd=CWD),
            f.cc_assistant(tools=tools),
            f.cc_user("follow-up", f.T_D14_12),
            f.cc_tool_result("edit", error=True),
            f.cc_tool_result("write"),
            f.cc_tool_result("bash", [{"type": "text", "text": "[main abc1234] committed"}]),
            f.cc_tool_result("failed-commit", "[main abc1235] failed", error=True),
            f.cc_tool_result("read", "[main abc1236] historical log"),
        ])
        _, (_, _, first, second) = self.cli("--level", "turns")
        self.assertEqual(first["filesChanged"], ["written.py"])
        self.assertEqual(first["commits"], ["[main abc1234] committed"])
        self.assertEqual(second["filesChanged"], [])
        self.assertEqual(second["commits"], [])

    def test_claude_nested_subagents_fold_into_the_dispatching_turn(self):
        base = self.home / ".claude/projects/project"
        f._w(base / "root.jsonl", [
            f.cc_user("start", cwd=CWD),
            f.cc_assistant(tools=[{"id": "spawn-child", "name": "Agent"}]),
        ])
        sub = base / "root/subagents"
        f._w(sub / "agent-child.jsonl", [
            f.cc_assistant(tools=[{"id": "spawn-grandchild", "name": "Agent"}], is_sidechain=True),
        ])
        (sub / "agent-child.meta.json").write_text('{"toolUseId":"spawn-child"}')
        f._w(sub / "nested/agent-grandchild.jsonl", [
            f.cc_assistant(tools=[{
                "id": "edit", "name": "Edit", "input": {"file_path": f"{CWD}/nested.py"},
            }], is_sidechain=True),
            f.cc_tool_result("edit"),
        ])
        (sub / "nested/agent-grandchild.meta.json").write_text(
            '{"toolUseId":"spawn-grandchild","parentAgentId":"child"}')
        _, (_, session, turn) = self.cli("--level", "turns")
        self.assertEqual(session["subagentCount"], 2)
        self.assertEqual(turn["filesChanged"], ["nested.py"])

    def test_cc_subagent_is_assigned_only_to_dispatching_turn(self):
        f.write_cc_sessions(self.home, CWD)
        path = next((self.home / ".claude/projects").glob("*/*/subagents/*.jsonl"))
        records, _ = read_jsonl(path)
        records.extend([
            f.cc_assistant(tools=[{"id": "commit", "name": "Bash", "input": {"command": "git commit"}}]),
            f.cc_tool_result("commit", "[main abc1234] delegated change"),
        ])
        f._w(path, records)
        sessions, _ = load_cc_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        sess = next(s for s in sessions if s.id == "sess-aaa")
        self.assertEqual([i for i, t in enumerate(sess.turns) if "src/sub.py" in t.files_changed], [2])
        self.assertEqual(sess.subagent_count, 1)
        self.assertEqual([i for i, t in enumerate(sess.turns) if t.commits], [2])
        self.assertEqual(sess.turns[2].commits, ["[main abc1234] delegated change"])
        sessions, _ = load_cc_sessions(self.home, SINCE, SINCE + timedelta(hours=10), None, f.TZ8)
        sess = next(s for s in sessions if s.id == "sess-aaa")
        self.assertEqual(sess.subagent_count, 0)
        self.assertFalse(any("src/sub.py" in t.files_changed for t in sess.turns))

    def test_omp_accepts_title_before_session(self):
        f.write_omp_sessions(self.home, CWD)
        path = next((self.home / ".omp/agent/sessions").rglob("*.jsonl"))
        records, _ = read_jsonl(path)
        records.sort(key=lambda r: 0 if r["type"] == "title" else 1)
        f._w(path, records)
        sessions, _ = load_omp_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual(len(sessions), 1)
        self.assertEqual([t.prompt for t in sessions[0].turns], ["first omp prompt", "second omp prompt"])
        self.assertEqual(sessions[0].title, "omp session")

    def test_omp_uses_last_entry_even_when_not_message(self):
        f.write_omp_sessions(self.home, CWD)
        path = next((self.home / ".omp/agent/sessions").rglob("*.jsonl"))
        records, _ = read_jsonl(path)
        records.append({"type": "model_change", "id": "last", "parentId": "msg-007", "timestamp": f.T_D14_12})
        f._w(path, records)
        sessions, _ = load_omp_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual([t.prompt for t in sessions[0].turns], ["first omp prompt", "abandoned branch msg"])

    def test_omp_out_of_range_prompt_still_ends_previous_turn(self):
        sid = "omp-boundary"
        after_midnight = (UNTIL + timedelta(minutes=1)).isoformat()
        f._w(self.home / ".omp/agent/sessions/project/boundary.jsonl", [
            f.omp_session_entry(sid, f.T_D14_23, CWD),
            f.omp_msg("user", "included", "u1", sid, f.T_D14_23),
            f.omp_msg("assistant", "included reply", "a1", "u1", after_midnight),
            f.omp_msg("user", "excluded", "u2", "a1", after_midnight),
            f.omp_msg("assistant", "excluded reply", "a2", "u2", after_midnight),
        ])
        _, rows = self.cli("--level", "turns")
        turns = [row for row in rows if row["type"] == "turn"]
        self.assertEqual([(row["prompt"], row["reply"]) for row in turns],
                         [("included", "included reply")])

    def test_omp_extracts_active_branch_commits_and_both_skill_path_forms(self):
        sid = "omp-skills"
        ts = f.T_D14_08
        commit = "[main abc1234] keep this"
        f._w(self.home / ".omp/agent/sessions/project/skills.jsonl", [
            f.omp_session_entry(sid, ts, CWD),
            f.omp_msg("user", "do the work", "u", sid, ts),
            f.omp_tool_call("read", {"path": "/skills/file-skill/SKILL.md"}, "a", "u", ts),
            f.omp_tool_call("read", {"path": "skill://uri-skill"}, "b", "a", ts),
            f.omp_tool_call("read", {"path": "skill://abandoned"}, "off", "a", ts),
            f.omp_tool_call("bash", {"command": "git commit"}, "c", "b", ts),
            {"type": "message", "id": "d", "parentId": "c", "timestamp": ts,
             "message": {"role": "toolResult", "toolCallId": "tc-c", "isError": False, "content": [
                 {"type": "text", "text": "[main abc123456789] keep this"},
                 {"type": "text", "text": commit},
             ]}},
        ])
        _, (_, session, turn) = self.cli("--level", "turns")
        self.assertEqual(session["skills"], ["file-skill", "uri-skill"])
        self.assertEqual(session["commits"], [commit])
        self.assertEqual(turn["commits"], [commit])

    def test_omp_bad_message_keeps_the_rest_of_the_active_branch(self):
        sid, ts = "omp-malformed", f.T_D14_08
        f._w(self.home / ".omp/agent/sessions/project/malformed.jsonl", [
            f.omp_session_entry(sid, ts, CWD),
            f.omp_msg("user", "first prompt", "u", sid, ts),
            {"type": "message", "id": "bad", "parentId": "u", "timestamp": ts,
             "message": {"role": "user", "content": None}},
            f.omp_msg("assistant", "first reply", "a", "bad", ts),
        ])
        contract, (_, _, turn) = self.cli("--level", "turns")
        self.assertEqual(contract["data"]["sources"]["omp"]["skippedLines"], 1)
        self.assertEqual((turn["prompt"], turn["reply"]), ("first prompt", "first reply"))

    def test_omp_legacy_header_string_prompt_and_synthetic_message(self):
        ts = f.T_D14_08
        base = self.home / ".omp/agent/sessions/project"
        f._w(base / "legacy.jsonl", [
            {**f.omp_session_entry("legacy", ts, CWD), "version": 1, "title": "header title"},
            {"type": "message", "timestamp": ts, "message": {"role": "user", "content": "legacy prompt"}},
        ])
        auto = f.omp_msg("user", "continue automatically", "a", "u", ts)
        auto["message"]["synthetic"] = True
        f._w(base / "modern.jsonl", [
            f.omp_title_entry("current title", ts),
            {**f.omp_session_entry("modern", ts, CWD), "title": "header title"},
            {"type": "message", "id": "u", "parentId": None, "timestamp": ts,
             "message": {"role": "user", "content": "original prompt"}},
            auto,
            {"type": "title_change", "id": "t", "parentId": "a", "timestamp": ts, "title": "audit title"},
            f.omp_msg("user", "steering input", "s", "t", ts, steering=True),
        ])
        contract, rows = self.cli("--level", "turns")
        self.assertEqual(contract["data"]["sources"]["omp"]["skippedLines"], 0)
        self.assertEqual({r["id"]: r["title"] for r in rows if r["type"] == "session"},
                         {"legacy": "header title", "modern": "current title"})
        self.assertEqual([r["prompt"] for r in rows if r["type"] == "turn"],
                         ["legacy prompt", "original prompt", "steering input"])

    def test_omp_tool_results_exclude_failed_edits_and_commits(self):
        ts = f.T_D14_08
        f._w(self.home / ".omp/agent/sessions/project/tools.jsonl", [
            f.omp_session_entry("tools", ts, CWD),
            f.omp_msg("user", "run", "u", None, ts),
            f.omp_tool_call("edit", {"path": f"{CWD}/failed.py"}, "e", "u", ts),
            f.omp_tool_result("e", "e-result", "e", ts, error=True),
            f.omp_tool_call("write", {"path": f"{CWD}/written.py"}, "w", "e-result", ts),
            f.omp_tool_result("w", "w-result", "w", ts),
            f.omp_tool_call("bash", {"command": "git commit"}, "b", "w-result", ts),
            f.omp_tool_result("b", "b-result", "b", ts, "[main abc1234] committed"),
            f.omp_tool_call("bash", {"command": "git commit"}, "f", "b-result", ts),
            f.omp_tool_result("f", "f-result", "f", ts, "[main abc1235] failure", error=True),
        ])
        _, (_, _, turn) = self.cli("--level", "turns")
        self.assertEqual(turn["filesChanged"], ["written.py"])
        self.assertEqual(turn["commits"], ["[main abc1234] committed"])

    def test_configured_sources_share_scan_and_output_protection(self):
        cc = self.home / "cc-config"
        omp = self.home / "omp-flat"
        f._w(cc / "projects/project/session.jsonl", [f.cc_user("Claude input", cwd=CWD)])
        f._w(omp / "session.jsonl", [
            f.omp_session_entry("omp-custom", f.T_D14_08, CWD),
            f.omp_msg("user", "omp input", "u", None, f.T_D14_08),
        ])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "~/cc-config",
                                    "PI_CODING_AGENT_SESSION_DIR": "~/omp-flat"}):
            contract, rows = self.cli("--session", "claude-code:session")
            self.assertEqual([r["agent"] for r in rows if r["type"] == "session"], ["claude-code"])
            self.assertEqual(contract["data"]["sources"]["omp"]["status"], "ok")
            self.assertFalse(contract["data"]["sources"]["omp"]["scanned"])
            _, rows = self.cli("--session", "omp:omp-custom")
            self.assertEqual([r["agent"] for r in rows if r["type"] == "session"], ["omp"])
            for root in (cc / "projects", omp):
                out = root / "report.jsonl"
                contract, _ = self.cli("--out", str(out))
                self.assertFalse(contract["ok"])
                self.assertFalse(out.exists())

    def test_omp_profile_data_overrides_default_agent_and_reads_recaps(self):
        f.write_omp_sessions(self.home, CWD)
        agent = self.home / ".omp/agent"
        named_data = self.home / "xdg #data/omp/profiles/work"
        named_data.parent.mkdir(parents=True)
        agent.rename(named_data)
        with patch.dict(os.environ, {"OMP_PROFILE": "work", "PI_CODING_AGENT_DIR": str(agent),
                                    "XDG_DATA_HOME": str(self.home / "xdg #data")}):
            contract, (_, session) = self.cli()
            self.assertTrue(contract["ok"])
            self.assertEqual(session["agent"], "omp")
            self.assertEqual(session["recap"], "summary of omp session")
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(named_data)}):
            _, (_, session) = self.cli()
            self.assertEqual(session["recap"], "summary of omp session")

    def test_project_lookup_is_reused_only_within_a_digest(self):
        sessions = [Session("codex", "x", "x", CWD), Session("omp", "y", "y", CWD)]
        for session in sessions:
            session.turns.append(Turn(SINCE, "prompt"))
        with patch("session_digest_lib.output._project_name", return_value="project") as resolve:
            for run in range(1, 3):
                data = write_digest(sessions, {}, level="index", since=SINCE, until=UNTIL,
                                    tz=f.TZ8, redact=True, out_path=str(self.home / "digest.jsonl"))
                self.assertEqual(data["counts"]["sessions"], 2)
                self.assertEqual(resolve.call_count, run)

    def test_project_query_unions_turns_from_all_agents_and_respects_session_filter(self):
        root = self.home / "repo"
        f.make_git_repo(root)
        subdir = root / "src"
        subdir.mkdir()
        worktree = f.make_git_worktree(root, self.home / "linked")
        other = str(self.home / "deleted-other")
        for timestamp in (f.T_BEFORE, f.T_D14_08):
            self.codex(f"other-{timestamp[11:13]}", [f._cri("user", "other", timestamp)], cwd=other)
        selected = self.codex("linked", [f._cri("user", "old Codex", f.T_BEFORE),
                                         f._cri("user", "new Codex", f.T_D14_08)], cwd=str(worktree))
        claude = self.home / ".claude/projects/encoded/claude.jsonl"
        f._w(claude, [
            f.cc_user("old Claude", f.T_BEFORE, cwd=str(subdir)),
        ])
        omp = self.home / ".omp/agent/sessions/omp.jsonl"
        f._w(omp, [
            f.omp_session_entry("omp", f.T_BEFORE, str(root)),
            f.omp_msg("user", "old omp", "1", None, f.T_BEFORE),
        ])
        old_mtime = SINCE.timestamp() - 86400
        for path in (selected, claude, omp):
            os.utime(path, (old_mtime, old_mtime))

        contract, rows = self.cli("--project", "repo", "--level", "turns")
        self.assertTrue(contract["ok"], contract)
        self.assertEqual(contract["data"]["projectPath"], str(root.resolve()))
        self.assertCountEqual([row["prompt"] for row in rows if row["type"] == "turn"],
                              ["old Codex", "new Codex", "old Claude", "old omp", "other"])
        project_only, rows = self.cli("--project", str(worktree), "--level", "prompts", with_time=False)
        self.assertTrue(project_only["ok"], project_only)
        self.assertEqual(rows[0]["projectPath"], str(root.resolve()))
        self.assertIsNone(rows[0]["since"])
        self.assertIsNone(rows[0]["until"])
        self.assertEqual(rows[0]["counts"]["turns"], 4)
        filtered, rows = self.cli("--project", str(root), "--session", "codex:linked")
        self.assertTrue(filtered["ok"], filtered)
        self.assertEqual([(row["id"], row["turnCount"]) for row in rows[1:]], [("linked", 2)])

    def test_project_name_disambiguates_deleted_paths_and_ignores_inferred_cwd(self):
        a, b = (self.home / prefix / "same-name" for prefix in ("a", "b"))
        for sid, path in (("a", a), ("b", b)):
            self.codex(sid, [f._cri("user", sid, f.T_D14_08)], cwd=str(path))
        f._w(self.home / ".claude/projects" / f._encode_cwd(str(a)) / "unknown.jsonl", [
            f.cc_user("missing cwd", f.T_D14_08),
        ])
        ambiguous, _ = self.cli("--project", "same-name", with_time=False)
        self.assertFalse(ambiguous["ok"])
        for path in (a, b):
            self.assertIn(str(path.resolve()), ambiguous["error"]["nextStep"])
        exact, rows = self.cli("--project", str(a), with_time=False)
        self.assertTrue(exact["ok"], exact)
        self.assertEqual([row["id"] for row in rows[1:]], ["a"])
        time_only, rows = self.cli()
        self.assertTrue(time_only["ok"], time_only)
        self.assertNotIn("projectPath", rows[0])
        self.assertIn("unknown", [row["id"] for row in rows[1:]])

    def test_project_query_rejects_incomplete_dates_and_unknown_name(self):
        for args in (("--project", CWD, "--since", "2026-11-14"),
                     ("--project", CWD, "--until", "2026-11-15"),
                     ("--project", "no-such-project"), ("--project", "")):
            with self.subTest(args=args):
                contract, _ = self.cli(*args, with_time=False)
                self.assertFalse(contract["ok"])
                self.assertIn("nextStep", contract["error"])

    def test_codex_subagent_folds_across_midnight_and_drilldown(self):
        self.codex("parent", [f._cri("user", "first turn", f.T_D14_08),
                              f._cri("user", "night turn", f.T_D14_23),
                              f._cri("user", "next day", "2026-11-15T01:00:00+08:00")])
        self.codex("child", [f._cri("user", "delegated", f.T_D15_00),
                             *f._exec('tools.apply_patch("*** Begin Patch\\n*** Add File: src/sub.py\\n+x\\n*** End Patch")', f.T_D15_00,
                                      [{"type": "input_text", "text": "[main abc1234] subtask"}])],
                   parent="parent", timestamp=f.T_D15_00, compressed=True)
        self.codex("later-child", [f._cri("user", "later task", "2026-11-15T02:00:00+08:00")],
                   parent="parent", timestamp="2026-11-15T02:00:00+08:00")
        contract, rows = self.cli("--level", "turns", "--session", "codex:parent")
        self.assertTrue(contract["ok"])
        sessions = [r for r in rows if r["type"] == "session"]
        turns = [r for r in rows if r["type"] == "turn"]
        self.assertEqual([r["id"] for r in sessions], ["parent"])
        self.assertEqual(sessions[0]["subagentCount"], 1)
        self.assertEqual(turns[0]["filesChanged"], [])
        self.assertEqual(turns[1]["filesChanged"], ["src/sub.py"])
        self.assertEqual(turns[1]["commits"], ["[main abc1234] subtask"])

    def test_codex_nested_subagent_keeps_parent_relative_paths(self):
        self.codex("parent", [f._cri("user", "parent task", f.T_D14_08)])
        self.codex("child", [f._cri("user", "child task", f.T_D14_12)],
                   parent="parent", timestamp=f.T_D14_12)
        path = self.codex("grandchild", [f._cri("user", "nested task", f.T_D14_12),
                                       *f._exec('tools.apply_patch("*** Add File: nested.py\\n+new")', f.T_D14_12)],
                          parent="child", timestamp=f.T_D14_12)
        records, _ = read_jsonl(path)
        records[0]["payload"]["cwd"] = CWD + "/subdir"
        f._w(path, records)
        sessions, _ = load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].subagent_count, 2)
        self.assertEqual(sessions[0].turns[0].files_changed, ["subdir/nested.py"])

    def test_codex_native_actions_without_a_child_prompt_keep_their_parent_turn(self):
        old, later = f.T_D14_08, f.T_D14_12
        merge_args = {"repository_full_name": "example/project", "pr_number": 2}
        merge_result = {"structuredContent": {"merged": True}, "isError": False}
        def pr_event(tool, status, arguments):
            return codex_event("item_completed", later, item={
                "type": "McpToolCall", "tool": tool, "status": status,
                "arguments": arguments, "result": merge_result,
            })
        self.codex("parent", [
            codex_event("task_started", old, turn_id="dispatch"),
            f._cri("user", "dispatch", old),
            codex_event("task_complete", old, turn_id="dispatch"),
            codex_event("task_started", later, turn_id="later"),
            f._cri("user", "later", later),
            pr_event("github.get_pull_request", "completed", {**merge_args, "pr_number": 1}),
            pr_event("github.merge_pull_request", "failed", {**merge_args, "pr_number": 3}),
            pr_event("github.merge_pull_request", "completed", merge_args),
        ])
        self.codex("child", [
            f._cri("user", "inherited prompt", old),
            *f._exec("tools.exec_command({cmd: 'echo fixture'})", old,
                     [{"type": "text", "text": "[main fed1234] inherited"}]),
            codex_event("task_started", later, turn_id="child-turn",
                        turn_attribution={"parent_turn_id": "dispatch"}),
            {"type": "response_item", "timestamp": later, "payload": {"type": "agent_message"}},
            codex_event("item_completed", later, turn_id="child-turn", item={
                "type": "CommandExecution", "status": "completed", "exit_code": 0,
                "command": ["/bin/zsh", "-lc", "git add example && git -C '/tmp/example repo' --literal-pathspecs commit -m test"],
                "aggregated_output": "[main abc1234] verified",
            }),
            codex_event("item_completed", later, turn_id="child-turn", item={
                "type": "CommandExecution", "status": "completed", "exit_code": 1,
                "command": ["git", "commit"], "aggregated_output": "[main def5678] failed",
            }),
            codex_event("item_completed", later, turn_id="child-turn", item={
                "type": "CommandExecution", "status": "completed", "exit_code": 0,
                "command": ["/bin/sh", "-c", "printf '; git commit\\n[main fab1234] copied'"],
                "aggregated_output": "[main fab1234] copied",
            }),
            *f._exec("tools.exec_command({cmd: 'echo fixture'})", later,
                     [{"type": "text", "text": "[main def5678] failed"}]),
        ], parent="parent", timestamp=later)
        _, (_, session, first, second) = self.cli("--level", "turns")
        self.assertEqual(first["commits"], ["[main abc1234] verified"])
        self.assertEqual(second["commits"], [])
        self.assertNotIn("mergedPullRequests", first)
        self.assertEqual(second["mergedPullRequests"], [{"repository": "example/project", "number": 2}])
        self.assertEqual(session["mergedPullRequests"], second["mergedPullRequests"])
        self.assertEqual(session["subagentCount"], 1)
        self.assertNotIn("unassignedActivity", session)

    def test_codex_unmatched_parent_turn_keeps_session_level_facts(self):
        ts = f.T_D14_08
        self.codex("parent", [])
        self.codex("child", [
            codex_event("task_started", ts, turn_attribution={"parent_turn_id": "missing"}),
            codex_event("item_completed", ts, item={
                "type": "CommandExecution", "status": "completed", "exit_code": 0,
                "command": ["git", "commit"], "aggregated_output": "[main abc1234] verified",
            }),
        ], parent="parent")
        _, (_, session) = self.cli("--level", "turns")
        self.assertEqual(session["id"], "parent")
        self.assertEqual(session["turnCount"], 0)
        self.assertEqual(session["firstPrompt"], "")
        self.assertEqual(session["commits"], ["[main abc1234] verified"])
        self.assertEqual(session["unassignedActivity"]["commits"], session["commits"])
        self.assertEqual(session["subagentCount"], 1)

    def test_codex_rollout_copy_and_progress_do_not_inflate_results(self):
        ts = f.T_D14_08
        records = [
            f._cri("user", "first", ts),
            f._cri("assistant", "final", ts, phase="final_answer"),
            f._cri("assistant", "progress", ts, phase="commentary"),
            f._cri("user", "second", ts),
            f._cri("assistant", "unfinished", ts, phase="commentary"),
        ]
        path = self.codex("copy", records)
        archived = self.home / ".codex/archived_sessions" / path.name
        archived.parent.mkdir()
        archived.write_bytes(path.read_bytes())
        _, (_, session, first, second) = self.cli("--level", "turns")
        self.assertEqual(session["turnCount"], 2)
        self.assertEqual((first["reply"], second["reply"]), ("final", ""))

    def test_drilldown_skips_unrelated_sources(self):
        self.codex("selected", [f._cri("user", "select this", f.T_D14_08)])
        f.write_cc_sessions(self.home, CWD)
        f.write_omp_sessions(self.home, CWD)
        contract, (_, session) = self.cli("--session", "codex:selected")
        self.assertEqual(session["id"], "selected")
        sources = contract["data"]["sources"]
        self.assertEqual(sources["codex"]["files"], 1)
        for agent in ("claude-code", "omp"):
            self.assertEqual(sources[agent],
                             {"status": "ok", "files": 0, "skippedLines": 0, "errors": [], "scanned": False})

    def test_codex_attributes_skills_to_the_in_range_parent_turn(self):
        first, next_day = f.T_D14_23, "2026-11-15T02:00:00+08:00"
        def skill(name, at):
            return f._cri("user", f"<skill><name>{name}</name></skill>", at)
        self.codex("parent", [
            skill("leading", first),
            f._cri("user", "in-range", first),
            skill("current", first),
            *f._exec('tools.exec_command({cmd: "cat /tmp/direct/SKILL.md"})', first),
            {"type": "event_msg", "timestamp": next_day, "payload": {"type": "task_started"}},
            skill("next-injected", next_day),
            f._cri("user", "next day", next_day),
            *f._exec('tools.exec_command({cmd: "cat /tmp/next-tool/SKILL.md"})', next_day),
        ])
        self.codex("child", [f._cri("user", "delegated", f.T_D15_00),
                             skill("delegated", f.T_D15_00)],
                   parent="parent", timestamp=f.T_D15_00)
        self.codex("next-child", [f._cri("user", "delegated next day", next_day),
                                  skill("delegated-next", next_day)],
                   parent="parent", timestamp=next_day)
        _, (_, session) = self.cli("--session", "codex:parent")
        self.assertEqual(session["skills"], ["leading", "current", "direct", "delegated"])

    def test_codex_patch_ignores_quotes_in_js_comments(self):
        code = "// don't parse this quote\n/* `ignored */\ntools.apply_patch(\"*** Add File: src/new.py\\n+x\");"
        self.assertEqual(_codex_patch_paths(code), ["src/new.py"])

    def test_corrupt_zstd_does_not_abort_other_sessions(self):
        self.codex("valid", [f._cri("user", "valid prompt", f.T_D14_08)])
        (self.home / ".codex/sessions/rollout-bad.jsonl.zst").write_bytes(b"not-zstd")
        contract, rows = self.cli()
        self.assertTrue(contract["ok"])
        self.assertEqual([r["id"] for r in rows if r["type"] == "session"], ["valid"])
        self.assertEqual(contract["data"]["sources"]["codex"]["status"], "error")

    def test_codex_patch_string_forms_and_move(self):
        patch_text = "*** Begin Patch\n*** Update File: src/old.py\n*** Move to: src/new.py\n@@\n-old\n+new\n*** End Patch"
        forms = [json.dumps(patch_text), "`" + patch_text + "`", "'" + patch_text.replace("\n", "\\n") + "'"]
        for i, literal in enumerate(forms):
            self.codex(str(i), [f._cri("user", "Rename", f.T_D14_08),
                                *f._exec(f"await tools.apply_patch({literal});", f.T_D14_08)])
        sessions, _ = load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual(len(sessions), len(forms))
        for sess in sessions:
            self.assertEqual(sess.turns[0].files_changed, ["src/old.py", "src/new.py"])

    def test_codex_bad_first_line_does_not_discard_valid_session(self):
        path = self.codex("recoverable", [f._cri("user", "valid prompt", f.T_D14_08)])
        path.write_text("not-json\nnull\n[]\n" + path.read_text())
        sessions, src = load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual([s.id for s in sessions], ["recoverable"])
        self.assertEqual(src["skippedLines"], 3)

    def test_codex_rereads_a_rollout_changed_since_discovery(self):
        path = self.codex("live", [f._cri("user", "first prompt", f.T_D14_08)])
        mtime = SINCE.timestamp() + 1
        os.utime(path, (mtime, mtime))
        read = Source.read

        def read_then_append(source, file, *args, **kwargs):
            records = read(source, file, *args, **kwargs)
            if file == path:
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(f._cri("user", "new prompt", f.T_D14_12)) + "\n")
                os.utime(path, (mtime, mtime))
            return records

        with patch.object(Source, "read", read_then_append):
            sessions, source = load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual(source["files"], 1)
        self.assertEqual([turn.prompt for turn in sessions[0].turns], ["first prompt", "new prompt"])

    def test_codex_skips_malformed_nested_records_without_losing_the_turn(self):
        bad_meta = {"type": "session_meta", "payload": "invalid metadata"}
        path = self.codex("recoverable", [
            f._cri("user", "keep this", f.T_D14_08),
            {"type": "response_item", "payload": "invalid payload"},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [None]}},
            f._cri("assistant", "keep this reply", f.T_D14_08),
        ])
        path.write_text(json.dumps(bad_meta) + "\n" + path.read_text())
        contract, (_, session, turn) = self.cli("--level", "turns")
        self.assertEqual(contract["data"]["sources"]["codex"]["skippedLines"], 3)
        self.assertEqual(session["id"], "recoverable")
        self.assertEqual(turn["prompt"], "keep this")
        self.assertEqual(turn["reply"], "keep this reply")

    def test_codex_unreadable_file_reports_source_error(self):
        self.codex("readable", [f._cri("user", "keep this", f.T_D14_08)])
        damaged = self.codex("unreadable", [])
        damaged.write_bytes(b"\xff\n")
        contract, rows = self.cli()
        self.assertEqual([row["id"] for row in rows[1:]], ["readable"])
        src = contract["data"]["sources"]["codex"]
        self.assertEqual(src["status"], "error")
        self.assertEqual(src["errors"], [str(damaged)])


if __name__ == "__main__":
    unittest.main()
