#!/usr/bin/env python3
"""Check every skill in skills/ against the repository rules in AGENTS.md."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
CODE_FENCE = re.compile(r"^(```|~~~).*?^\1", re.M | re.S)
POLICY_BLOCK = re.compile(r"^policy:[ \t]*\n((?:[ \t]+.*\n?)*)", re.M)
IMPLICIT_OFF = re.compile(r"^\s+allow_implicit_invocation:\s*false\s*$", re.M)
CODE_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts"}
BLOCK_SCALAR_INDICATORS = {"|", ">", "|-", ">-", "|+", ">+"}


def parse_frontmatter(text):
    """Return top-level frontmatter values as strings, or None without a frontmatter block."""
    lines = text.splitlines()
    stripped = [line.strip() for line in lines]
    if not lines or stripped[0] != "---" or "---" not in stripped[1:]:
        return None
    fields, key = {}, None
    for line in lines[1 : stripped.index("---", 1)]:
        if key and line[:1] in (" ", "\t"):
            fields[key] = f"{fields[key]} {line.strip()}".strip()
            continue
        match = re.match(r"([A-Za-z0-9_-]+):\s*(.*)$", line)
        if match:
            key, value = match[1], match[2].strip()
            fields[key] = "" if value in BLOCK_SCALAR_INDICATORS else value.strip("'\"")
    return fields


def main():
    errors = []
    for tool_dir in (".agents/skills", ".claude/skills"):
        if (ROOT / tool_dir).exists() or (ROOT / tool_dir).is_symlink():
            errors.append(f"{tool_dir}: skills live only in skills/")

    skills = sorted(p for p in (ROOT / "skills").iterdir() if p.is_dir() and not p.name.startswith("."))
    for skill in skills:
        rel = skill.relative_to(ROOT)
        skill_md = skill / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"{rel}: missing SKILL.md; only skill directories belong in skills/")
            continue

        fields = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        if fields is None:
            errors.append(f"{rel}/SKILL.md: missing frontmatter")
            continue
        name = fields.get("name", "")
        description = fields.get("description", "")
        if name != skill.name or not SKILL_NAME.fullmatch(name) or len(name) > 64:
            errors.append(
                f"{rel}/SKILL.md: name '{name}' must equal the directory name, "
                "hyphen-case, at most 64 chars"
            )
        if not 0 < len(description) <= 1024 or re.search(r"[<>]", description):
            errors.append(f"{rel}/SKILL.md: description must be 1-1024 chars without angle brackets")

        openai_yaml = skill / "agents" / "openai.yaml"
        openai_text = openai_yaml.read_text(encoding="utf-8") if openai_yaml.is_file() else ""
        policy = POLICY_BLOCK.search(openai_text)
        implicit_off = bool(policy and IMPLICIT_OFF.search(policy[1]))
        user_invoked = fields.get("disable-model-invocation", "").lower() == "true"
        if user_invoked and not implicit_off:
            errors.append(
                f"{rel}: user-invoked skill needs agents/openai.yaml "
                "policy.allow_implicit_invocation: false"
            )
        if implicit_off and not user_invoked:
            errors.append(
                f"{rel}: agents/openai.yaml disables implicit invocation "
                "but SKILL.md lacks disable-model-invocation: true"
            )

        for path in sorted(p for p in skill.rglob("*") if p.is_file()):
            if path.name == "SKILL.md":
                limit = 200
            elif path.suffix == ".md":
                limit = 500
            elif path.suffix in CODE_SUFFIXES:
                limit = 800
            else:
                continue
            file_rel = path.relative_to(ROOT)
            text = path.read_text(encoding="utf-8")
            line_count = len(text.splitlines())
            if line_count > limit:
                errors.append(f"{file_rel}: {line_count} lines exceeds the {limit}-line limit")
            if path.suffix != ".md":
                continue
            for target in MARKDOWN_LINK.findall(CODE_FENCE.sub("", text)):
                if target.startswith("#") or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
                    continue
                resolved = (path.parent / target.split("#")[0]).resolve()
                if not resolved.exists():
                    errors.append(f"{file_rel}: broken link {target}")
                elif not resolved.is_relative_to(skill.resolve()):
                    errors.append(f"{file_rel}: link {target} leaves the skill directory")

    for error in errors:
        print(error, file=sys.stderr)
    print(f"{len(skills)} skills checked, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
