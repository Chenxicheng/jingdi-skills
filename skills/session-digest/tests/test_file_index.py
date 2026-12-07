"""File-level index reuse across separate session queries."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fixtures as f
from test_regressions import CWD, SINCE, UNTIL

from session_digest_lib import jsonl
from session_digest_lib.adapters.claude_code import load_cc_sessions
from session_digest_lib.adapters.codex import load_codex_sessions
from session_digest_lib.file_index import index_directory


class TestFileIndex(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, f.fixture_env(), clear=True))

    def test_codex_reuses_unchanged_history_and_reindexes_rewritten_file(self):
        path = self.home / ".codex/sessions/rollout-old.jsonl"
        prompt = "synthetic prompt for index exclusion"
        f._w(path, [f.codex_meta("old", f.T_BEFORE, CWD), f._cri("user", prompt, f.T_BEFORE)])
        os.utime(path, (100, 100))

        def query():
            return load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)

        self.assertEqual(query(), ([], {"status": "ok", "files": 1, "skippedLines": 0, "errors": []}))
        index, = index_directory(self.home).glob("*.sqlite3")
        self.assertNotIn(prompt.encode(), index.read_bytes())
        with patch.object(jsonl, "_open_jsonl", wraps=jsonl._open_jsonl) as opened:
            self.assertEqual(query()[0], [])
            opened.assert_not_called()

        with path.open("a", encoding="utf-8") as stream:
            stream.write("broken line\n")
            stream.write(json.dumps(f._cri("user", "restored", f.T_D14_08)) + "\n")
        os.utime(path, (100, 100))
        sessions, source = query()
        self.assertEqual([turn.prompt for session in sessions for turn in session.turns], ["restored"])
        self.assertEqual((source["files"], source["skippedLines"]), (1, 1))

    def test_claude_reuses_history_but_keeps_project_lookup_and_diagnostics(self):
        path = self.home / ".claude/projects/project/older.jsonl"
        f._w(path, [f.cc_user("old project task", f.T_BEFORE, cwd=CWD)])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("broken line\n")

        expected = ([], {"status": "ok", "files": 1, "skippedLines": 1, "errors": []})
        self.assertEqual(load_cc_sessions(self.home, SINCE, UNTIL, None, f.TZ8), expected)
        with patch.object(jsonl, "_open_jsonl", wraps=jsonl._open_jsonl) as opened:
            self.assertEqual(load_cc_sessions(self.home, SINCE, UNTIL, None, f.TZ8), expected)
            opened.assert_not_called()

        sessions, source = load_cc_sessions(self.home, None, None, None, f.TZ8, matches_project=lambda cwd: cwd == CWD)
        self.assertEqual([turn.prompt for session in sessions for turn in session.turns], ["old project task"])
        self.assertEqual(source, expected[1])

    def test_unreadable_index_falls_back_to_session_log(self):
        directory = index_directory(self.home)
        directory.mkdir(parents=True)
        database = directory / "files-v1.sqlite3"
        database.write_bytes(b"not a database")
        path = self.home / ".codex/sessions/rollout-live.jsonl"
        f._w(path, [f.codex_meta("live", f.T_D14_08, CWD), f._cri("user", "current", f.T_D14_08)])

        sessions, source = load_codex_sessions(self.home, SINCE, UNTIL, None, f.TZ8)
        self.assertEqual([turn.prompt for session in sessions for turn in session.turns], ["current"])
        self.assertEqual((source["files"], source["errors"]), (1, []))
        self.assertEqual(database.read_bytes(), b"not a database")
