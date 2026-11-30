"""
Unit tests for session_digest.py.
Run: python3 -m unittest discover skills/session-digest/tests
"""
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path

from fixtures import fixture_env

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "session_digest.py"
PROJ_CWD = "/workspace/myproject"


def run(args: list, home: Path | None = None, timeout=30, **env_overrides):
    """Run session_digest.py and return (stdout, stderr, returncode)."""
    with (nullcontext(home) if home is not None else tempfile.TemporaryDirectory()) as test_home:
        env = fixture_env(HOME=str(test_home), TMPDIR=str(test_home), TZ="Asia/Shanghai", **env_overrides)
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT)] + args,
            capture_output=True, text=True, timeout=timeout, env=env,
        )
    return result.stdout.strip(), result.stderr.strip(), result.returncode


def contract(stdout: str) -> dict:
    """Parse stdout as a single Result Contract JSON line."""
    return json.loads(stdout)


class TestArgErrors(unittest.TestCase):
    """Parameter validation must return ok:false."""

    def test_missing_since(self):
        out, _, rc = run(["--until", "2026-11-15"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])

    def test_missing_until(self):
        out, _, rc = run(["--since", "2026-11-14"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])

    def test_since_eq_until(self):
        out, _, rc = run(["--since", "2026-11-14", "--until", "2026-11-14"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])
        self.assertIn("nextStep", c["error"])

    def test_since_gt_until(self):
        out, _, rc = run(["--since", "2026-11-15", "--until", "2026-11-14"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])

    def test_bad_iso(self):
        out, _, rc = run(["--since", "not-a-date", "--until", "2026-11-15"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])

    def test_bad_level(self):
        out, _, rc = run(["--since", "2026-11-14", "--until", "2026-11-15",
                          "--level", "summary"])
        self.assertEqual(rc, 0)
        c = contract(out)
        self.assertFalse(c["ok"])

    def test_date_only_accepted(self):
        """Date-only since/until must parse without error (no time component required)."""
        with tempfile.TemporaryDirectory() as td:
            out, _, rc = run(["--since", "2026-11-14", "--until", "2026-11-15"], home=Path(td))
        c = contract(out)
        self.assertTrue(c["ok"])

    def test_datetime_with_tz_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            out, _, rc = run(
                ["--since", "2026-11-14T00:00:00+08:00", "--until", "2026-11-15T00:00:00+08:00"],
                home=Path(td),
            )
        c = contract(out)
        self.assertTrue(c["ok"])

    def test_datetime_no_tz_accepted(self):
        """No-timezone datetime falls back to system timezone without error."""
        with tempfile.TemporaryDirectory() as td:
            out, _, rc = run(
                ["--since", "2026-11-14T00:00:00", "--until", "2026-11-15T00:00:00"],
                home=Path(td),
            )
        c = contract(out)
        self.assertTrue(c["ok"])

    def test_no_sources_absent(self):
        """Empty HOME → all sources absent but ok:true."""
        with tempfile.TemporaryDirectory() as td:
            out, _, rc = run(["--since", "2026-11-14", "--until", "2026-11-15"],
                             home=Path(td))
        c = contract(out)
        self.assertTrue(c["ok"])
        for src in ("claude-code", "codex", "omp", "aipro"):
            self.assertEqual(c["data"]["sources"][src]["status"], "absent")


class TestResultContract(unittest.TestCase):
    """Shape of the Result Contract JSON on stdout."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.home = Path(self.td)

    def tearDown(self):
        import shutil; shutil.rmtree(self.td, ignore_errors=True)

    def _run(self, extra=None):
        args = ["--since", "2026-11-14", "--until", "2026-11-15"] + (extra or [])
        out, err, rc = run(args, home=self.home)
        return out, err, rc

    def test_stdout_single_line(self):
        out, _, _ = self._run()
        self.assertEqual(len(out.splitlines()), 1)

    def test_contract_schema_version(self):
        out, _, _ = self._run()
        c = contract(out)
        self.assertEqual(c["data"]["schemaVersion"], 1)

    def test_contract_level_default_index(self):
        out, _, _ = self._run()
        c = contract(out)
        self.assertEqual(c["data"]["level"], "index")

    def test_contract_has_counts(self):
        out, _, _ = self._run()
        c = contract(out)
        self.assertIn("sessions", c["data"]["counts"])
        self.assertIn("turns", c["data"]["counts"])
        self.assertIn("redactions", c["data"]["counts"])

    def test_contract_path_is_file(self):
        out, _, _ = self._run()
        c = contract(out)
        self.assertTrue(Path(c["data"]["path"]).is_file())

    def test_no_extra_stdout(self):
        """stdout must contain exactly one JSON object — no debug prints."""
        out, _, _ = self._run()
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1)
        json.loads(lines[0])  # must be valid JSON


class TestJSONLMeta(unittest.TestCase):
    """First line of the JSONL output is a meta record."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.home = Path(self.td)

    def tearDown(self):
        import shutil; shutil.rmtree(self.td, ignore_errors=True)

    def _jsonl(self, extra=None):
        args = ["--since", "2026-11-14", "--until", "2026-11-15"] + (extra or [])
        out, _, _ = run(args, home=self.home)
        c = contract(out)
        path = Path(c["data"]["path"])
        return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]

    def test_first_line_type_meta(self):
        rows = self._jsonl()
        self.assertEqual(rows[0]["type"], "meta")

    def test_meta_has_no_path_key(self):
        rows = self._jsonl()
        self.assertNotIn("path", rows[0])

    def test_meta_has_schema_version(self):
        rows = self._jsonl()
        self.assertEqual(rows[0]["schemaVersion"], 1)


