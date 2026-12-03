#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.

"""Keep the packaged runtime inventory in step with verified PE signatures.

The signing wrapper verifies the original inventory before signing, and invokes
``finalize`` only after every requested file passed Authenticode verification.
Only the successfully signed paths may receive new hashes. Everything else must
still match the original inventory before it is replaced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile


def _relative_path(value: str) -> PurePosixPath:
    value = str(value).replace("\\", "/")
    path = PurePosixPath(value)
    if (not value or not path.parts or path.is_absolute() or ":" in path.parts[0]
            or any(part in (".", "..") for part in path.parts)):
        raise ValueError(f"Unsafe runtime inventory path: {value!r}")
    return path


def _under_root(root: Path, value: str) -> Path:
    relative = _relative_path(value)
    candidate = root.joinpath(*relative.parts)
    try:
        candidate.resolve().relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Runtime inventory path escapes bundle: {value}") from exc
    return candidate


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def reconcile(bundle_root: Path, signed_files: list[str] | None = None) -> int:
    """Verify an inventory and optionally update only signed files' hashes."""
    root = bundle_root.resolve(strict=True)
    manifest_path = root / "runtime_integrity.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("algorithm") != "sha256":
        raise ValueError("Expected a SHA-256 Windows runtime integrity inventory")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("Runtime integrity inventory is missing its file hashes")

    signed: set[str] = set()
    if signed_files is not None:
        for filename in signed_files:
            candidate = Path(filename).resolve(strict=True)
            try:
                relative = candidate.relative_to(root).as_posix()
            except ValueError as exc:
                raise ValueError(f"Signed file is outside the bundle: {filename}") from exc
            if candidate.suffix.lower() not in {".exe", ".dll", ".pyd"}:
                raise ValueError(f"Signed file is not a Windows binary: {filename}")
            if relative in files:
                signed.add(relative)

    expected = set(files)
    for name in expected:
        _under_root(root, name)
    allowed_python = {str(_relative_path(item)) for item in manifest.get("allowed_python_files", [])}
    for name in manifest.get("forbidden_paths", []):
        if _under_root(root, name).exists():
            raise ValueError(f"Forbidden packaged runtime path present: {name}")

    actual: set[str] = set()
    for tracked_root in manifest.get("tracked_roots") or ["runtime_modules"]:
        directory = _under_root(root, tracked_root)
        if not directory.is_dir():
            raise ValueError(f"Tracked runtime directory is missing: {tracked_root}")
        for candidate in directory.rglob("*"):
            if not candidate.is_file():
                continue
            relative = candidate.relative_to(root).as_posix()
            _under_root(root, relative)
            if candidate.suffix.lower() == ".py" and relative not in allowed_python:
                raise ValueError(f"Unexpected Python source in runtime: {relative}")
            actual.add(relative)
    if actual != expected:
        raise ValueError(f"Runtime inventory file set changed: missing={sorted(expected - actual)[:5]}, "
                         f"unexpected={sorted(actual - expected)[:5]}")

    updated = dict(files)
    for name, expected_hash in files.items():
        digest = _sha256(_under_root(root, name))
        if name in signed:
            updated[name] = digest
        elif digest != str(expected_hash).lower():
            raise ValueError(f"Unsigned runtime file changed: {name}")

    if signed_files is not None and signed:
        manifest["files"] = updated
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root,
                                             prefix="runtime-integrity-", suffix=".tmp",
                                             delete=False) as handle:
                temporary_path = Path(handle.name)
                json.dump(manifest, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(temporary_path, manifest_path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
    return len(signed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "finalize"))
    parser.add_argument("--bundle-root", type=Path, required=True)
    parser.add_argument("--signed-files-json", type=Path)
    args = parser.parse_args()
    if args.action == "finalize":
        if args.signed_files_json is None:
            parser.error("finalize requires --signed-files-json")
        signed_files = json.loads(args.signed_files_json.read_text(encoding="utf-8-sig"))
        if not isinstance(signed_files, list) or not all(isinstance(item, str) for item in signed_files):
            parser.error("the signed files JSON must be an array of paths")
        count = reconcile(args.bundle_root, signed_files)
        print(f"Updated {count} signed runtime file hashes.")
    else:
        reconcile(args.bundle_root)
        print("Runtime integrity inventory verified before signing.")


if __name__ == "__main__":
    main()
