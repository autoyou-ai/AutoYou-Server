"""Materialize pinned submodules and Git LFS files omitted from repository archives."""

from __future__ import annotations

import asyncio
import configparser
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit

import aiohttp

from . import git_lfs, source
from .public_https import DownloadError
from .source import ArchiveLocation, ArchiveUnavailable, BuildError, SourceTree


MAX_SUBMODULES = 24
MAX_SUBMODULE_DEPTH = 4
MAX_TREE_BYTES = 8 * 1024 * 1024
GITLAB_TREE_PAGE_SIZE = 100
COMMIT = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class Repository:
    host: str
    path: str

    def archive(self, commit: str) -> str:
        route = "commit" if self.host == "github.com" else "-/commit"
        return source.project_url(f"https://{self.host}/{self.path}/{route}/{commit}")[0]

    def lfs_object(self, commit: str, path: str) -> str:
        if self.host == "github.com":
            return f"https://media.githubusercontent.com/media/{self.path}/{commit}/{quote(path)}"
        project = quote(self.path, safe="")
        file = quote(path, safe="")
        return f"https://gitlab.com/api/v4/projects/{project}/repository/files/{file}/raw?ref={commit}&lfs=true"


def _archive_repository(url: str) -> Repository | None:
    credentials = source._archive_credentials(url)
    if not credentials:
        return None
    endpoint, token_variable, _ = credentials
    parts = urlsplit(endpoint).path.split("/")
    if token_variable == source.GITHUB_TOKEN_ENV:
        return Repository("github.com", "/".join(parts[2:4]))
    return Repository("gitlab.com", unquote(parts[4]))


def _submodule_repository(parent: Repository, remote: str) -> Repository:
    if remote.startswith(("./", "../")):
        remote = urljoin(f"https://{parent.host}/{parent.path}.git/", remote)
    else:
        remote = re.sub(r"^(?:ssh://git@|git@)(github\.com|gitlab\.com)[:/]", r"https://\1/", remote)
        if remote.startswith("git://"):
            remote = "https://" + remote.removeprefix("git://")
    url = source.https_url(remote)
    parts = url.path.strip("/").removesuffix(".git").split("/")
    if (url.query or url.hostname not in {"github.com", "gitlab.com"}
            or (len(parts) != 2 if url.hostname == "github.com" else len(parts) < 2)
            or any(not re.fullmatch(source.REPO_COMPONENT, part) for part in parts)):
        raise BuildError("Submodules need public GitHub or GitLab repository URLs. You can also upload an initialized checkout.")
    return Repository(url.hostname, "/".join(parts))


