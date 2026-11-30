"""Synthetic AIPro transcripts exercised through the CLI."""

import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import fixtures as f
from test_session_digest import run


class TestAIProSessions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.home / ".aipro"
        self.cwd = self.home / "example-project"

    def query(self, *args):
        stdout, stderr, code = run(list(args), home=self.home)
        self.assertEqual((code, stderr), (0, ""))
        result = json.loads(stdout)
        rows = []
        if result["ok"]:
            rows = [json.loads(line) for line in Path(result["data"]["path"]).read_text().splitlines()]
        return result, rows

    def write_session(self, sid, *events):
        transcript = self.source / "transcripts" / f"{sid}.jsonl"
        f._w(transcript, [
            {"type": "session_start", "timestamp": f.T_BEFORE, "cwd": str(self.cwd), "session_id": sid},
            *events,
        ])
        metadata = self.source / "storage/session/bucket" / f"{sid}.json"
        f._w(metadata, [{"id": sid, "title": "AIPro title", "directory": str(self.cwd)}])
        return transcript

    def test_project_or_time_queries_return_user_turns_and_allow_drilldown(self):
        self.write_session("older", {"type": "user_message", "message_id": "old", "text": "project history",
                                     "timestamp": f.T_BEFORE})
        self.write_session("today", {"type": "user_message", "message_id": "current", "text": "today",
                                     "timestamp": f.T_D14_08})
        dated, rows = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "prompts")
        self.assertTrue(dated["ok"], dated)
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"], ["today"])
        combined, rows = self.query("--project", "example-project", "--since", f.SINCE, "--until", f.UNTIL,
                                    "--level", "prompts")
        self.assertTrue(combined["ok"], combined)
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"], ["project history", "today"])
        drill, rows = self.query("--project", str(self.cwd), "--session", "aipro:older")
        self.assertTrue(drill["ok"], drill)
        self.assertEqual([(row["agent"], row["id"], row["title"]) for row in rows[1:]],
                         [("aipro", "older", "AIPro title")])

    def test_project_drilldown_resolves_other_sessions_from_index_without_reading_them(self):
        self.write_session("requested", {"type": "user_message", "message_id": "one", "text": "selected",
                                         "timestamp": f.T_D14_08})
        other = self.write_session("other")
        with other.open("a", encoding="utf-8") as stream:
            stream.write("invalid transcript row\n")
        result, (_, session) = self.query("--project", str(self.cwd), "--session", "aipro:requested")
        self.assertEqual(session["id"], "requested")
        source = result["data"]["sources"]["aipro"]
        self.assertEqual((source["files"], source["skippedLines"]), (1, 0))

    def test_named_project_ambiguity_requires_a_readable_transcript(self):
        self.write_session("requested", {"type": "user_message", "message_id": "one", "text": "selected",
                                         "timestamp": f.T_D14_08})
        project = self.cwd.name
        self.cwd = self.home / "elsewhere" / project
        other = self.write_session("other")
        args = "--project", project, "--session", "aipro:requested"
        ambiguous, _ = self.query(*args)
        self.assertIn("multiple project directories", json.dumps(ambiguous))

        other.write_text("invalid transcript row\n", encoding="utf-8")
        resolved, rows = self.query(*args)
        self.assertTrue(resolved["ok"], resolved)
        _, session = rows
        self.assertEqual(session["id"], "requested")

    def test_linked_project_is_not_renamed_by_an_empty_transcript(self):
        main = self.home / "main-checkout"
        git_dir = f.make_git_repo(main)
        external_git = self.home / "git-data"
        git_dir.rename(external_git)
        git_dir.write_text(f"gitdir: {external_git}\n", encoding="utf-8")
        self.cwd = f.make_git_worktree(main, self.home / "topic")
        self.write_session("linked", {"type": "user_message", "message_id": "one", "text": "selected",
                                      "timestamp": f.T_D14_08})
        linked = self.cwd
        self.cwd = main
        self.write_session("other").write_text("", encoding="utf-8")

        result, (_, session) = self.query("--project", str(linked), "--session", "aipro:linked")
        self.assertEqual(result["data"]["projectPath"], str(linked))
        self.assertEqual(session["project"], linked.name)

    def test_child_activity_folds_into_the_dispatching_turn_across_midnight(self):
        self.write_session("parent",
                           {"type": "user_message", "message_id": "first", "text": "older", "timestamp": f.T_BEFORE},
                           {"type": "user_message", "message_id": "second", "text": "request", "timestamp": f.T_D14_23},
                           {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "dispatch", "timestamp": f.T_D14_23},
                           {"type": "assistant_text", "text": "final answer", "timestamp": f.T_D15_00})
        f._w(self.source / "sessions/parent.jsonl", [
            {"type": "agent-run.put", "run": {"id": "child-task", "parentCallId": "dispatch",
                                             "agent": "explorer", "depth": 1,
                                             "time": {"created": int(datetime.fromisoformat(f.T_D14_23).timestamp() * 1000)}}},
            {"type": "agent-run.put", "run": {"id": "child-task", "parentCallId": "dispatch", "status": "completed"}},
        ])
        f._w(self.source / "transcripts/parent/agents/child-task.jsonl", [
            {"type": "task_start", "task_id": "child-task", "timestamp": f.T_D15_00},
            {"type": "user_message", "message_id": "child-prompt", "text": "internal", "timestamp": f.T_D15_00},
            {"type": "tool_use", "tool_name": "Write", "tool_use_id": "write", "input": {"path": "ok.py"},
             "timestamp": f.T_D15_00},
            {"type": "tool_result", "tool_use_id": "write", "success": True, "timestamp": f.T_D15_00},
            {"type": "tool_use", "tool_name": "Edit", "tool_use_id": "edit", "input": {"path": "bad.py"},
             "timestamp": f.T_D15_00},
            {"type": "tool_result", "tool_use_id": "edit", "success": False, "timestamp": f.T_D15_00},
            {"type": "task_complete", "task_id": "child-task", "status": "completed", "timestamp": "2026-11-15T00:31:00+08:00",
             "output_preview": "password=synthetic-secret " + "x" * 600},
            {"type": "task_complete", "task_id": "child-task", "status": "error", "timestamp": f.T_D15_00,
             "output_preview": "stale result"},
            {"type": "task_start", "task_id": "child-task", "timestamp": "2026-11-15T00:30:30+08:00",
             "description": "inspect source"},
        ])
        result, rows = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "turns")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["sources"]["aipro"]["files"], 2)
        _, session, turn = rows
        self.assertEqual((session["subagentCount"], session["turnCount"]), (1, 1))
        self.assertEqual((turn["prompt"], turn["reply"]), ("request", "final answer"))
        self.assertEqual(turn["tools"], {"Agent": 1, "Write": 1, "Edit": 1})
        self.assertEqual(turn["filesChanged"], ["ok.py"])
        child, = turn["subagents"]
        self.assertEqual((child["taskId"], child["agent"], child["parentCallId"]),
                         ("child-task", "explorer", "dispatch"))
        self.assertEqual((child["status"], child["durationMs"], child["transcriptAvailable"]), ("completed", 60000, True))
        self.assertEqual(child["startedAt"], f.T_D15_00)
        self.assertEqual((child["description"], child["filesChanged"], child["tools"]),
                         ("inspect source", ["ok.py"], {"Write": 1, "Edit": 1}))
        self.assertTrue(child["outputPreview"].startswith("[REDACTED:password]"))
        self.assertIn("…[+", child["outputPreview"])

    def test_dispatched_subagent_is_visible_before_its_transcript_exists(self):
        self.write_session("parent",
                           {"type": "user_message", "message_id": "prompt", "text": "start", "timestamp": f.T_D14_08},
                           {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "dispatch", "timestamp": f.T_D14_08})
        started_ms = int(datetime.fromisoformat(f.T_D14_08).timestamp() * 1000)
        f._w(self.source / "sessions/parent.jsonl", [
            {"type": "agent-run.put", "run": {"id": "running-task", "parentCallId": "dispatch", "status": "running",
                                             "time": {"created": started_ms}}},
        ])
        result, rows = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "turns")
        self.assertTrue(result["ok"], result)
        _, session, turn = rows
        self.assertEqual(session["subagentCount"], 1)
        child, = turn["subagents"]
        self.assertEqual((child["taskId"], child["status"], child["transcriptAvailable"], child["startedAt"]),
                         ("running-task", "running", False, f.T_D14_08))
        self.assertIsNone(child["endedAt"])

    def test_nested_subagent_keeps_its_root_turn_across_the_time_boundary(self):
        self.write_session("parent",
                           {"type": "user_message", "message_id": "prompt", "text": "start", "timestamp": f.T_D14_23},
                           {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "dispatch", "timestamp": f.T_D14_23})
        f._w(self.source / "sessions/parent.jsonl", [
            {"type": "agent-run.put", "run": {"id": "outer", "parentCallId": "dispatch", "depth": 1}},
        ])
        f._w(self.source / "sessions/parent/agents/hash/file.jsonl", [
            {"type": "agent-run.put", "run": {"id": "inner", "parentCallId": "nested-call", "depth": 2}},
        ])
        f._w(self.source / "transcripts/parent/agents/outer.jsonl", [
            {"type": "task_start", "task_id": "outer", "timestamp": f.T_D15_00},
            {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "nested-call", "timestamp": f.T_D15_00},
        ])
        f._w(self.source / "transcripts/parent/agents/inner.jsonl", [
            {"type": "task_start", "task_id": "inner", "timestamp": f.T_D15_00},
            {"type": "tool_use", "tool_name": "Read", "tool_use_id": "read", "timestamp": f.T_D15_00},
        ])
        _, (_, session, turn) = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "turns")
        by_id = {child["taskId"]: child for child in turn["subagents"]}
        self.assertEqual(session["subagentCount"], 2)
        self.assertEqual((by_id["inner"]["parentTaskId"], by_id["inner"]["depth"]), ("outer", 2))
        self.assertEqual(turn["tools"], {"Agent": 2, "Read": 1})
        _, rows = self.query("--since", f.UNTIL, "--until", "2026-11-16", "--level", "turns")
        self.assertEqual(len(rows), 1)

    def test_session_status_distinguishes_error_from_unknown(self):
        for sid in ("failed", "unknown"):
            events = [{"type": "user_message", "message_id": sid, "text": sid, "timestamp": f.T_D14_08}]
            if sid == "failed":
                events.append({"type": "session_end", "reason": "error", "timestamp": f.T_D14_12})
            self.write_session(sid, *events)
        _, rows = self.query("--since", f.SINCE, "--until", f.UNTIL)
        states = {r["id"]: (r["status"], r["endedAt"], r["lastEventAt"]) for r in rows[1:]}
        self.assertEqual(states, {"failed": ("error", f.T_D14_12, f.T_D14_12),
                                  "unknown": ("unknown", None, f.T_D14_08)})

    def test_session_lifecycle_ignores_stale_and_invalid_events(self):
        self.write_session("parent",
                           {"type": "user_message", "message_id": "prompt", "text": "start", "timestamp": f.T_D14_08},
                           {"type": "session_end", "reason": "completed", "timestamp": f.T_D14_12},
                           {"type": "session_end", "reason": "error", "timestamp": f.T_D14_08},
                           {"type": "user_message", "message_id": "prompt", "text": "start", "timestamp": f.T_D14_08},
                           {"type": "session_end", "reason": "error", "timestamp": "invalid"})
        result, (_, session) = self.query("--since", f.SINCE, "--until", f.UNTIL)
        self.assertEqual((session["status"], session["endedAt"], session["lastEventAt"]),
                         ("completed", f.T_D14_12, f.T_D14_12))
        self.assertEqual(result["data"]["sources"]["aipro"]["skippedLines"], 1)

    def test_parent_transcript_preserves_nested_task_with_no_separate_file(self):
        self.write_session("parent",
                           {"type": "user_message", "message_id": "prompt", "text": "start", "timestamp": f.T_D14_08},
                           {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "dispatch", "timestamp": f.T_D14_08})
        f._w(self.source / "sessions/parent.jsonl", [
            {"type": "agent-run.put", "run": {"id": "outer", "parentCallId": "dispatch"}},
            {"type": "agent-run.put", "run": {"id": "inner", "parentCallId": "nested", "status": "running"}},
        ])
        f._w(self.source / "transcripts/parent/agents/outer.jsonl", [
            {"type": "task_start", "task_id": "outer", "timestamp": f.T_D14_08},
            {"type": "tool_use", "tool_name": "Agent", "tool_use_id": "nested", "timestamp": f.T_D14_08},
            {"type": "task_start", "task_id": "inner", "timestamp": f.T_D14_08},
            {"type": "task_complete", "task_id": "inner", "timestamp": f.T_D14_12,
             "status": "completed", "output_preview": "nested result"},
        ])
        _, (_, session, turn) = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "turns")
        self.assertEqual(session["subagentCount"], 2)
        child = next(run for run in turn["subagents"] if run["taskId"] == "inner")
        self.assertEqual((child["parentTaskId"], child["status"], child["outputPreview"], child["transcriptAvailable"]),
                         ("outer", "completed", "nested result", False))

    def test_project_keeps_unassigned_task_with_unknown_start(self):
        self.write_session("state-only")
        f._w(self.source / "sessions/state-only.jsonl", [
            {"type": "agent-run.put", "run": {"id": "queued", "status": "queued"}},
        ])
        _, rows = self.query("--project", str(self.cwd), "--level", "turns")
        self.assertEqual(len(rows), 2)
        session = rows[1]
        child, = session["unassignedActivity"]["subagents"]
        self.assertEqual((session["turnCount"], session["subagentCount"], child["status"], child["startedAt"]),
                         (0, 1, "queued", None))
        _, dated = self.query("--since", "2026-11-01", "--until", f.UNTIL)
        self.assertEqual(len(dated), 1)

    def test_windows_session_directory_supports_project_and_file_matching(self):
        self.cwd = r"C:\Synthetic\WindowsRepo"
        self.write_session("windows",
                           {"type": "user_message", "message_id": "prompt", "text": "request",
                            "timestamp": f.T_D14_08},
                           {"type": "tool_use", "tool_name": "Edit", "tool_use_id": "edit",
                            "input": {"path": r"C:\Synthetic\WindowsRepo\src\index.py"}, "timestamp": f.T_D14_08},
                           {"type": "tool_result", "tool_use_id": "edit", "success": True, "timestamp": f.T_D14_08})
        for project in (self.cwd.lower(), "WindowsRepo"):
            with self.subTest(project=project):
                result, rows = self.query("--project", project, "--level", "turns")
                self.assertTrue(result["ok"], result)
                self.assertEqual(rows[1]["project"], "WindowsRepo")
                self.assertEqual(rows[2]["filesChanged"], [r"src\index.py"])

    def test_output_protects_aipro_storage(self):
        source = self.write_session("aipro-source")
        original = source.read_bytes()
        result, _ = self.query("--since", f.SINCE, "--until", f.UNTIL, "--out", str(source))
        self.assertFalse(result["ok"], result)
        self.assertIn("outside session storage", result["error"]["message"])
        self.assertEqual(source.read_bytes(), original)

    def test_unmapped_child_keeps_session_activity_and_skips_bad_records(self):
        self.write_session("parent", {"type": "user_message", "message_id": "old", "text": "older",
                                     "timestamp": f.T_BEFORE})
        f._w(self.source / "transcripts/parent/agents/child.jsonl", [
            {"type": "task_start", "task_id": "child", "timestamp": f.T_D14_08},
            {"type": "tool_use", "tool_name": "Write", "tool_use_id": "broken", "input": None,
             "timestamp": f.T_D14_08},
            {"type": "tool_use", "tool_name": "Write", "tool_use_id": "write", "input": {"path": "ok.py"},
             "timestamp": f.T_D14_08},
            {"type": "tool_result", "tool_use_id": "write", "success": True, "timestamp": f.T_D14_08},
        ])
        result, rows = self.query("--since", f.SINCE, "--until", f.UNTIL, "--level", "turns")
        self.assertTrue(result["ok"], result)
        source = result["data"]["sources"]["aipro"]
        self.assertEqual((source["status"], source["skippedLines"]), ("ok", 1))
        _, session = rows
        self.assertEqual((session["turnCount"], session["subagentCount"]), (0, 1))
        self.assertEqual(session["unassignedActivity"]["filesChanged"], ["ok.py"])
        self.assertEqual(session["unassignedActivity"]["tools"], {"Write": 1})
        self.assertEqual(session["unassignedActivity"]["subagents"][0]["taskId"], "child")
