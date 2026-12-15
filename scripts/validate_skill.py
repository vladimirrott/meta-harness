#!/usr/bin/env python3
"""Structure and prose checks for the meta-harness repository. Standard library only.

    python3 scripts/validate_skill.py [--root DIR]

Exit 0 when every check passes, 1 with one line per problem otherwise. A repository with no
skill is a failure, not a pass.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

MAX_SKILL_LINES = 150
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
DASHES = re.compile("[" + chr(0x2013) + chr(0x2014) + "]")
LANES_CMD = re.compile(r"lanes\.py\s+(?:--ledger\s+\S+\s+)?([a-z][a-z-]*)")
TEXT_SUFFIXES = {".md", ".py", ".json", ".svg", ".yml", ".yaml", ".sh", ".toml"}
SKIP_DIRS = {".git", "__pycache__", ".meta-harness", "node_modules"}
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")


def text_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in TEXT_SUFFIXES and not (set(path.relative_to(root).parts) & SKIP_DIRS):
            yield path


def frontmatter(text: str):
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end < 0:
        return None
    fields = {}
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            return None
        fields[key.strip()] = value.strip()
    return fields


def check_skills(root: Path, problems: list) -> list:
    skills = sorted((root / "skills").glob("*/SKILL.md"))
    if not skills:
        problems.append("no skills/*/SKILL.md found")
    for skill in skills:
        rel = skill.relative_to(root)
        text = skill.read_text()
        fields = frontmatter(text)
        if fields is None:
            problems.append(f"{rel}: missing or malformed frontmatter")
            continue
        if set(fields) != {"name", "description"}:
            problems.append(f"{rel}: frontmatter keys must be exactly name and description, got {sorted(fields)}")
        if fields.get("name") != skill.parent.name:
            problems.append(f"{rel}: name {fields.get('name')!r} does not match directory {skill.parent.name!r}")
        if not NAME.match(fields.get("name", "")):
            problems.append(f"{rel}: bad skill name {fields.get('name')!r}")
        desc = fields.get("description", "")
        if not 1 <= len(desc) <= 1024:
            problems.append(f"{rel}: description must hold 1 to 1024 characters, has {len(desc)}")
        lines = text.count("\n") + 1
        if lines > MAX_SKILL_LINES:
            problems.append(f"{rel}: {lines} lines, limit {MAX_SKILL_LINES}")
    return skills


def check_links(root: Path, problems: list) -> None:
    for path in text_files(root):
        if path.suffix != ".md":
            continue
        for target in LINK.findall(path.read_text()):
            if re.match(r"^(https?:|mailto:|#)", target):
                continue
            ref = target.split("#", 1)[0]
            if ref and not (path.parent / ref).exists():
                problems.append(f"{path.relative_to(root)}: broken link {target}")


def check_dashes(root: Path, problems: list) -> None:
    for path in text_files(root):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if DASHES.search(line):
                problems.append(f"{path.relative_to(root)}:{number}: em or en dash")


def check_manifests(root: Path, problems: list) -> None:
    seen = {}
    for rel in MANIFESTS:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: missing")
            continue
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            problems.append(f"{rel}: invalid JSON ({exc})")
            continue
        seen[rel] = (data.get("name"), data.get("version"))
    if len(set(seen.values())) > 1:
        problems.append(f"plugin manifests disagree on name and version: {seen}")
    market = root / ".claude-plugin/marketplace.json"
    if market.is_file():
        try:
            listed = [(p.get("name"), p.get("version")) for p in json.loads(market.read_text()).get("plugins", [])]
        except json.JSONDecodeError as exc:
            problems.append(f".claude-plugin/marketplace.json: invalid JSON ({exc})")
            return
        for value in seen.values():
            if value not in listed:
                problems.append(f"marketplace.json does not list {value}")


def lanes_subcommands(script: Path, problems: list):
    proc = subprocess.run([sys.executable, "-I", str(script), "--help"], capture_output=True, text=True)
    if proc.returncode != 0:
        problems.append(f"{script.name} --help exited {proc.returncode}: {proc.stderr.strip()[:200]}")
        return None
    match = re.search(r"\{([a-z,-]+)\}", proc.stdout)
    if not match:
        problems.append(f"{script.name} --help lists no subcommands")
        return None
    return set(match.group(1).split(","))


def check_commands_in_prose(root: Path, skills: list, problems: list) -> None:
    for skill in skills:
        script = skill.parent / "scripts" / "lanes.py"
        if not script.is_file():
            continue
        known = lanes_subcommands(script, problems)
        if known is None:
            continue
        docs = [root / "README.md", skill, *sorted((skill.parent / "references").glob("*.md"))]
        for doc in docs:
            if not doc.is_file():
                continue
            for command in LANES_CMD.findall(doc.read_text()):
                if command not in known and command != "py":
                    problems.append(f"{doc.relative_to(root)}: mentions `lanes.py {command}`, which is not a subcommand")


def validate(root: Path) -> list:
    problems: list = []
    skills = check_skills(root, problems)
    check_links(root, problems)
    check_dashes(root, problems)
    check_manifests(root, problems)
    check_commands_in_prose(root, skills, problems)
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"validate: {root} is not a directory", file=sys.stderr)
        return 1
    problems = validate(root)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print("validate: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