def _submodules(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    config = configparser.ConfigParser(
        interpolation=None, delimiters=("=",), inline_comment_prefixes=("#", ";"),
        allow_no_value=True, empty_lines_in_values=False,
    )
    try:
        with path.open("rb") as stream:
            text = stream.read(source.MAX_METADATA_BYTES + 1)
        if len(text) > source.MAX_METADATA_BYTES:
            raise BuildError("The project's .gitmodules file exceeds the metadata limit.")
        config.read_string("\n".join(line.lstrip() for line in text.decode("utf-8-sig").splitlines()))
    except (configparser.Error, UnicodeError) as exc:
        raise BuildError("The project has an invalid .gitmodules file.") from exc
    result = {}
    for section in config.sections():
        if not re.fullmatch(r'submodule ".+"', section, re.IGNORECASE):
            continue
        name = config[section].get("path") or ""
        remote = config[section].get("url") or ""
        name = name.strip().removeprefix('"').removesuffix('"')
        remote = remote.strip().removeprefix('"').removesuffix('"')
        if not name or not remote or name in result:
            raise BuildError("Submodule paths and repository URLs must be present and distinct.")
        if any(part.casefold() in source.OMIT_DIRS for part in source.relative_parts(name)):
            raise BuildError("A submodule is inside a reserved project directory.")
        result[name] = remote
    return result


async def _read_tree(get, url: str, headers: dict[str, str] | None, *, missing_ok: bool = False):
    async with get(url, headers=headers) as response:
        if missing_ok and response.status == 404:
            return None
        if response.status != 200:
            raise BuildError(f"Could not read the repository's pinned submodules (HTTP {response.status}).")
        payload = bytearray()
        async for chunk in response.chunks(64 * 1024):
            payload.extend(chunk)
            if len(payload) > MAX_TREE_BYTES:
                raise BuildError("The repository tree exceeds the submodule metadata limit.")
    try:
        return json.loads(payload)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise BuildError("The repository returned invalid submodule metadata.") from exc


def _pins(entries, paths: set[str], commit_key: str) -> dict[str, str]:
    if not isinstance(entries, list):
        raise BuildError("The repository returned invalid submodule metadata.")
    result = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("mode") != "160000":
            continue
        name, commit = entry.get("path"), entry.get(commit_key)
        if isinstance(name, str) and name in paths:
            if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
                raise BuildError("A submodule has an invalid pinned commit.")
            result[name] = commit
    return result


async def _pinned_submodules(
    repository: Repository, commit: str, paths: set[str], headers: dict[str, str] | None,
) -> dict[str, str]:
    async with source.open_public_https(max_bytes=MAX_TREE_BYTES, seconds=45) as get:
        if repository.host == "github.com":
            url = f"https://api.github.com/repos/{repository.path}/git/trees/{commit}?recursive=1"
            data = await _read_tree(get, url, headers)
            if not isinstance(data, dict) or data.get("truncated"):
                raise BuildError("Could not read the complete GitHub tree for the pinned submodules.")
            return _pins(data.get("tree"), paths, "sha")
        url = f"https://gitlab.com/api/v4/projects/{quote(repository.path, safe='')}/repository/tree"
        directories = defaultdict(set)
        for path in paths:
            directories[path.rpartition("/")[0]].add(path)
        pins = {}
        for directory, entries in sorted(directories.items()):
            for page in range(1, source.MAX_FILES // GITLAB_TREE_PAGE_SIZE + 2):
                params = {"ref": commit, "per_page": GITLAB_TREE_PAGE_SIZE, "page": page}
                if directory:
                    params["path"] = directory
                data = await _read_tree(get, f"{url}?{urlencode(params)}", headers, missing_ok=bool(directory))
                if data is None:
                    break
                pins.update(_pins(data, entries, "id"))
                if entries <= pins.keys() or len(data) < GITLAB_TREE_PAGE_SIZE:
                    break
        return pins


def _commit_from_archive(archive: Path) -> str:
    with zipfile.ZipFile(archive) as package:
        comment = package.comment
    if not re.fullmatch(rb"[a-f0-9]{40}", comment):
        raise BuildError("The repository archive does not identify its exact commit for dependency import.")
    return comment.decode("ascii")


def _extract_submodule(archive: Path, tree: SourceTree, location: Path, commit: str) -> None:
    mount = location.relative_to(tree.root).as_posix()
    tree.entry(mount, 0, directory=True)
    if any(location.iterdir()):
        raise BuildError("A pinned submodule would replace files already in the project.")
    with zipfile.ZipFile(archive) as package:
        if package.comment != commit.encode("ascii") or not package.infolist():
            raise BuildError("The submodule archive did not match its pinned commit.")
        source.extract_zip(package, tree, mount=mount)


async def _download_selection(locations: list[ArchiveLocation], archive: Path) -> tuple[ArchiveLocation, dict | None]:
    try:
        async with asyncio.timeout(180):
            for index, location in enumerate(locations):
                try:
                    return location, await source.download_archive(location.url, archive)
                except ArchiveUnavailable as exc:
                    if exc.status != 404 or index + 1 == len(locations):
                        raise
    except TimeoutError as exc:
        raise BuildError("Could not download the project archive from its public HTTPS host.") from exc
    raise BuildError("The repository link has no archive location.")


def _workspace_scope(root: Path, directory: Path) -> tuple[Path, str]:
    from .plan import detect_plan

    if directory.is_dir() and not (directory / "autoyou.app.json").is_file():
        for ancestor in directory.parents:
            if not ancestor.is_relative_to(root):
                break
            member = directory.relative_to(ancestor).as_posix()
            if detect_plan(ancestor, workspace_member=member):
                return ancestor, member
    return directory, ""


async def stage_project_url(
    locations: list[ArchiveLocation], archive: Path, destination: Path,
) -> tuple[Path, str]:
    location, headers = await _download_selection(locations, archive)
    tree = await asyncio.to_thread(source.extract_archive, archive, destination)
    repository = _archive_repository(location.url)
    root = source.project_root(destination)
    if repository is None:
        return root, ""
    directory = root.joinpath(*source.relative_parts(location.directory)) if location.directory else root
    build_root, member = (await asyncio.to_thread(_workspace_scope, root, directory)) if location.directory else (root, "")
    try:
        async with asyncio.timeout(180):
            await _stage_dependencies(tree, root, repository, archive, headers, scope=build_root if location.directory else None)
    except (aiohttp.ClientError, DownloadError, TimeoutError) as exc:
        raise BuildError("Could not download the project's pinned dependencies over HTTPS.") from exc
    except (zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError) as exc:
        raise BuildError("Could not extract a pinned submodule archive.") from exc
    if location.directory and (directory.relative_to(destination).as_posix(), True) not in tree.paths.values():
        raise BuildError("The linked project folder does not exist at this repository ref. Open its folder page and copy that URL.")
    return build_root, member


async def _stage_lfs(
    tree: SourceTree, directory: Path, repository: Repository, commit: str, pointers: list[git_lfs.LFSPointer],
    download: Path, remaining_bytes: int, headers: dict[str, str] | None,
) -> int:
    # GitHub's public media host does not receive repository credentials.
    asset_headers = headers if repository.host == "gitlab.com" else None
    async with source.open_public_https(max_bytes=remaining_bytes, seconds=180) as get:
        for pointer in pointers:
            name = pointer.path.relative_to(directory).as_posix()
            project_size = tree.size - pointer.pointer_size + pointer.size
            if pointer.size > remaining_bytes or project_size > source.MAX_SOURCE_BYTES:
                raise BuildError(f"Git LFS object {name} exceeds the remaining 256 MB project import allowance.")
            download.unlink(missing_ok=True)
            try:
                status = await source.fetch_download(
                    get, repository.lfs_object(commit, name), download, asset_headers, pointer.size,
                    limit_message="The Git LFS object exceeded its declared size.",
                )
                if status != 200:
                    raise BuildError(f"The provider returned HTTP {status}. Upload an initialized checkout if the file is private or hosted elsewhere.")
                await asyncio.to_thread(pointer.verify, download)
                download.replace(pointer.path)
                tree.size = project_size
                remaining_bytes -= pointer.size
            except BuildError as exc:
                raise BuildError(f"Could not import Git LFS object {name}. {exc}") from exc
            finally:
                download.unlink(missing_ok=True)
    return remaining_bytes


async def _stage_dependencies(
    tree: SourceTree, root: Path, repository: Repository, archive: Path, headers: dict[str, str] | None,
    *, scope: Path | None = None,
) -> None:
    pending = [(root, repository, "", 0, headers)]
    remaining_bytes = source.MAX_SOURCE_BYTES - archive.stat().st_size
    download = archive.with_name("submodule-download.bin")
    count = 0
    while pending:
        directory, parent, revision, depth, parent_headers = pending.pop()
        modules = await asyncio.to_thread(_submodules, directory / ".gitmodules")
        descendant = scope if scope is not None and scope != directory and scope.is_relative_to(directory) else None
        if descendant is not None:
            modules = {name: remote for name, remote in modules.items()
                       if (path := directory.joinpath(*name.split("/"))).is_relative_to(descendant)
                       or descendant.is_relative_to(path)}
        pointers = await asyncio.to_thread(git_lfs.pointers, directory, descendant)
        if not modules and not pointers:
            continue
        if not revision:
            revision = await asyncio.to_thread(_commit_from_archive, archive)
        if pointers:
            remaining_bytes = await _stage_lfs(
                tree, directory, parent, revision, pointers, archive.with_name("lfs-download.bin"),
                remaining_bytes, parent_headers,
            )
        if not modules:
            continue
        pins = await _pinned_submodules(parent, revision, set(modules), parent_headers)
        if pins and (depth >= MAX_SUBMODULE_DEPTH or count + len(pins) > MAX_SUBMODULES):
            raise BuildError("The project exceeds the pinned submodule count or nesting limit.")
        count += len(pins)
        for name, pin in sorted(pins.items()):
            child = _submodule_repository(parent, modules[name])
            location = directory.joinpath(*name.split("/"))
            download.unlink(missing_ok=True)
            try:
                # A repository can name other repositories in its metadata.
                # Only the root URL came from the owner and can use a token.
                await source.download_archive(
                    child.archive(pin), download, allow_credentials=False, max_bytes=remaining_bytes,
                )
                remaining_bytes -= download.stat().st_size
                await asyncio.to_thread(_extract_submodule, download, tree, location, pin)
            except BuildError as exc:
                raise BuildError(f"Could not import submodule {location.relative_to(root).as_posix()}. {exc}") from exc
            finally:
                download.unlink(missing_ok=True)
            pending.append((location, child, pin, depth + 1, None))
