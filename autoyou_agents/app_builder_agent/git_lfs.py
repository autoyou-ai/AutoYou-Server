"""Find tracked Git LFS pointers and verify their downloaded objects."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .source import MAX_METADATA_BYTES, BuildError, is_runtime_entry


POINTER_LIMIT = 1024
VERSIONS = {
    b"version https://git-lfs.github.com/spec/v1",
    b"version https://hawser.github.com/spec/v1",
    b"version http://git-media.io/v/2",
}


@dataclass(frozen=True)
class LFSPointer:
    path: Path
    oid: str
    size: int
    pointer_size: int

    def verify(self, download: Path) -> None:
        with download.open("rb") as stream:
            if download.stat().st_size != self.size or hashlib.file_digest(stream, "sha256").hexdigest() != self.oid:
                raise BuildError("The Git LFS object did not match the size and SHA-256 recorded in the repository.")


def _attributes(path: Path) -> list[list[str]]:
    if not path.is_file():
        return []
    with path.open("rb") as stream:
        raw = stream.read(MAX_METADATA_BYTES + 1)
    if len(raw) > MAX_METADATA_BYTES:
        raise BuildError("A .gitattributes file exceeds the metadata limit.")
    lines = []
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            tokens = shlex.split(line)
        except ValueError:
            continue
        if len(tokens) > 1:
            lines.append(tokens)
    return lines


def _filter(tokens: list[str], macros: dict[str, bool]) -> bool | None:
    for token in reversed(tokens):
        if token in {"filter", "-filter", "!filter"} or token.startswith("filter="):
            return token == "filter=lfs"
        if token in macros:
            return macros[token]
    return None


def _matches(pattern: str, parts: tuple[str, ...]) -> bool:
    if pattern.endswith("/") or pattern.startswith(("!", "[attr]")):
        return False
    if "/" not in pattern:
        return fnmatchcase(parts[-1], pattern)
    sections = pattern.removeprefix("/").split("/")
    positions = {0}
    for index, section in enumerate(sections):
        if not positions:
            break
        if section == "**":
            # A trailing /** selects descendants. An internal ** can match no directory.
            positions = set(range(min(positions) + (index == len(sections) - 1), len(parts) + 1))
        else:
            positions = {n + 1 for n in positions if n < len(parts) and fnmatchcase(parts[n], section)}
    return len(parts) in positions


def _tracked(path: Path, rules: dict[Path, list[tuple[str, bool]]]) -> bool:
    for parent in path.parents:
        if parent not in rules:
            break
        parts = path.relative_to(parent).parts
        for pattern, uses_lfs in reversed(rules[parent]):
            if _matches(pattern, parts):
                return uses_lfs
    return False


def _pointer(path: Path, root: Path) -> LFSPointer | None:
    with path.open("rb") as stream:
        raw = stream.read(POINTER_LIMIT)
    rows = raw.splitlines()
    if not rows or rows[0] not in VERSIONS or len(raw) >= POINTER_LIMIT:
        return None
    data = {}
    for line in rows[1:]:
        key, separator, value = line.partition(b" ")
        if not separator or not re.fullmatch(rb"[a-z0-9.-]+", key) or key in data:
            raise BuildError(f"Invalid Git LFS pointer at {path.relative_to(root).as_posix()}.")
        data[key] = value
    if any(key.startswith(b"ext-") for key in data):
        raise BuildError(f"Git LFS extensions require an initialized checkout for {path.relative_to(root).as_posix()}.")
    oid = re.fullmatch(rb"sha256:([a-f0-9]{64})", data.get(b"oid", b""))
    size = re.fullmatch(rb"0|[1-9][0-9]{0,18}", data.get(b"size", b""))
    if not oid or not size:
        raise BuildError(f"Invalid Git LFS pointer at {path.relative_to(root).as_posix()}.")
    return LFSPointer(path, oid[1].decode("ascii"), int(size[0]), len(raw))


def pointers(root: Path, scope: Path | None = None) -> list[LFSPointer]:
    root_attributes = _attributes(root / ".gitattributes")
    macros = {}
    for pattern, *tokens in root_attributes:
        if pattern.startswith("[attr]") and (value := _filter(tokens, {})) is not None:
            macros[pattern.removeprefix("[attr]")] = value
    rules = {}
    result = []
    for parent, dirs, files in os.walk(root, followlinks=False):
        directory = Path(parent)
        dirs[:] = sorted(name for name in dirs if is_runtime_entry(name))
        attributes = root_attributes if directory == root else _attributes(directory / ".gitattributes")
        rules[directory] = [
            (pattern, value) for pattern, *tokens in attributes
            if not pattern.startswith("[attr]") and (value := _filter(tokens, macros)) is not None
        ]
        if scope is not None and directory != scope and scope.is_relative_to(directory):
            # Walk the selected branch of the tree and keep its inherited rules.
            dirs[:] = [name for name in dirs if scope.is_relative_to(directory / name)]
            continue
        for name in sorted(files):
            path = directory / name
            if (is_runtime_entry(name) and _tracked(path, rules) and 0 < path.stat().st_size < POINTER_LIMIT
                    and (item := _pointer(path, root)) is not None):
                result.append(item)
    return result
