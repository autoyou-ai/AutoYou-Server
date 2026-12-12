"""Recover a selected folder when a GitHub repository archive exceeds import limits."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote

from . import source
from .source import BuildError, ImportLimitError, SourceTree


GIT_SHA = re.compile(r"[a-f0-9]{40}")
MAX_TREE_BYTES = 8 * 1024 * 1024
RAW_MEDIA = "application/vnd.github.raw+json"
JSON_HEADERS = {"Accept": "application/vnd.github+json"}
NOT_FOUND = "The linked project folder does not exist at this repository ref. Open its folder page and copy that URL."


@dataclass(frozen=True)
class FolderSnapshot:
    tree: SourceTree
    commit: str
    pins: dict[str, str]
    headers: dict[str, str] | None


async def _metadata(get, url: str, headers: dict[str, str] | None) -> tuple[int, dict]:
    async with get(url, headers=headers or JSON_HEADERS) as response:
        if response.status != 200:
            return response.status, {}
        if (response.content_length or 0) > MAX_TREE_BYTES:
            raise ImportLimitError("The selected GitHub folder exceeds the Git metadata limit.")
        data = bytearray()
        async for chunk in response.chunks(64 * 1024):
            data.extend(chunk)
            if len(data) > MAX_TREE_BYTES:
                raise ImportLimitError("The selected GitHub folder exceeds the Git metadata limit.")
    try:
        document = json.loads(data)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise BuildError("GitHub returned invalid Git metadata for the selected folder.") from exc
    if not isinstance(document, dict):
        raise BuildError("GitHub returned invalid Git metadata for the selected folder.")
    return 200, document


def _sha(value: object) -> str:
    if not isinstance(value, str) or not GIT_SHA.fullmatch(value):
        raise BuildError("GitHub did not identify an exact Git object for the selected folder.")
    return value


async def _resolve_ref(get, api: str, ref: str) -> tuple[str, str, dict[str, str] | None]:
    if ref.startswith(("refs/heads/", "refs/tags/")):
        ref = ref.removeprefix("refs/")
    url = api + "/commits/" + quote(ref, safe="") + "?per_page=1"
    headers = None
    status, document = await _metadata(get, url, headers)
    if status in {401, 403, 404}:
        headers = source.repository_auth_headers(source.GITHUB_TOKEN_ENV, JSON_HEADERS)
        if headers is not None:
            status, document = await _metadata(get, url, headers)
    if status != 200:
        raise BuildError(f"Could not resolve the selected GitHub folder's commit (HTTP {status}).")
    details = document.get("commit")
    tree = details.get("tree") if isinstance(details, dict) else None
    commit = _sha(document.get("sha"))
    if GIT_SHA.fullmatch(ref.lower()) and commit != ref.lower():
        raise BuildError("GitHub did not return the requested pinned commit.")
    return commit, _sha(tree.get("sha") if isinstance(tree, dict) else None), headers


async def _tree(get, api: str, oid: str, headers: dict[str, str] | None, *, recursive: bool = False) -> dict[str, dict]:
    url = api + "/git/trees/" + oid + ("?recursive=1" if recursive else "")
    status, document = await _metadata(get, url, headers)
    if status != 200:
        raise BuildError(f"Could not read the selected GitHub folder's tree (HTTP {status}).")
    if document.get("truncated"):
        raise ImportLimitError("The selected GitHub folder exceeds GitHub's tree limit.")
    entries = document.get("tree")
    if document.get("sha") != oid or not isinstance(entries, list):
        raise BuildError("GitHub did not return the requested folder tree.")
    result = {}
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or path in result or (not recursive and "/" in path):
            raise BuildError("GitHub returned invalid or duplicate paths in the folder tree.")
        result[path] = entry
    return result


async def _blob(get, api: str, raw: str, name: str, target: Path, entry: dict,
                headers: dict[str, str] | None) -> None:
    oid, size = _sha(entry.get("sha")), entry["size"]
    limit_message = "A GitHub folder file exceeded its declared Git blob size."

    async def fetch(url: str, request_headers: dict[str, str] | None) -> tuple[int, bool]:
        digest = hashlib.sha1(f"blob {size}\0".encode("ascii"), usedforsecurity=False)
        status = await source.fetch_download(get, url, target, request_headers, size, limit_message=limit_message,
                                             on_chunk=digest.update)
        return status, status == 200 and target.stat().st_size == size and digest.hexdigest() == oid

    if headers is None and entry["mode"] != "120000":
        # Serve public files from GitHub's raw host without spending a REST request per file.
        try:
            _, verified = await fetch(raw + quote(name), None)
        except ImportLimitError:
            verified = False
        if verified:
            return
        # A raw response can differ from the Git blob, for example for a Git LFS asset.
        target.unlink(missing_ok=True)
    blob_headers = {**(headers or {}), "Accept": RAW_MEDIA}
    status, verified = await fetch(api + "/git/blobs/" + oid, blob_headers)
    if status != 200:
        raise BuildError(f"Could not download a file in the selected GitHub folder (HTTP {status}).")
    if not verified:
        raise BuildError("A file in the selected GitHub folder did not match its pinned Git blob.")


async def _descendants(get, api: str, oid: str, prefix: str, headers: dict[str, str] | None) -> dict[str, dict]:
    pending = [(prefix, oid)]
    entries = {}
    while pending:
        parent, oid = pending.pop()
        recursive = True
        try:
            children = await _tree(get, api, oid, headers, recursive=True)
        except ImportLimitError:
            recursive = False
            children = await _tree(get, api, oid, headers)
        for name, entry in children.items():
            if any(part.casefold() in source.OMIT_DIRS for part in name.split("/")):
                continue
            name = parent + name
            source.relative_parts(name)
            entries[name] = entry
            if len(entries) > source.MAX_FILES:
                raise ImportLimitError("The selected GitHub folder exceeds the project entry limit.")
            if not recursive and entry.get("mode") == "040000" and entry.get("type") == "tree":
                pending.append((name + "/", _sha(entry.get("sha"))))
    return entries


async def _folder_entries(get, api: str, oid: str, directory: str,
                          headers: dict[str, str] | None) -> dict[str, dict]:
    entries = {}
    prefix = ""
    for part in source.relative_parts(directory):
        children = await _tree(get, api, oid, headers)
        metadata = (".gitmodules", ".gitattributes") if not prefix else (".gitattributes",)
        for name in metadata:
            if name in children:
                entries[prefix + name] = children[name]
        child = children.get(part)
        if not child:
            raise BuildError(NOT_FOUND)
        prefix += part + "/"
        if prefix == directory + "/" and child.get("mode") == "160000":
            entries[directory] = child
            return entries
        if child.get("mode") != "040000" or child.get("type") != "tree":
            raise BuildError(NOT_FOUND)
        oid = _sha(child.get("sha"))
    entries.update(await _descendants(get, api, oid, prefix, headers))
    return entries


async def _write_files(get, api: str, raw: str, tree: SourceTree, entries: dict[str, dict],
                       headers: dict[str, str] | None, temporary: Path) -> dict[str, str]:
    pins = {}
    files = []
    for name, entry in entries.items():
        source.relative_parts(name)
        mode, kind = entry.get("mode"), entry.get("type")
        if (mode, kind) in (("040000", "tree"), ("160000", "commit")):
            tree.entry("checkout/" + name, 0, directory=True)
            if kind == "commit":
                pins[name] = _sha(entry.get("sha"))
            continue
        size = entry.get("size")
        if kind != "blob" or mode not in ("100644", "100755", "120000") or type(size) is not int or size < 0:
            raise BuildError("GitHub returned an invalid file for the selected folder.")
        if mode == "120000":
            if size > 512:
                raise BuildError("The selected GitHub folder contains a link or special file.")
            target = temporary / f"link-{len(files)}"
        else:
            target = tree.entry("checkout/" + name, size)
        files.append((name, target, entry))
    if len(files) + len(pins) > source.MAX_FILES:
        raise ImportLimitError("The selected GitHub folder exceeds the project entry limit.")

    async def write(name: str, target: Path, entry: dict) -> None:
        await _blob(get, api, raw, name, target, entry, headers)
        if entry["mode"] == "120000":
            link = target.read_text(encoding="utf-8", errors="replace")
            if not source._ignored_skill_link(name, link):
                raise BuildError("The selected GitHub folder contains a link or special file.")
        elif entry["mode"] == "100755" and sys.platform != "win32":
            target.chmod(0o755)

    for start in range(0, len(files), 4):
        # Wait for this bounded batch before removing a failed snapshot's temporary files.
        results = await asyncio.gather(*(write(*item) for item in files[start:start + 4]), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
    return pins


async def stage_folder(repository: str, ref: str, directory: str, destination: Path) -> FolderSnapshot:
    api = "https://api.github.com/repos/" + repository
    with tempfile.TemporaryDirectory(prefix="github-folder-", dir=destination.parent) as work:
        temporary = Path(work)
        tree = SourceTree(temporary / "source")
        tree.entry("checkout/" + directory, 0, directory=True)
        async with source.open_public_https(max_bytes=max(MAX_TREE_BYTES, source.MAX_SOURCE_BYTES), seconds=45) as get:
            commit, oid, headers = await _resolve_ref(get, api, unquote(ref))
            entries = await _folder_entries(get, api, oid, directory, headers)
            raw = f"https://raw.githubusercontent.com/{repository}/{commit}/"
            pins = await _write_files(get, api, raw, tree, entries, headers, temporary)
        tree.root.rename(destination)
        tree.root = destination
    return FolderSnapshot(tree, commit, pins, headers)
