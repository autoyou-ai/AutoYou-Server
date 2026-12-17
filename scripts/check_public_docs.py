#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Check that the public front-door docs still match the code.

The README, its translations, the quickstart, the agent catalog and the
dependency guide restate facts that live in code: the built-in agent set, the
minimum Python version, the requirement files and the source version. This
check reads those facts from the code and fails when a document disagrees, so
a release cannot ship docs that describe an older server.

Run it from anywhere: ``python scripts/check_public_docs.py``. CI and the
release pipeline run it; it uses only the standard library.
"""
from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License (see LICENSE)"

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Documents a new user reads first. Release notes are history and are excluded.
FRONT_DOOR_DOCS = (
    "README.md",
    "docs/quickstart.mdx",
    "docs/index.mdx",
    "requirements/README.md",
    "autoyou_agents/README.md",
)
TRANSLATIONS_DIR = "docs/readme"

VERSION_RE = re.compile(r"(?<![\w.])8\d\.\d+\.\d+(?:\.\d+)?(?![\w.])")
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HTML_SRC_RE = re.compile(r"""(?:src|href|srcset)=["']([^"']+)["']""")
AGENT_COUNT_PATTERNS = (
    re.compile(r"built--in_agents-(\d+)-"),
    re.compile(r"\b(\d+) built-in (?:agents|specialists)\b"),
)
PYTHON_FLOOR_PATTERNS = (
    re.compile(r"python-3\.(\d+)%2B"),
    re.compile(r"Python 3\.(\d+) or newer"),
    re.compile(r"Python 3\.(\d+)\+"),
)
# Links to the private parent repository do not work for public readers.
PRIVATE_REPO_RE = re.compile(r"github\.com/autoyou-ai/AutoYou(?![-\w])")
# Dated snapshots of other releases go stale; link to the live source instead.
STALE_PHRASE_RE = re.compile(r"\b(?:as|when) checked on\b|\bcoming soon\b", re.IGNORECASE)
# Every public guide is scanned for those phrases and for private-repository
# links. Release notes and generated legal files are dated records.
HISTORY_PREFIXES = ("docs/releases/", "docs/legal/generated/")


def _read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def source_version(root: Path) -> str:
    return _read(root, "VERSION").strip()


def _module_assignment(root: Path, rel: str, name: str):
    tree = ast.parse(_read(root, rel), filename=rel)
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                return ast.literal_eval(node.value)
    raise LookupError(f"{rel} does not assign {name}")


def builtin_agents(root: Path) -> list[str]:
    """Agents with a default install state and a package in the public tree."""
    states = _module_assignment(root, "autoyou_agents/shared_tools/agent_install_registry.py",
                                "DEFAULT_AGENT_INSTALL_STATES")
    return sorted(name for name in states if (root / "autoyou_agents" / name / "agent.py").is_file())


def python_floor(root: Path) -> int:
    match = re.search(r"Python 3\.(\d+)\+ is required", _read(root, "run_autoyou.sh"))
    if not match:
        raise LookupError("run_autoyou.sh does not state its minimum Python version")
    return int(match.group(1))


def _translations(root: Path) -> list[str]:
    folder = root / TRANSLATIONS_DIR
    return sorted(p.relative_to(root).as_posix() for p in folder.glob("README_*.md"))


def _resolves(root: Path, doc: str, target: str) -> bool:
    if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith(("#", "//", "mailto:")):
        return True
    path = target.split("#", 1)[0].split("?", 1)[0]
    if not path:
        return True
    # Mintlify pages link by route: "/quickstart" is docs/quickstart.mdx.
    base = root / "docs" if path.startswith("/") else (root / doc).parent
    target_path = base / path.lstrip("/")
    return any(candidate.exists() for candidate in (
        target_path,
        target_path.with_name(target_path.name + ".mdx"),
        target_path.with_name(target_path.name + ".md"),
    ))


def find_problems(root: Path = REPO_ROOT) -> list[str]:
    problems: list[str] = []
    version = source_version(root)
    agents = builtin_agents(root)
    floor = python_floor(root)
    translations = _translations(root)
    docs = [rel for rel in FRONT_DOOR_DOCS if (root / rel).is_file()] + translations

    for rel in docs:
        text = _read(root, rel)
        for number, line in enumerate(text.splitlines(), 1):
            where = f"{rel}:{number}"
            for found in VERSION_RE.findall(line):
                if found != version and "docs/releases/" not in line:
                    problems.append(f"{where} mentions {found}; the source version is {version}. "
                                    "Link to the releases page or badges instead of restating another version.")
            for pattern in AGENT_COUNT_PATTERNS:
                for found in pattern.findall(line):
                    if int(found) != len(agents):
                        problems.append(f"{where} says {found} built-in agents; the code ships {len(agents)}.")
            for pattern in PYTHON_FLOOR_PATTERNS:
                for found in pattern.findall(line):
                    if int(found) != floor:
                        problems.append(f"{where} says Python 3.{found}; run_autoyou.sh requires 3.{floor}+.")
            for target in LINK_RE.findall(line) + HTML_SRC_RE.findall(line):
                for candidate in target.split(","):
                    candidate = candidate.strip().split(" ", 1)[0]
                    if candidate and not _resolves(root, rel, candidate):
                        problems.append(f"{where} links to missing {candidate}.")

    for path in sorted([*root.rglob("*.md"), *root.rglob("*.mdx")]):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(HISTORY_PREFIXES) or "/." in f"/{rel}" or "node_modules/" in rel \
                or rel.startswith(("build/", "output/", "vendor/")) or "/site-packages/" in rel:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if PRIVATE_REPO_RE.search(line):
                problems.append(f"{rel}:{number} links to the private autoyou-ai/AutoYou repository.")
            found = STALE_PHRASE_RE.search(line)
            if found:
                problems.append(f"{rel}:{number} contains the dated phrase {found.group(0)!r}.")

    catalog = _read(root, "autoyou_agents/README.md")
    for name in agents:
        if f"`{name}`" not in catalog:
            problems.append(f"autoyou_agents/README.md does not list {name}.")

    readme = _read(root, "README.md")
    for rel in translations:
        name = Path(rel).name
        if f"docs/readme/{name}" not in readme:
            problems.append(f"README.md language bar does not link {rel}.")

    requirements_doc = _read(root, "requirements/README.md")
    for path in sorted((root / "requirements").iterdir()):
        if path.suffix in {".txt", ".json"} and not path.name.startswith("."):
            if f"`{path.name}`" not in requirements_doc:
                problems.append(f"requirements/README.md does not describe {path.name}.")
    components = _module_assignment(root, "scripts/bootstrap_autoyou.py", "COMPONENT_REQUIREMENTS")
    for component, filename in sorted(components.items()):
        if not (root / "requirements" / filename).is_file():
            problems.append(f"bootstrap component {component!r} names missing requirements/{filename}.")
    return problems


def main() -> int:
    problems = find_problems()
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} public docs problem(s).", file=sys.stderr)
        return 1
    print("Public docs match the code.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
