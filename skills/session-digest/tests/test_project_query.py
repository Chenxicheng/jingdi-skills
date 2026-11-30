"""Project query behavior through the CLI and its JSONL output."""

import gzip
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import fixtures as f
from test_session_digest import run


class TestProjectQuery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()

    def query(self, *args, **env):
        stdout, stderr, rc = run(list(args), home=self.home, **env)
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        rows = []
        if result["ok"]:
            rows = [json.loads(line) for line in Path(result["data"]["path"]).read_text().splitlines()]
        return result, rows

    def test_named_project_resolves_before_session_narrowing(self):
        f._w(self.home / ".claude/projects/bucket/alpha.jsonl", [
            f.cc_user("Alpha history", f.T_BEFORE, cwd=str(self.home / "alpha")),
        ])
        f._w(self.home / ".codex/sessions/rollout-beta.jsonl", [
            f.codex_meta("beta", f.T_D14_08, str(self.home / "beta")),
            f._cri("user", "Beta in the date range", f.T_D14_08),
        ])
        result, rows = self.query("--project", "alpha", "--since", f.SINCE, "--until", f.UNTIL,
                                  "--session", "codex:beta", "--level", "prompts")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["projectPath"], str(self.home / "alpha"))
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"],
                         ["Beta in the date range"])

    def test_separate_git_metadata_keeps_independent_checkouts_distinct(self):
        meta = self.home / "metadata"
        meta.mkdir()
        checkouts = [self.home / side / "repo" for side in ("a", "b")]
        for sid, checkout in zip(("a", "b"), checkouts):
            subprocess.run(["git", "init", "--separate-git-dir", str(meta / sid), str(checkout)],
                           check=True, capture_output=True)
            f._w(self.home / ".codex/sessions" / f"rollout-{sid}.jsonl", [
                f.codex_meta(sid, f.T_D14_08, str(checkout)), f._cri("user", sid, f.T_D14_08),
            ])
        selected, rows = self.query("--project", str(checkouts[0]))
        self.assertEqual((selected["data"]["projectPath"], [row["id"] for row in rows[1:]]),
                         (str(checkouts[0]), ["a"]))
        ambiguous, _ = self.query("--project", "repo")
        self.assertFalse(ambiguous["ok"])
        self.assertTrue(all(str(path) in ambiguous["error"]["nextStep"] for path in checkouts))

    def test_project_query_uses_session_checkout_despite_inherited_git_context(self):
        alpha = self.home / "alpha"
        for sid in ("alpha", "beta"):
            checkout = self.home / sid
            subprocess.run(["git", "init", str(checkout)], check=True, capture_output=True)
            f._w(self.home / ".codex/sessions" / f"rollout-{sid}.jsonl", [
                f.codex_meta(sid, f.T_D14_08, str(checkout)), f._cri("user", sid, f.T_D14_08),
            ])
        result, rows = self.query("--project", str(alpha), GIT_DIR=str(alpha / ".git"),
                                  GIT_WORK_TREE=str(alpha), GIT_COMMON_DIR=str(alpha / ".git"))
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["id"] for row in rows if row["type"] == "session"], ["alpha"])

    def test_named_checkout_includes_worktree_with_external_git_metadata(self):
        main = self.home / "known-repo"
        f.make_git_repo(main)
        admin = self.home / "admin"
        admin.mkdir()
        subprocess.run(["git", "-C", str(main), "init", "--separate-git-dir", str(admin / ".git")],
                       check=True, capture_output=True)
        linked = f.make_git_worktree(main, self.home / "topic")
        claude = self.home / ".claude/projects/bucket/checkout.jsonl"
        f._w(claude, [f.cc_user("checkout", f.T_D14_08, cwd=str(main))])
        f._w(self.home / ".codex/sessions/rollout-worktree.jsonl", [
            f.codex_meta("worktree", f.T_D14_08, str(linked)), f._cri("user", "worktree", f.T_D14_08),
        ])
        result, rows = self.query("--project", "known-repo")
        self.assertEqual(result["data"]["projectPath"], str(main))
        self.assertCountEqual([(row["id"], row["project"]) for row in rows if row["type"] == "session"],
                              [("worktree", "known-repo"), ("checkout", "known-repo")])
        with claude.open("a", encoding="utf-8") as stream:
            stream.write("bad JSONL line\n")
        narrowed, rows = self.query("--project", "known-repo", "--session", "codex:worktree")
        self.assertEqual([row["id"] for row in rows if row["type"] == "session"], ["worktree"])
        self.assertEqual(narrowed["data"]["sources"]["claude-code"]["skippedLines"], 1)

    def test_partially_overlapping_codex_archives_emit_each_turn_once(self):
        checkout = self.home / "repo"
        header = f.codex_meta("overlap", f.T_BEFORE, str(checkout))

        def turn(turn_id, at):
            return [{"type": "event_msg", "timestamp": at,
                     "payload": {"type": "task_started", "turn_id": turn_id}},
                    f._cri("user", turn_id, at)]

        shared = turn("shared", f.T_D14_08)
        live = self.home / ".codex/sessions/rollout-live.jsonl"
        archive = self.home / ".codex/archived_sessions/rollout-archive.jsonl"
        f._w(live, [header, *shared, *f._exec('tools.apply_patch("*** Add File: live.py\\n+x")', f.T_D14_08),
                    *turn("live only", f.T_D14_12)])
        f._w(archive, [header, *turn("archive only", f.T_BEFORE), *shared,
                       *f._exec('tools.apply_patch("*** Add File: historical.py\\n+x")', f.T_D14_08)])
        os.utime(archive, (100, 100))
        result, rows = self.query("--project", str(checkout), "--since", f.SINCE, "--until", f.UNTIL,
                                  "--level", "turns")
        self.assertTrue(result["ok"], result)
        turns = [row for row in rows if row["type"] == "turn"]
        self.assertEqual([row["prompt"] for row in turns], ["archive only", "shared", "live only"])
        self.assertCountEqual(turns[1]["filesChanged"], ["live.py", "historical.py"])

    def test_codex_archive_without_task_start_keeps_activity_on_the_matching_turn(self):
        repo = str(self.home / "repo")
        header = f.codex_meta("mixed", f.T_BEFORE, repo)
        shared = f._cri("user", "shared", f.T_D14_08)
        task = {"type": "event_msg", "timestamp": f.T_D14_08,
                "payload": {"type": "task_started", "turn_id": "shared-turn"}}
        f._w(self.home / ".codex/sessions/rollout-live.jsonl", [
            header, task, shared, f._cri("user", "later live turn", f.T_D14_12),
        ])
        earlier_task = {"type": "event_msg", "timestamp": f.T_BEFORE,
                        "payload": {"type": "task_started", "turn_id": "archived-turn"}}
        for earlier_markers in ([], [earlier_task]):
            with self.subTest(earlier_marked=bool(earlier_markers)):
                archived_shared = {**shared, "archive_metadata": True, "payload": dict(shared["payload"])}
                if earlier_markers:
                    archived_shared["payload"].pop("id", None)
                f._w(self.home / ".codex/archived_sessions/rollout-old.jsonl", [
                    header, *earlier_markers, f._cri("user", "archive only", f.T_BEFORE),
                    archived_shared, f._cri("user", "invalid", "invalid"),
                    *f._exec('tools.apply_patch("*** Add File: archive.py\\n+x")', f.T_D14_08),
                ])
                result, rows = self.query("--project", repo, "--level", "turns")
                self.assertTrue(result["ok"], result)
                turns = [(row["prompt"], row["filesChanged"]) for row in rows if row["type"] == "turn"]
                self.assertEqual(turns, [("archive only", []), ("shared", ["archive.py"]), ("later live turn", [])])

    def test_codex_archive_only_turns_follow_earlier_marked_turns(self):
        repo = str(self.home / "repo")
        header = f.codex_meta("chronology", f.T_D14_08, repo)
        shared = f._cri("user", "first", f.T_D14_08)
        task = {"type": "event_msg", "timestamp": f.T_D14_08,
                "payload": {"type": "task_started", "turn_id": "first-turn"}}
        f._w(self.home / ".codex/sessions/rollout-live.jsonl", [header, task, shared])
        f._w(self.home / ".codex/archived_sessions/rollout-old.jsonl", [
            header, shared, f._cri("user", "later archive turn", f.T_D14_12),
        ])
        _, rows = self.query("--project", repo, "--level", "prompts")
        self.assertEqual(rows[1]["firstPrompt"], "first")
        self.assertEqual([row["prompt"] for row in rows[2:]], ["first", "later archive turn"])

    def test_legacy_codex_archive_keeps_chronology_without_repeating_prompts(self):
        repo = str(self.home / "repo")
        header = f.codex_meta("legacy", f.T_BEFORE, repo)
        for marked in (False, True):
            with self.subTest(marked=marked):
                def prompt(text, stamp):
                    record = f._cri("user", text, stamp)
                    if not marked:
                        return [record]
                    return [{"type": "event_msg", "timestamp": stamp,
                             "payload": {"type": "task_started"}}, record]

                shared = prompt("shared", f.T_D14_08)
                f._w(self.home / ".codex/sessions/rollout-live.jsonl", [
                    header, *shared, *prompt("new", f.T_D14_12),
                ])
                f._w(self.home / ".codex/archived_sessions/rollout-archive.jsonl", [
                    header, *prompt("old", f.T_BEFORE), *shared,
                ])
                _, rows = self.query("--project", repo, "--level", "prompts")
                self.assertEqual(rows[1]["firstPrompt"], "old")
                self.assertEqual([row["prompt"] for row in rows[2:]], ["old", "shared", "new"])

    def test_project_query_reads_configured_codex_home_and_title_index(self):
        root, repo = self.home / "codex data", self.home / "repo"
        f._w(root / "archived_sessions/rollout-configured.jsonl", [
            f.codex_meta("configured", f.T_BEFORE, str(repo)), f._cri("user", "archive", f.T_BEFORE),
        ])
        f._w(root / "session_index.jsonl", [{"id": "configured", "thread_name": "Configured title"}])
        result, rows = self.query("--project", str(repo), CODEX_HOME=str(root))
        self.assertEqual(result["data"]["sources"]["codex"]["status"], "ok")
        self.assertEqual([row["title"] for row in rows if row["type"] == "session"], ["Configured title"])

    def test_output_is_allowed_beside_configured_codex_storage(self):
        output = self.home / "exports/digest.jsonl"
        args = ("--since", f.SINCE, "--until", f.UNTIL, "--out")
        result, _ = self.query(*args, str(output), CODEX_HOME=str(self.home))
        self.assertTrue(result["ok"], result)
        index = self.home / "session_index.jsonl"
        original = output.read_bytes()
        index.write_bytes(original)
        denied, _ = self.query(*args, str(index), CODEX_HOME=str(self.home))
        self.assertFalse(denied["ok"], denied)
        self.assertEqual(index.read_bytes(), original)

    def test_project_query_reads_omp_archive_and_registered_transcript(self):
        root, repo = self.home / ".omp/agent", self.home / "repo"
        archive = root / "archive/sessions/bucket/history.jsonl.gz"
        archive.parent.mkdir(parents=True)
        records = [f.omp_session_entry("archived", f.T_BEFORE, str(repo)),
                   f.omp_msg("user", "Archived turn", "entry", None, f.T_BEFORE)]
        with gzip.open(archive, "wt", encoding="utf-8") as stream:
            stream.writelines(json.dumps(record) + "\n" for record in records)
        custom = self.home / "external/registered.jsonl"
        f._w(custom, [f.omp_session_entry("registered", f.T_D14_08, str(repo)),
                      f.omp_msg("user", "Registered turn", "entry", None, f.T_D14_08)])
        marker = root / "custom-session-files/key"
        marker.parent.mkdir()
        marker.write_text(str(custom), encoding="utf-8")
        result, rows = self.query("--project", str(repo), "--level", "prompts")
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"],
                         ["Archived turn", "Registered turn"])

    def test_omp_empty_live_copy_does_not_hide_the_archive(self):
        root, repo = self.home / ".omp/agent", str(self.home / "repo")
        header = f.omp_session_entry("restored", f.T_D14_08, repo)
        f._w(root / "sessions/bucket/live.jsonl", [header])
        archive = root / "archive/sessions/bucket/history.jsonl.gz"
        archive.parent.mkdir(parents=True)
        with gzip.open(archive, "wt", encoding="utf-8") as stream:
            records = [header, f.omp_msg("user", "Archive survived", "entry", None, f.T_D14_08)]
            stream.writelines(json.dumps(record) + "\n" for record in records)
        result, rows = self.query("--project", repo, "--level", "prompts")
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"], ["Archive survived"])

    def test_codex_turn_context_supplies_a_missing_session_directory(self):
        repo = self.home / "known-project"
        f._w(self.home / ".codex/sessions/rollout-context.jsonl", [
            f.codex_meta("context", f.T_BEFORE, "."),
            {"type": "turn_context", "timestamp": f.T_BEFORE, "payload": {"cwd": str(repo)}},
            f._cri("user", "work from known project", f.T_BEFORE),
        ])
        result, rows = self.query("--project", "known-project")
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["id"] for row in rows if row["type"] == "session"], ["context"])

    def test_claude_ignores_sidechain_cwd_when_matching_main_session(self):
        repo = str(self.home / "main")
        f._w(self.home / ".claude/projects/bucket/root.jsonl", [
            f.cc_user("sidechain", f.T_BEFORE, is_sidechain=True, cwd=str(self.home / "side")),
            f.cc_user("main prompt", f.T_D14_08, cwd=repo),
        ])
        result, rows = self.query("--project", repo, "--level", "prompts")
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["prompt"] for row in rows if row["type"] == "turn"], ["main prompt"])

    def test_unrepresentable_session_cwd_still_allows_time_query(self):
        f._w(self.home / ".codex/sessions/rollout-invalid-path.jsonl", [
            f.codex_meta("invalid-path", f.T_D14_08, str(self.home / "\ud800")),
            f._cri("user", "Find by time", f.T_D14_08),
        ])
        result, rows = self.query("--project", str(self.home / "other"), "--since", f.SINCE, "--until", f.UNTIL)
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["id"] for row in rows if row["type"] == "session"], ["invalid-path"])
