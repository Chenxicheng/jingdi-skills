#!/usr/bin/env python3
"""
session_digest.py — scan Claude Code, Codex, omp sessions for a time range.

stdout: single Result Contract JSON line.
JSONL output written to --out path (default: system temp file).
"""

import json
import os
import sys
from pathlib import Path

if sys.version_info < (3, 14):
    _err = {"ok": False, "data": None,
            "error": {"message": f"Python ≥3.14 required; got {sys.version}",
                      "nextStep": "upgrade Python"}}
    print(json.dumps(_err))
    sys.exit(0)

# Python isolated mode does not include the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_digest_lib.adapters.claude_code import load_cc_sessions
from session_digest_lib.adapters.codex import load_codex_sessions
from session_digest_lib.adapters.omp import load_omp_sessions
from session_digest_lib.common import _parse_iso, _sys_tz, source_paths
from session_digest_lib.output import _redact, _redact_value, write_digest


def _parse_args(argv: list[str]) -> dict:
    args = {
        "since": None, "until": None, "level": "index",
        "session": [], "out": None, "redact": True,
    }
    i = 0
    while i < len(argv):
        option = argv[i]
        if option == "--no-redact":
            args["redact"] = False
            i += 1
            continue
        if option not in ("--since", "--until", "--level", "--session", "--out"):
            raise ValueError(f"unknown argument: {option}")
        if i + 1 == len(argv) or argv[i + 1].startswith("--"):
            raise ValueError(f"{option} requires a value")
        if option == "--session":
            args["session"].append(argv[i + 1])
        else:
            args[option[2:]] = argv[i + 1]
        i += 2
    return args


def main():
    redact = "--no-redact" not in sys.argv[1:]

    def fail(msg, step):
        result, _ = _redact_value({"ok": False, "data": None,
                                  "error": {"message": msg, "nextStep": step}}, redact)
        print(json.dumps(result))
        sys.exit(0)

    try:
        args = _parse_args(sys.argv[1:])
    except ValueError as exc:
        fail(str(exc), "provide a value for each supported option")
    tz = _sys_tz()

    if not args["since"]:
        fail("--since is required", "provide --since YYYY-MM-DD")
    if not args["until"]:
        fail("--until is required", "provide --until YYYY-MM-DD")
    if args["level"] not in ("index", "prompts", "turns"):
        fail(f"invalid --level {args['level']!r}", "use index, prompts, or turns")

    since = _parse_iso(args["since"], tz)
    until = _parse_iso(args["until"], tz)
    if since is None:
        fail(f"cannot parse --since {args['since']!r}", "use ISO-8601 date or datetime")
    if until is None:
        fail(f"cannot parse --until {args['until']!r}", "use ISO-8601 date or datetime")
    if since >= until:
        fail("--since must be before --until", "adjust the time range")

    session_filter = set(args["session"]) if args["session"] else None
    home   = Path(os.environ.get("HOME", Path.home()))
    level  = args["level"]
    redact = args["redact"]
    if args["out"] and _redact(args["out"], redact)[1]:
        fail("--out contains sensitive text", "choose an output path without sensitive text")

    adapters = {"claude-code": load_cc_sessions, "codex": load_codex_sessions, "omp": load_omp_sessions}
    selected_agents = set()
    for selector in session_filter or ():
        agent, _, sid = selector.partition(":")
        if agent not in adapters or not sid.strip():
            fail("invalid --session selector", "use claude-code:id, codex:id, or omp:id")
        selected_agents.add(agent)
    sessions, sources = [], {}
    for agent, load in adapters.items():
        paths = ()
        source = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
        try:
            paths = source_paths(home, agent)
            if not session_filter or agent in selected_agents:
                loaded, source = load(home, since, until, session_filter, tz)
                sessions.extend(loaded)
            else:
                source["scanned"] = False
                if not any(path.is_dir() for path in paths):
                    source["status"] = "absent"
        except OSError as exc:
            source["status"] = "error"
            source["errors"].append(str(exc.filename or (paths[0] if paths else agent)))
        sources[agent] = source

    try:
        data = write_digest(sessions, sources, level=level, since=since, until=until,
                            tz=tz, redact=redact, out_path=args["out"])
    except OSError as exc:
        fail(f"cannot write digest output: {exc}", "retry with --out set to a writable file path")
    print(json.dumps({"ok": True, "data": data}))


if __name__ == "__main__":
    main()
