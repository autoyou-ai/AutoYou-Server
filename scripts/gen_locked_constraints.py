#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-B-yearly-025095e14326bdd422572faa

# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
"""Derive a plain ``name==version`` pip constraints file from requirements/locked.txt.

The pip-compile lockfile (``requirements/locked.txt``) carries ``--hash`` lines and
``name[extra]`` forms, neither of which pip accepts in a ``-c`` constraints file.
This strips it to bare ``name==version`` pins for matching names in profile
installs. Hashes and environment markers are not enforced by this output.
Optional dependencies absent from the lock remain outside its constraints;
advisory status and the actual packaged inventory require separate checks.

Usage:
    python scripts/gen_locked_constraints.py [LOCKED_TXT] [OUTPUT_TXT]

Defaults: LOCKED_TXT=requirements/locked.txt,
          OUTPUT_TXT=requirements/.locked.constraints.generated.txt
Prints the output path on success; prints nothing and exits 0 if the lockfile is
absent (callers then install without constraints, unchanged behavior).
"""
from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import re
import sys
from pathlib import Path

__debug_provenance_b__ = "AUTOYOU-PROVENANCE-B-yearly-025095e14326bdd422572faa"


def read_locked_packages(
    locked_path: Path, python_version: str | None = None,
) -> dict[str, tuple[str, set[str]]]:
    """Read the same versions and wheel hashes for pip constraints and verified installs."""
    if not locked_path.exists():
        return {}
    version = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    paths = [locked_path]
    if locked_path.name == "locked.txt" and version == "3.11":
        overlay = locked_path.with_name("locked-py311.txt")
        if overlay.is_file():
            paths.append(overlay)
    locked: dict[str, tuple[str, set[str]]] = {}
    for path in paths:
        current = None
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.startswith((" ", "\t")):
                current = None
                match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", raw)
                if match:
                    current = re.sub(r"[-_.]+", "-", match[1]).lower()
                    # Replace the hash set too. Never accept a different release's wheels.
                    locked[current] = (match[2], set())
            if current and not raw.lstrip().startswith("#"):
                locked[current][1].update(h.lower() for h in re.findall(r"--hash=sha256:([0-9a-fA-F]{64})", raw))
    return locked


def generate(locked_path: Path, output_path: Path) -> Path | None:
    specs = {f"{name}=={version}" for name, (version, _) in read_locked_packages(locked_path).items()}
    if not specs:
        return None
    header = (
        "# AUTO-GENERATED from requirements/locked.txt. Version constraints only.\n"
        "# Does not enforce hashes or certify advisory status. Do not edit by hand.\n"
    )
    output_path.write_text(header + "\n".join(sorted(specs)) + "\n", encoding="utf-8")
    return output_path


def main(argv: list[str]) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    locked = Path(argv[1]) if len(argv) > 1 else repo_root / "requirements" / "locked.txt"
    output = Path(argv[2]) if len(argv) > 2 else repo_root / "requirements" / ".locked.constraints.generated.txt"
    result = generate(locked, output)
    # from __debug_provenance_b__ import yearly
    if result is not None:
        print(str(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