class _BaseFixture(unittest.TestCase):
    """Set up a fake HOME with synthetic fixtures."""

    def setUp(self):
        sys.path.insert(0, str(Path(__file__).parent))
        from fixtures import (
            write_cc_sessions, write_codex_sessions, write_omp_sessions, make_git_repo,
        )
        self.td  = tempfile.mkdtemp()
        self.home = Path(self.td)
        self.cwd = str(self.home / "workspace" / "myproject")
        make_git_repo(Path(self.cwd))
        write_cc_sessions(self.home, self.cwd)
        write_codex_sessions(self.home, self.cwd)
        write_omp_sessions(self.home, self.cwd)

    def tearDown(self):
        import shutil; shutil.rmtree(self.td, ignore_errors=True)

    def _run(self, extra=None, level="index"):
        args = ["--since", "2026-11-14", "--until", "2026-11-15",
                "--level", level] + (extra or [])
        out, err, rc = run(args, home=self.home)
        c = contract(out)
        path = Path(c["data"]["path"])
        rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        sessions = [r for r in rows if r.get("type") == "session"]
        turns    = [r for r in rows if r.get("type") == "turn"]
        return c, sessions, turns, err

    def _session(self, sessions, agent, sid=None, partial=None):
        for s in sessions:
            if s["agent"] != agent: continue
            if sid and s["id"] != sid: continue
            if partial and partial not in s["id"]: continue
            return s
        return None


class TestCCFiltering(_BaseFixture):

    def test_oor_session_absent(self):
        _, sessions, _, _ = self._run()
        # sess-bbb has no in-range turns — must not appear
        ids = [s["id"] for s in sessions if s["agent"] == "claude-code"]
        self.assertNotIn("sess-bbb", ids)

    def test_in_range_session_present(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "claude-code"]
        self.assertIn("sess-aaa", ids)

    def test_midnight_session_present(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "claude-code"]
        self.assertIn("sess-ccc", ids)

    def test_midnight_turn_attributed_to_14(self):
        """Prompt at 23:50 on 11-14 belongs to 11-14, so it's in range."""
        _, sessions, _, _ = self._run()
        s = self._session(sessions, "claude-code", sid="sess-ccc")
        self.assertIsNotNone(s)
        self.assertGreater(s["turnCount"], 0)

    def test_subagent_not_separate_session(self):
        _, sessions, _, _ = self._run()
        # subagent session file must not appear as its own session
        ids = [s["id"] for s in sessions if s["agent"] == "claude-code"]
        self.assertFalse(any("agent-sub1" in i for i in ids))


