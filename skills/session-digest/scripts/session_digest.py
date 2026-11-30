#!/usr/bin/env python3
"""
session_digest.py — scan local agent sessions by time or project.

stdout: single Result Contract JSON line.
JSONL output written to --out path (default: system temp file).
"""

import json
import os
import sys
from functools import cache
from pathlib import Path, PurePath

if sys.version_info < (3, 14):
    _err = {"ok": False, "data": None,
            "error": {"message": f"Python ≥3.14 required; got {sys.version}",
                      "nextStep": "upgrade Python"}}
    print(json.dumps(_err))
    sys.exit(0)

# Python isolated mode does not include the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from session_digest_lib.adapters.aipro import load_aipro_sessions
from session_digest_lib.adapters.claude_code import load_cc_sessions
from session_digest_lib.adapters.codex import load_codex_sessions
from session_digest_lib.adapters.omp import load_omp_sessions
from session_digest_lib.common import (
    ProjectDirectory, _parse_iso, _project_directory, _project_name, _session_path, _sys_tz, source_paths,
)
from session_digest_lib.output import _redact, _redact_value, write_digest


def _parse_args(argv: list[str]) -> dict:
    args = {
        "since": None, "until": None, "project": None, "level": "index",
        "session": [], "out": None, "redact": True,
    }
    i = 0
    while i < len(argv):
        option = argv[i]
        if option == "--no-redact":
            args["redact"] = False
            i += 1
            continue
        if option not in ("--since", "--until", "--project", "--level", "--session", "--out"):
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

    since_arg, until_arg, project = args["since"], args["until"], args["project"]
    if project is not None and not project.strip():
        fail("--project is empty", "provide a project directory or exact project name")
    if since_arg is None and (until_arg is not None or project is None):
        fail("--since is required for a time query", "provide --since and --until, or use --project alone")
    if until_arg is None and since_arg is not None:
        fail("--until is required for a time query", "provide --since and --until, or use --project alone")
    if args["level"] not in ("index", "prompts", "turns"):
        fail(f"invalid --level {args['level']!r}", "use index, prompts, or turns")

    since = _parse_iso(since_arg, tz) if since_arg is not None else None
    until = _parse_iso(until_arg, tz) if until_arg is not None else None
    if since_arg is not None and since is None:
        fail(f"cannot parse --since {since_arg!r}", "use ISO-8601 date or datetime")
    if until_arg is not None and until is None:
        fail(f"cannot parse --until {until_arg!r}", "use ISO-8601 date or datetime")
    if since is not None and until is not None and since >= until:
        fail("--since must be before --until", "adjust the time range")

    session_filter = set(args["session"]) if args["session"] else None
    home   = Path(os.environ.get("HOME", Path.home()))
    level  = args["level"]
    redact = args["redact"]
    if args["out"] and _redact(args["out"], redact)[1]:
        fail("--out contains sensitive text", "choose an output path without sensitive text")

    adapters = {"claude-code": load_cc_sessions, "codex": load_codex_sessions, "omp": load_omp_sessions,
                "aipro": load_aipro_sessions}
    selected_agents = set()
    for selector in session_filter or ():
        agent, _, sid = selector.partition(":")
        if agent not in adapters or not sid.strip():
            fail("invalid --session selector", "use " + ", ".join(f"{name}:id" for name in adapters))
        selected_agents.add(agent)

    selected_project = None
    project_candidates: dict[tuple[bool, PurePath], ProjectDirectory] = {}
    linked_paths: dict[tuple[bool, PurePath], set[PurePath]] = {}
    project_directory = cache(_project_directory)
    if project is not None and _session_path(project).is_absolute():
        try:
            selected_project = project_directory(project)
        except (OSError, RuntimeError) as exc:
            fail(f"cannot resolve --project: {exc}", "provide an absolute project directory")

    def matches_project(cwd: str) -> bool:
        nonlocal selected_project
        directory = project_directory(cwd)
        if directory is None:
            return False
        if selected_project is not None:
            if directory.identity != selected_project.identity:
                return False
            if selected_project.is_linked and not directory.is_linked:
                selected_project = directory
            return True
        if directory.is_linked:
            linked_paths.setdefault(directory.identity, set()).add(directory.path)
        if project in (directory.name, directory.path.name):
            # Resolve name ambiguity after all selected sources have been scanned.
            existing = project_candidates.get(directory.identity)
            if existing is None or existing.is_linked:
                project_candidates[directory.identity] = directory
            return True
        return False

    def scan():
        sessions, sources = [], {}
        for agent, load in adapters.items():
            paths = ()
            source = {"status": "ok", "files": 0, "skippedLines": 0, "errors": []}
            try:
                paths = source_paths(home, agent)
                if (project is not None and selected_project is None) or not session_filter or agent in selected_agents:
                    options = {}
                    if agent == "aipro":
                        # An unresolved name or linked worktree still needs evidence from Session bodies.
                        options["use_project_index"] = selected_project is not None and not selected_project.is_linked
                    loaded, source = load(home, since, until, session_filter, tz,
                                          matches_project=matches_project if project is not None else None, **options)
                    sessions.extend(loaded)
                else:
                    source["scanned"] = False
                    if not any(path.is_dir() for path in paths):
                        source["status"] = "absent"
            except OSError as exc:
                source["status"] = "error"
                source["errors"].append(str(exc.filename or (paths[0] if paths else agent)))
            sources[agent] = source
        return sessions, sources

    sessions, sources = scan()
    if project is not None and selected_project is None:
        if not project_candidates:
            fail(f"no project named {project!r} in the scanned Sessions",
                 "provide a project directory or an exact project name")
        if len(project_candidates) > 1:
            choices = "\n".join(sorted(str(candidate.path) for candidate in project_candidates.values()))
            fail(f"multiple project directories match {project!r}", f"choose one path for --project:\n{choices}")
        selected_project = next(iter(project_candidates.values()))
        if linked_paths.get(selected_project.identity, set()) - {selected_project.path}:
            # An external Git directory may give a linked worktree a different display name.
            discovery_sources = sources
            sessions, sources = scan()
            for agent, source in sources.items():
                if source.get("scanned") is False:
                    sources[agent] = discovery_sources[agent]

    def project_name(cwd: str) -> str:
        directory = project_directory(cwd)
        if (directory is not None and directory.is_linked and selected_project is not None
                and directory.identity == selected_project.identity):
            return selected_project.name
        return _project_name(cwd, project_directory=project_directory)

    try:
        data = write_digest(sessions, sources, level=level, since=since, until=until,
                            tz=tz, redact=redact, out_path=args["out"], project_name=project_name,
                            project_path=selected_project.path if selected_project is not None else None)
    except OSError as exc:
        fail(f"cannot write digest output: {exc}", "retry with --out set to a writable file path")
    print(json.dumps({"ok": True, "data": data}))


if __name__ == "__main__":
    main()
