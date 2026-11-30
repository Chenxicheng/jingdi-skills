"""Check Claude Code and Codex source formats through the CLI."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import fixtures as f
from test_regressions import CWD, codex_event
from test_session_digest import run


class TestSourceFormats(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()

    def cli(self, *args, with_time=True):
        time_args = ("--since", f.SINCE, "--until", f.UNTIL) if with_time else ()
        stdout, stderr, code = run([*time_args, *args], home=self.home)
        self.assertEqual((code, stderr), (0, ""))
        contract = json.loads(stdout)
        self.assertTrue(contract["ok"], contract)
        rows = [json.loads(line) for line in Path(contract["data"]["path"]).read_text().splitlines()]
        return contract, rows

    def codex(self, sid, records, cwd=CWD):
        path = self.home / ".codex/sessions" / f"rollout-{sid}.jsonl"
        f._w(path, [f.codex_meta(sid, f.T_D14_08, cwd), *records])
        return path

    def test_time_query_uses_record_timestamps_in_restored_logs(self):
        claude = self.home / ".claude/projects/project/claude.jsonl"
        f._w(claude, [f.cc_user("Claude prompt", cwd=CWD)])
        codex = self.codex("codex", [f._cri("user", "Codex prompt", f.T_D14_08)])
        for path in (claude, codex):
            os.utime(path, (100, 100))

        contract, rows = self.cli("--level", "prompts")
        self.assertTrue(contract["ok"], contract)
        self.assertCountEqual([row["prompt"] for row in rows if row["type"] == "turn"],
                              ["Claude prompt", "Codex prompt"])

    def test_project_lookup_preserves_windows_directories_in_both_logs(self):
        cwd = r"C:\workspace\synthetic-project"
        project = self.home / ".claude/projects/project"
        f._w(project / "claude.jsonl", [f.cc_user("Claude prompt", cwd=cwd),
                                        f.cc_assistant(tools=[{"id": "spawn", "name": "Agent"}])])
        child = project / "claude/subagents/agent-child.jsonl"
        f._w(child, [
            {**f.cc_assistant(tools=[
                {"id": "edit", "name": "Edit", "input": {"file_path": cwd + r"\child\claude.py"}},
                {"id": "sibling", "name": "Edit", "input": {"file_path": cwd + r"\sibling.py"}},
            ]), "cwd": cwd + r"\child"},
            f.cc_tool_result("edit"),
            f.cc_tool_result("sibling"),
        ])
        child.with_suffix(".meta.json").write_text('{"toolUseId":"spawn"}')
        self.codex("codex", [f._cri("user", "Codex prompt", f.T_D14_08),
                             *f._exec('tools.apply_patch("*** Add File: codex.py\\n+x")', f.T_D14_08)], cwd=cwd)

        contract, rows = self.cli("--project", cwd, with_time=False)
        self.assertTrue(contract["ok"], contract)
        self.assertCountEqual([(row["agent"], row["cwd"]) for row in rows[1:]],
                              [("claude-code", cwd), ("codex", cwd)])
        self.assertEqual({row["agent"]: row["filesChanged"] for row in rows[1:]},
                         {"claude-code": [r"child\claude.py", "sibling.py"], "codex": ["codex.py"]})

    def test_claude_assigns_resumed_subagent_activity_to_the_new_turn(self):
        base = self.home / ".claude/projects/project"
        f._w(base / "root.jsonl", [
            f.cc_user("start", f.T_BEFORE, cwd=CWD),
            f.cc_assistant(tools=[{"id": "spawn", "name": "Agent"}], ts=f.T_BEFORE),
            f.cc_user("continue", f.T_D14_23, cwd=CWD),
            f.cc_assistant(tools=[{"id": "resume", "name": "SendMessage", "input": {"to": "worker"}}],
                           ts=f.T_D14_23),
            f.cc_tool_result("resume", ts=f.T_D14_23),
            f.cc_user("failed follow-up", f.T_D15_00, cwd=CWD),
            f.cc_assistant(tools=[{"id": "failed", "name": "SendMessage", "input": {"to": "worker"}}],
                           ts=f.T_D15_00),
            f.cc_tool_result("failed", ts=f.T_D15_00, error=True),
        ])
        child = base / "root/subagents/agent-worker.jsonl"
        f._w(child, [
            f.cc_assistant(tools=[{"id": "before", "name": "Edit", "input": {"file_path": f"{CWD}/before.py"}}],
                           ts=f.T_BEFORE, is_sidechain=True),
            f.cc_tool_result("before", ts=f.T_BEFORE),
            f.cc_assistant(tools=[{"id": "after", "name": "Edit", "input": {"file_path": f"{CWD}/after.py"}}],
                           ts="2026-11-15T00:45:00+08:00", is_sidechain=True),
            f.cc_tool_result("after", ts="2026-11-15T00:45:00+08:00"),
        ])
        child.with_suffix(".meta.json").write_text('{"toolUseId":"spawn"}')

        _, (_, session, first, resumed, failed) = self.cli("--project", CWD, "--level", "turns", with_time=False)
        self.assertEqual(session["subagentCount"], 1)
        self.assertEqual([turn["filesChanged"] for turn in (first, resumed, failed)], [["before.py"], ["after.py"], []])
        _, (_, session, resumed) = self.cli("--level", "turns")
        self.assertEqual((session["subagentCount"], resumed["filesChanged"]), (1, ["after.py"]))

    def test_claude_message_to_launcher_preserves_its_resume_turn(self):
        base = self.home / ".claude/projects/project"
        f._w(base / "root.jsonl", [
            f.cc_user("start", f.T_D14_08, cwd=CWD),
            f.cc_assistant(tools=[{"id": "spawn-parent", "name": "Agent"}], ts=f.T_D14_08),
            f.cc_user("resume parent", f.T_D14_12, cwd=CWD),
            f.cc_assistant(tools=[{"id": "resumed", "name": "SendMessage", "input": {"to": "parent"}}],
                           ts=f.T_D14_12),
            f.cc_tool_result("resumed", ts=f.T_D14_12),
        ])
        parent = base / "root/subagents/agent-parent.jsonl"
        f._w(parent, [
            f.cc_assistant(tools=[{"id": "spawn-child", "name": "Agent"}], ts=f.T_D14_08),
            f.cc_assistant(tools=[{"id": "edit", "name": "Edit", "input": {"file_path": f"{CWD}/latest.py"}}],
                           ts=f.T_D15_00),
            f.cc_tool_result("edit", ts=f.T_D15_00),
        ])
        parent.with_suffix(".meta.json").write_text('{"toolUseId":"spawn-parent"}')
        child = parent.parent / "agent-child.jsonl"
        f._w(child, [
            f.cc_assistant(tools=[{"id": "report", "name": "SendMessage", "input": {"to": "parent"}}],
                           ts=f.T_D14_23),
            f.cc_tool_result("report", ts=f.T_D14_23),
        ])
        child.with_suffix(".meta.json").write_text('{"toolUseId":"spawn-child","parentAgentId":"parent"}')

        _, (_, session, first, second) = self.cli("--level", "turns")
        self.assertEqual((session["subagentCount"], first["filesChanged"], second["filesChanged"]),
                         (2, [], ["latest.py"]))

    def test_codex_preserves_native_and_legacy_xml_prompts_without_duplicates(self):
        def native_prompt(text, at, turn_id):
            return codex_event("item_completed", at, turn_id=turn_id, item={
                "type": "UserMessage", "id": turn_id + "-item",
                "content": [{"type": "text", "text": text, "text_elements": []}],
            })

        xml = "<request>Review this XML</request>"
        self.codex("prompts", [
            codex_event("task_started", f.T_D14_08, turn_id="paired"),
            f._cri("user", xml, f.T_D14_08, payload_id="response-id"),
            native_prompt(xml, "2026-11-14T08:00:00.010+08:00", "paired"),
            f._cri("assistant", "XML reviewed", f.T_D14_08, phase="final_answer"),
            codex_event("task_started", f.T_D14_12, turn_id="native-only"),
            native_prompt("Native only", f.T_D14_12, "native-only"),
            f._cri("assistant", "Native reply", f.T_D14_12, phase="final_answer"),
            codex_event("task_started", f.T_D14_23, turn_id="legacy"),
            f._cri("user", "<environment_context>injected</environment_context>", f.T_D14_23),
            f._cri("user", "<user_shell_command><command>pwd</command></user_shell_command>", f.T_D14_23),
            f._cri("user", "<ticket>Legacy XML</ticket>", f.T_D14_23),
        ])

        contract, rows = self.cli("--level", "turns")
        self.assertTrue(contract["ok"], contract)
        self.assertEqual([(row["prompt"], row["reply"]) for row in rows if row["type"] == "turn"],
                         [(xml, "XML reviewed"), ("Native only", "Native reply"), ("<ticket>Legacy XML</ticket>", "")])

    def test_codex_reports_native_completed_patches_only(self):
        header = f.codex_meta("patches", f.T_D14_08, CWD)
        header["payload"]["history_mode"] = "paginated"
        f._w(self.home / ".codex/sessions/rollout-patches.jsonl", [
            header,
            codex_event("task_started", f.T_D14_08, turn_id="first"),
            f._cri("user", "edit files", f.T_D14_08),
            *f._exec('tools.apply_patch("*** Add File: rejected.py\\n+x")', f.T_D14_08),
            codex_event("item_completed", f.T_D14_08, turn_id="first", item={
                "type": "FileChange", "id": "failed-patch", "status": "failed",
                "changes": {f"{CWD}/rejected.py": {"type": "add", "content": "x"}},
            }),
            codex_event("item_completed", f.T_D14_08, turn_id="first", item={
                "type": "FileChange", "id": "completed-patch", "status": "completed",
                "changes": {f"{CWD}/old.py": {"type": "update", "unified_diff": "", "move_path": f"{CWD}/new.py"}},
            }),
            codex_event("task_started", f.T_D14_12, turn_id="second"),
            f._cri("user", "pending patch", f.T_D14_12),
            f._exec('tools.apply_patch("*** Add File: pending.py\\n+x")', f.T_D14_12)[0],
        ])

        contract, rows = self.cli("--level", "turns")
        self.assertTrue(contract["ok"], contract)
        turns = [row for row in rows if row["type"] == "turn"]
        self.assertEqual([row["filesChanged"] for row in turns], [["old.py", "new.py"], []])

    def test_codex_keeps_separate_identical_prompts_in_mixed_records(self):
        self.codex("repeat", [
            codex_event("task_started", f.T_D14_08, turn_id="one-task"),
            f._cri("user", "repeat", f.T_D14_08, payload_id="response-id"),
            f._cri("assistant", "first reply", f.T_D14_08, phase="final_answer"),
            codex_event("item_completed", f.T_D14_12, turn_id="one-task", item={
                "type": "UserMessage", "id": "native-id",
                "content": [{"type": "text", "text": "repeat", "text_elements": []}],
            }),
            f._cri("assistant", "second reply", f.T_D14_12, phase="final_answer"),
        ])

        _, rows = self.cli("--level", "turns")
        self.assertEqual([(row["at"], row["reply"]) for row in rows if row["type"] == "turn"],
                         [(f.T_D14_08, "first reply"), (f.T_D14_12, "second reply")])

    def test_codex_applies_patch_fallback_only_to_legacy_rollout_records(self):
        self.codex("mixed", [
            codex_event("task_started", f.T_D14_08, turn_id="legacy"),
            f._cri("user", "legacy edit", f.T_D14_08),
            *f._exec('tools.apply_patch("*** Add File: old.py\\n+x")', f.T_D14_08),
        ])
        header = f.codex_meta("mixed", f.T_D14_12, CWD)
        header["payload"]["history_mode"] = "paginated"
        f._w(self.home / ".codex/archived_sessions/rollout-mixed.jsonl", [
            header,
            codex_event("task_started", f.T_D14_12, turn_id="paginated"),
            f._cri("user", "pending edit", f.T_D14_12),
            f._exec('tools.apply_patch("*** Add File: pending.py\\n+x")', f.T_D14_12)[0],
        ])

        _, rows = self.cli("--level", "turns")
        self.assertEqual([row["filesChanged"] for row in rows if row["type"] == "turn"], [["old.py"], []])