class TestCCDenoising(_BaseFixture):

    def test_meta_records_excluded_from_turns(self):
        """isMeta prompts never appear in turn prompts."""
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertFalse(any("system-reminder" in txt for txt in texts))
        self.assertFalse(any("injected" in txt for txt in texts))

    def test_task_notification_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertFalse(any("task-notification" in txt for txt in texts))

    def test_local_command_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertFalse(any("local-command-stdout" in txt for txt in texts))

    def test_bash_input_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertFalse(any("bash-input" in txt for txt in texts))

    def test_ask_user_question_result_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertFalse(any("my answer to agent question" in txt for txt in texts))

    def test_real_prompts_included(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertTrue(any("first real prompt" in txt for txt in texts))

    def test_slash_command_converted(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertTrue(any(txt.startswith("/atomic-commit") for txt in texts))


class TestCCSubagent(_BaseFixture):

    def test_subagent_fileschanged_folded_into_parent(self):
        c, sessions, turns, _ = self._run(level="turns")
        s = self._session(sessions, "claude-code", sid="sess-aaa")
        self.assertIsNotNone(s)
        all_files = s.get("filesChanged", []) + [
            f for t in turns if t.get("sessionId") == "sess-aaa"
            for f in t.get("filesChanged", [])
        ]
        self.assertTrue(any("sub.py" in f for f in all_files))

    def test_subagent_count(self):
        _, sessions, _, _ = self._run()
        s = self._session(sessions, "claude-code", sid="sess-aaa")
        self.assertIsNotNone(s)
        self.assertGreaterEqual(s.get("subagentCount", 0), 1)


class TestCCFilesChanged(_BaseFixture):

    def test_edit_captured(self):
        _, sessions, turns, _ = self._run(level="turns")
        s = self._session(sessions, "claude-code", sid="sess-aaa")
        all_files = s.get("filesChanged", []) + [
            f for t in turns if t.get("sessionId") == "sess-aaa"
            for f in t.get("filesChanged", [])
        ]
        # file is under cwd → must be relative
        self.assertTrue(any("src/main.py" in f and not f.startswith("/") for f in all_files))

    def test_write_captured(self):
        _, sessions, turns, _ = self._run(level="turns")
        s = self._session(sessions, "claude-code", sid="sess-aaa")
        all_files = s.get("filesChanged", []) + [
            f for t in turns if t.get("sessionId") == "sess-aaa"
            for f in t.get("filesChanged", [])
        ]
        self.assertTrue(any("src/util.py" in f for f in all_files))

    def test_skills_captured(self):
        _, sessions, _, _ = self._run()
        s = self._session(sessions, "claude-code", sid="sess-aaa")
        self.assertIn("atomic-commit", s.get("skills", []))


class TestRedaction(_BaseFixture):

    def test_sk_redacted(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        # the sk- token must not survive
        self.assertFalse(any("sk-" in txt for txt in texts))
        self.assertTrue(any("[REDACTED:" in txt for txt in texts))

    def test_sk_no_redact_flag(self):
        c, _, turns, _ = self._run(extra=["--no-redact"], level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "claude-code"]
        self.assertTrue(any("sk-" in txt for txt in texts))

    def test_redaction_count_increments(self):
        index, _, _, _ = self._run()
        prompts, _, _, _ = self._run(level="prompts")
        self.assertEqual(index["data"]["counts"]["redactions"], 0)
        self.assertEqual(prompts["data"]["counts"]["redactions"], 1)


class TestTruncation(_BaseFixture):

    def test_first_prompt_max_200(self):
        _, sessions, _, _ = self._run()
        for s in sessions:
            fp = s.get("firstPrompt", "")
            # strip truncation marker
            self.assertLessEqual(len(fp.rstrip()), 200 + len("…[+99999]"))

    def test_reply_max_1000(self):
        _, sessions, turns, _ = self._run(level="turns")
        for t in turns:
            rp = t.get("reply", "")
            self.assertLessEqual(len(rp), 1000 + len("…[+99999]"))

    def test_truncation_marker_format(self):
        _, sessions, turns, _ = self._run(level="turns")
        for t in turns:
            rp = t.get("reply", "")
            if "…[+" in rp:
                import re
                self.assertRegex(rp, r'…\[\+\d+\]$')

    def test_levels_inclusive(self):
        """turns level output must include all sessions that prompts level has."""
        _, sess_p, _, _ = self._run(level="prompts")
        _, sess_t, _, _ = self._run(level="turns")
        ids_p = {(s["agent"], s["id"]) for s in sess_p}
        ids_t = {(s["agent"], s["id"]) for s in sess_t}
        self.assertTrue(ids_p.issubset(ids_t))


class TestCodexFiltering(_BaseFixture):

    def test_subagent_session_absent(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "codex"]
        SID_C = "01ab0000-0000-7000-8000-000000000002"
        self.assertNotIn(SID_C, ids)

    def test_main_session_present(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "codex"]
        SID_B = "01ab0000-0000-7000-8000-000000000001"
        self.assertIn(SID_B, ids)

    def test_archived_session_present(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "codex"]
        SID_D = "01ab0000-0000-7000-8000-000000000003"
        self.assertIn(SID_D, ids)

    def test_oor_session_absent(self):
        _, sessions, _, _ = self._run()
        ids = [s["id"] for s in sessions if s["agent"] == "codex"]
        SID_E = "01ab0000-0000-7000-8000-000000000004"
        self.assertNotIn(SID_E, ids)

    def test_zst_file_read(self):
        """The compressed child contributes its changes to the parent."""
        c, sessions, _, _ = self._run()
        parent = self._session(sessions, "codex", sid="01ab0000-0000-7000-8000-000000000001")
        self.assertIsNotNone(parent)
        self.assertEqual(parent["subagentCount"], 1)
        self.assertIn("src/sub.py", parent["filesChanged"])
        self.assertEqual(c["data"]["sources"]["codex"]["errors"], [])

    def test_title_from_index(self):
        _, sessions, _, _ = self._run()
        SID_B = "01ab0000-0000-7000-8000-000000000001"
        s = self._session(sessions, "codex", sid=SID_B)
        self.assertEqual(s["title"], "Main session")

    def test_branch_from_session_meta(self):
        _, sessions, _, _ = self._run()
        SID_B = "01ab0000-0000-7000-8000-000000000001"
        s = self._session(sessions, "codex", sid=SID_B)
        self.assertEqual(s["branch"], "main")


class TestCodexDenoising(_BaseFixture):

    def test_environment_context_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "codex"]
        self.assertFalse(any("environment_context" in txt for txt in texts))

    def test_agents_md_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "codex"]
        self.assertFalse(any("AGENTS.md instructions" in txt for txt in texts))

    def test_skill_injection_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "codex"]
        self.assertFalse(any("<skill>" in txt for txt in texts))

    def test_question_reply_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "codex"]
        self.assertFalse(any("send_user_message_question_reply" in txt for txt in texts))

    def test_real_prompt_included(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "codex"]
        self.assertTrue(any("first codex prompt" in txt for txt in texts))

    def test_fileschanged_from_apply_patch(self):
        _, sessions, turns, _ = self._run(level="turns")
        SID_B = "01ab0000-0000-7000-8000-000000000001"
        s = self._session(sessions, "codex", sid=SID_B)
        all_files = s.get("filesChanged", []) + [
            f for t in turns if t.get("sessionId") == SID_B
            for f in t.get("filesChanged", [])
        ]
        self.assertTrue(any("src/main.py" in f for f in all_files))

    def test_commit_captured(self):
        _, sessions, turns, _ = self._run(level="turns")
        SID_B = "01ab0000-0000-7000-8000-000000000001"
        all_commits = [
            cm for t in turns if t.get("sessionId") == SID_B
            for cm in t.get("commits", [])
        ]
        self.assertTrue(len(all_commits) > 0)


