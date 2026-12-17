# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""The public front-door docs must restate the facts the code ships."""

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License (see LICENSE)"

from pathlib import Path

from scripts import check_public_docs as docs


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_repository_docs_match_the_code():
    assert docs.find_problems() == []


def test_stale_facts_are_reported(tmp_path):
    _write(tmp_path, "VERSION", "81.9.0\n")
    _write(tmp_path, "run_autoyou.sh", 'echo "[ERROR] Python 3.11+ is required."\n')
    _write(tmp_path, "autoyou_agents/shared_tools/agent_install_registry.py",
           'DEFAULT_AGENT_INSTALL_STATES: dict = {"notes_agent": True, "tasks_agent": False}\n')
    _write(tmp_path, "autoyou_agents/notes_agent/agent.py", "")
    _write(tmp_path, "autoyou_agents/tasks_agent/agent.py", "")
    _write(tmp_path, "autoyou_agents/README.md", "### 3 built-in specialists\n\n`notes_agent`\n")
    _write(tmp_path, "README.md",
           "Python 3.10 or newer. Published 81.7.0, as checked on Monday. [Guide](docs/missing.md)\n"
           "See github.com/autoyou-ai/AutoYou for the adapter.\n")
    _write(tmp_path, "requirements/README.md", "`base.txt`\n")
    _write(tmp_path, "requirements/base.txt", "")
    _write(tmp_path, "requirements/voice.txt", "")
    _write(tmp_path, "scripts/bootstrap_autoyou.py",
           'COMPONENT_REQUIREMENTS = {"base": "base.txt", "legacy": "legacy.txt"}\n')
    (tmp_path / "docs" / "readme").mkdir(parents=True)

    problems = "\n".join(docs.find_problems(tmp_path))

    assert "mentions 81.7.0; the source version is 81.9.0" in problems
    assert "says 3 built-in agents; the code ships 2" in problems
    assert "says Python 3.10; run_autoyou.sh requires 3.11+" in problems
    assert "dated phrase 'as checked on'" in problems
    assert "links to missing docs/missing.md" in problems
    assert "private autoyou-ai/AutoYou repository" in problems
    assert "does not list tasks_agent" in problems
    assert "does not describe voice.txt" in problems
    assert "names missing requirements/legacy.txt" in problems
