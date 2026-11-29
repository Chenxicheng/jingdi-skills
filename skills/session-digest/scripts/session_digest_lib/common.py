"""Shared session types, time parsing, and path resolution."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class Activity:
    files_changed: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    merged_pull_requests: list[tuple[str, int]] = field(default_factory=list)
    subagents: set[str] = field(default_factory=set)

    def include(self, activity: Activity, cwd: str, parent_cwd: str, home: Path):
        for path in activity.files_changed:
            absolute = home / path[2:] if path.startswith("~/") else Path(cwd) / path
            self.files_changed.append(_rel_path(str(absolute), parent_cwd, home))
        self.commits.extend(activity.commits)
        self.skills.extend(activity.skills)
        self.merged_pull_requests.extend(activity.merged_pull_requests)
        self.subagents.update(activity.subagents)


class Turn(Activity):
    __slots__ = ("at", "prompt", "reply", "tools")

    def __init__(self, at: datetime, prompt: str, reply: str = "",
                 tools: dict | None = None,
                 files_changed: list | None = None,
                 commits: list | None = None, *, skills: list[str] | None = None):
        self.at            = at
        self.prompt        = prompt
        self.reply         = reply
        self.tools         = tools or {}
        super().__init__(files_changed or [], commits or [], skills or [])


class Session:
    __slots__ = ("agent", "id", "title", "recap", "cwd", "branch",
                 "started_at", "turns", "subagent_count", "skills",
                 "unassigned_activity", "unassigned_times")

    def __init__(self, agent: str, sid: str, title: str, cwd: str,
                 branch: str | None = None,
                 started_at: datetime | None = None,
                 recap: str | None = None):
        self.agent          = agent
        self.id             = sid
        self.title          = title
        self.recap          = recap
        self.cwd            = cwd
        self.branch         = branch
        self.started_at     = started_at
        self.turns: list[Turn] = []
        self.subagent_count = 0
        self.skills: list[str] = []
        self.unassigned_activity = Activity()
        self.unassigned_times: list[datetime] = []

    @property
    def active_from(self) -> datetime:
        return min(turn.at for turn in self.turns) if self.turns else min(self.unassigned_times)

    @property
    def active_to(self) -> datetime:
        return max(turn.at for turn in self.turns) if self.turns else max(self.unassigned_times)


_GIT_COMMIT = re.compile(r'\[([^\]\s]+)\s+([0-9a-f]{7,40})\]\s+(.+)')


def _git_commits(text: str) -> list[str]:
    return [f"[{m[1]} {m[2][:7]}] {m[3].strip()}" for m in _GIT_COMMIT.finditer(text)]


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content if isinstance(part, dict)
                         and part.get("type") == "text" and isinstance(part.get("text"), str))
    return ""


_GIT_COMMIT_COMMAND = re.compile(
    r"""\s*(?:[\w./-]*/)?git"""
    r"""(?:\s+(?:--literal-pathspecs|(?:-C|-c)\s+(?:"[^"]*"|'[^']*'|\S+)))*"""
    r"""\s+commit(?=\s|$)"""
)


def _is_git_commit(command) -> bool:
    if isinstance(command, list) and command and all(isinstance(arg, str) for arg in command):
        executable = Path(command[0]).name
        if executable in ("bash", "zsh", "sh") and len(command) >= 3 and command[1] in ("-c", "-lc", "-cl"):
            command = command[2]
        else:
            return bool(_GIT_COMMIT_COMMAND.match(shlex.join(command)))
    if not isinstance(command, str) or not re.search(r"\bgit\b.*\bcommit\b", command):
        return False
    lexer = shlex.shlex(command, posix=False, punctuation_chars=True)
    lexer.whitespace_split = True
    segment: list[str] = []
    try:
        for token in lexer:
            if token in (";", "&&", "||", "|", "&"):
                if _GIT_COMMIT_COMMAND.match(" ".join(segment)):
                    return True
                segment.clear()
            else:
                segment.append(token)
    except ValueError:
        return False
    return bool(_GIT_COMMIT_COMMAND.match(" ".join(segment)))


# ---------------------------------------------------------------------------
# Timezone helpers
# ---------------------------------------------------------------------------

def _sys_tz() -> tzinfo:
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            return datetime.now().astimezone().tzinfo or timezone.utc
    localtime = Path("/etc/localtime")
    try:
        resolved = str(localtime.resolve())
        name = resolved.split("/zoneinfo/", 1)[-1] if "/zoneinfo/" in resolved else "local"
        with localtime.open("rb") as stream:
            return ZoneInfo.from_file(stream, key=name)
    except (OSError, ValueError):
        return datetime.now().astimezone().tzinfo or timezone.utc


def _parse_iso(s: str, fallback_tz: tzinfo) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(s.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=fallback_tz)


def _to_local_iso(dt: datetime, tz: tzinfo) -> str:
    return dt.astimezone(tz).isoformat(timespec='seconds')


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

def _home() -> Path:
    return Path(os.environ.get("HOME", Path.home()))


def _expand_home(value: str, home: Path) -> Path:
    if value == "~":
        return home
    return home / value[2:] if value.startswith("~/") else Path(value)


def _omp_data_dir(home: Path) -> Path:
    profile = os.environ.get("OMP_PROFILE", os.environ.get("PI_PROFILE", "")).strip()
    if profile == "default" or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", profile) or profile.endswith("."):
        profile = ""
    config = home / (os.environ.get("PI_CONFIG_DIR") or ".omp")
    if profile:
        config = config / "profiles" / profile
    default_agent = config / "agent"
    custom_agent = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
    if custom_agent and not profile:
        agent = Path(os.path.abspath(_expand_home(custom_agent, home)))
        if agent != Path(os.path.abspath(default_agent)):
            return agent
    if (xdg_data := os.environ.get("XDG_DATA_HOME")) and sys.platform in ("darwin", "linux"):
        xdg = _expand_home(xdg_data, home) / "omp"
        if profile:
            xdg = xdg / "profiles" / profile
        if xdg.is_dir():
            return xdg
    return default_agent


def source_paths(home: Path, agent: str) -> tuple[Path, ...]:
    if agent == "claude-code":
        config = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        return ((_expand_home(config, home) if config else home / ".claude") / "projects",)
    if agent == "omp":
        sessions = os.environ.get("PI_CODING_AGENT_SESSION_DIR", "").strip()
        return (_expand_home(sessions, home) if sessions else _omp_data_dir(home) / "sessions",)
    return (home / ".codex/sessions", home / ".codex/archived_sessions")


def _rel_path(abs_path: str, cwd: str, home: Path | None = None) -> str:
    try:
        return str(Path(abs_path).relative_to(Path(cwd)))
    except ValueError:
        h = home if home is not None else _home()
        try:
            return "~/" + str(Path(abs_path).relative_to(h))
        except ValueError:
            return abs_path


def _project_name(cwd: str) -> str:
    p = Path(cwd)
    if p.exists():
        try:
            result = subprocess.run(
                ["git", "-C", str(p), "rev-parse",
                 "--path-format=absolute", "--git-common-dir"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                return Path(result.stdout.strip()).parent.name
        except Exception:
            pass
    return p.name