class TestOmpFiltering(_BaseFixture):

    def test_omp_session_present(self):
        _, sessions, _, _ = self._run()
        agents = [s["agent"] for s in sessions]
        self.assertIn("omp", agents)

    def test_abandoned_branch_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "omp"]
        self.assertFalse(any("abandoned branch msg" in txt for txt in texts))

    def test_main_branch_prompts_included(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "omp"]
        self.assertTrue(any("first omp prompt" in txt for txt in texts))
        self.assertTrue(any("second omp prompt" in txt for txt in texts))

    def test_custom_entries_excluded(self):
        _, _, turns, _ = self._run(level="prompts")
        texts = [t["prompt"] for t in turns if t.get("agent") == "omp"]
        self.assertFalse(any("date-cwd-reminder" in txt for txt in texts))

    def test_recap_from_sqlite(self):
        _, sessions, _, _ = self._run()
        s = next((x for x in sessions if x["agent"] == "omp"), None)
        self.assertIsNotNone(s)
        self.assertEqual(s.get("recap"), "summary of omp session")

    def test_omp_branch_null(self):
        """omp has no branch info in session files → null."""
        _, sessions, _, _ = self._run()
        s = next((x for x in sessions if x["agent"] == "omp"), None)
        self.assertIsNone(s.get("branch"))

    def test_omp_fileschanged(self):
        _, sessions, turns, _ = self._run(level="turns")
        s = next((x for x in sessions if x["agent"] == "omp"), None)
        self.assertIsNotNone(s)
        all_files = s.get("filesChanged", []) + [
            f for t in turns if t.get("agent") == "omp"
            for f in t.get("filesChanged", [])
        ]
        self.assertTrue(any("omp_file.py" in f for f in all_files))


