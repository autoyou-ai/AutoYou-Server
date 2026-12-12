"""Find tracked Git LFS pointers and retrieve verified Git LFS objects."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import unquote

from . import source
from .source import MAX_METADATA_BYTES, BuildError, is_runtime_entry


POINTER_LIMIT = 1024
GITHUB_BATCH_SIZE = 32
LFS_MEDIA_TYPE = "application/vnd.git-lfs+json"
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


async def github_downloads(
    repository: str, pointers: list[LFSPointer], authorization: str,
) -> dict[str, tuple[str, dict[str, str]]]:
    token = authorization.removeprefix("Bearer ")
    if (token == authorization or not token
            or not re.fullmatch(rf"{source.REPO_COMPONENT}/{source.REPO_COMPONENT}", repository)):
        raise BuildError("GitHub Git LFS requires a credential for the selected repository.")
    objects = {}
    for pointer in pointers:
        if objects.setdefault(pointer.oid, pointer.size) != pointer.size:
            raise BuildError("The project contains conflicting sizes for the same Git LFS object.")
    basic = base64.b64encode(f"x-access-token:{token}".encode("ascii")).decode("ascii")
    headers = {"Accept": LFS_MEDIA_TYPE, "Content-Type": LFS_MEDIA_TYPE, "Authorization": f"Basic {basic}"}
    body = {
        "operation": "download", "transfers": ["basic"],
        "objects": [{"oid": oid, "size": size} for oid, size in objects.items()],
    }
    url = f"https://github.com/{repository}.git/info/lfs/objects/batch"
    async with source.open_public_https(max_bytes=MAX_METADATA_BYTES, seconds=30) as request:
        # The repository credential is used only for this exact batch endpoint.
        async with request(url, headers=headers, json_body=body) as response:
            if response.status != 200:
                raise BuildError(
                    f"GitHub Git LFS returned HTTP {response.status}. "
                    "Check the repository token's read access or upload an initialized checkout."
                )
            if (response.content_length or 0) > MAX_METADATA_BYTES:
                raise BuildError("GitHub Git LFS download metadata exceeds the import limit.")
            payload = bytearray()
            async for chunk in response.chunks(16 * 1024):
                payload.extend(chunk)
                if len(payload) > MAX_METADATA_BYTES:
                    raise BuildError("GitHub Git LFS download metadata exceeds the import limit.")
    try:
        result = json.loads(payload)
    except (ValueError, RecursionError) as exc:
        raise BuildError("GitHub returned invalid Git LFS download metadata.") from exc
    if (not isinstance(result, dict) or result.get("transfer", "basic") != "basic"
            or result.get("hash_algo", "sha256") != "sha256" or not isinstance(result.get("objects"), list)):
        raise BuildError("GitHub returned invalid Git LFS download metadata.")

    downloads = {}
    for item in result["objects"]:
        oid = item.get("oid") if isinstance(item, dict) else None
        if not isinstance(oid, str) or oid not in objects or oid in downloads:
            raise BuildError("GitHub did not return the requested Git LFS objects.")
        if type(item.get("size")) is not int or item["size"] != objects[oid]:
            raise BuildError("GitHub reported a different size for a pinned Git LFS object.")
        actions = item.get("actions")
        action = actions.get("download") if isinstance(actions, dict) else None
        href = action.get("href") if isinstance(action, dict) else None
        if not isinstance(href, str) or "error" in item:
            raise BuildError("A pinned Git LFS object is unavailable on GitHub. Upload an initialized checkout.")
        try:
            source.https_url(href)
        except BuildError as exc:
            raise BuildError("GitHub returned an invalid Git LFS download URL.") from exc
        decoded_href = unquote(href)
        if token in decoded_href or basic in decoded_href:
            raise BuildError("GitHub returned an invalid Git LFS download URL.")
        raw_headers = action.get("header", {})
        if not isinstance(raw_headers, dict):
            raise BuildError("GitHub returned invalid Git LFS download headers.")
        download_headers = {}
        for key, value in raw_headers.items():
            name = key.lower()
            if name not in {"authorization", "accept"}:
                continue
            if (name in download_headers or not isinstance(value, str) or not re.fullmatch(r"[ -~]{1,4096}", value)
                    or token in value or basic in value):
                raise BuildError("GitHub returned invalid Git LFS download headers.")
            download_headers[name] = value
        downloads[oid] = (href, download_headers)
    if downloads.keys() != objects.keys():
        raise BuildError("GitHub did not return the requested Git LFS objects.")
    return downloads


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