class TestProjectName(_BaseFixture):

    def test_project_name_is_git_root_basename(self):
        _, sessions, _, _ = self._run()
        matching = [s for s in sessions if s["cwd"] == self.cwd]
        self.assertTrue(matching)
        self.assertEqual({s["project"] for s in matching}, {"myproject"})

    def test_project_fallback_no_git(self):
        from fixtures import write_cc_sessions
        # Write an extra CC session in a cwd that has no git repo
        no_git_cwd = "/workspace/nogit"
        write_cc_sessions(self.home, no_git_cwd)
        _, sessions, _, _ = self._run()
        matching = [s for s in sessions if s["cwd"] == no_git_cwd]
        self.assertTrue(matching)
        self.assertEqual({s["project"] for s in matching}, {"nogit"})

    def test_worktree_project_name(self):
        from fixtures import make_git_repo, make_git_worktree, write_cc_sessions
        main = self.home / "workspace" / "myproject"
        wt   = self.home / "workspace" / "myproject-wt"
        make_git_worktree(main, wt)
        self.assertTrue((wt / ".git").is_file())
        wt_cwd = str(wt)
        write_cc_sessions(self.home, wt_cwd)
        _, sessions, _, _ = self._run()
        matching = [s for s in sessions if s["cwd"] == wt_cwd]
        self.assertTrue(matching)
        self.assertEqual({s["project"] for s in matching}, {"myproject"})


class TestPartialFailure(_BaseFixture):

    def test_bad_jsonl_line_skipped(self):
        """Corrupt line → skippedLines increments; ok stays true."""
        sess = self.home / ".claude" / "projects" / self.cwd.lstrip("/").replace("/", "-") / "sess-bad.jsonl"
        sess.write_text('not json\n{"type":"ai-title","aiTitle":"bad","timestamp":"2026-11-14T08:00:00+08:00","sessionId":"s"}\n{"type":"user","timestamp":"2026-11-14T08:01:00+08:00","uuid":"u1","message":{"role":"user","content":"bad sess prompt"},"isMeta":false,"isSidechain":false,"gitBranch":"main","entrypoint":"cli"}\n')
        c, _, _, _ = self._run()
        self.assertTrue(c["ok"])
        self.assertGreater(c["data"]["sources"]["claude-code"]["skippedLines"], 0)

    def test_absent_source_ok(self):
        """Removing omp dir → status absent, ok:true."""
        import shutil
        shutil.rmtree(self.home / ".omp", ignore_errors=True)
        c, _, _, _ = self._run()
        self.assertTrue(c["ok"])
        self.assertEqual(c["data"]["sources"]["omp"]["status"], "absent")

    def test_unreadable_file_logged(self):
        """Unreadable file → errors list non-empty, ok:true."""
        bad = self.home / ".claude" / "projects" / self.cwd.lstrip("/").replace("/", "-") / "sess-unreadable.jsonl"
        bad.write_text("")
        bad.chmod(0o000)
        c, _, _, _ = self._run()
        bad.chmod(0o644)
        self.assertTrue(c["ok"])
        self.assertEqual(c["data"]["sources"]["claude-code"]["status"], "error")
        self.assertIn(str(bad), c["data"]["sources"]["claude-code"]["errors"])


class TestSorting(_BaseFixture):

    def test_sessions_sorted_by_first_in_range_turn(self):
        _, sessions, _, _ = self._run()
        timestamps = []
        for s in sessions:
            timestamps.append(s.get("activeFrom", s.get("startedAt", "")))
        self.assertEqual(timestamps, sorted(timestamps))


class TestTimestampFormat(_BaseFixture):

    def test_timestamps_have_offset(self):
        _, sessions, _, _ = self._run()
        import re
        for s in sessions:
            for field in ("startedAt", "activeFrom", "activeTo"):
                v = s.get(field)
                if v:
                    self.assertRegex(v, r'\+\d{2}:\d{2}$|Z$',
                                     msg=f"{field}={v} missing offset")


class TestDrillDown(_BaseFixture):

    def test_session_filter_limits_output(self):
        c, sessions, _, _ = self._run(extra=["--session", "claude-code:sess-aaa"])
        ids = [(s["agent"], s["id"]) for s in sessions]
        self.assertEqual(ids, [("claude-code", "sess-aaa")])

    def test_session_filter_unknown_id_empty(self):
        c, sessions, _, _ = self._run(extra=["--session", "claude-code:no-such"])
        self.assertEqual(sessions, [])
        self.assertTrue(c["ok"])


class TestOutParam(_BaseFixture):

    def test_custom_out_path(self):
        out_path = str(self.home / "my-output.jsonl")
        out, _, _ = run(
            ["--since", "2026-11-14", "--until", "2026-11-15", "--out", out_path],
            home=self.home,
        )
        c = contract(out)
        self.assertEqual(c["data"]["path"], out_path)
        self.assertTrue(Path(out_path).is_file())


if __name__ == "__main__":
    unittest.main()
