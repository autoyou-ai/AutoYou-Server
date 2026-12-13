"""Materialize pinned submodules and Git LFS files omitted from repository archives."""

from __future__ import annotations

import asyncio
import configparser
import json
import os
import re
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit

import aiohttp

from . import git_lfs, github_snapshot, source
from .public_https import DownloadError
from .source import ArchiveLocation, ArchiveUnavailable, BuildError, ImportLimitError, SourceTree


MAX_SUBMODULES = 24
MAX_SUBMODULE_DEPTH = 4
MAX_TREE_BYTES = 8 * 1024 * 1024
GITLAB_TREE_PAGE_SIZE = 100
SUBMODULE_ACCESS_ENV = "AUTOYOU_APP_BUILDER_SUBMODULE_ACCESS"
COMMIT = re.compile(r"[a-f0-9]{40}")


@dataclass(frozen=True)
class Repository:
    host: str
    path: str

    @property
    def access_key(self) -> tuple[str, str]:
        return self.host, self.path.lower() if self.host == "github.com" else self.path

    def archive(self, commit: str) -> str:
        route = "commit" if self.host == "github.com" else "-/commit"
        return source.project_url(f"https://{self.host}/{self.path}/{route}/{commit}")[0]

    def lfs_object(self, commit: str, path: str) -> str:
        if self.host == "github.com":
            return f"https://media.githubusercontent.com/media/{self.path}/{commit}/{quote(path)}"
        return self.gitlab_file(commit, path) + "&lfs=true"

    def gitlab_file(self, commit: str, path: str) -> str:
        project = quote(self.path, safe="")
        file = quote(path, safe="")
        return f"https://gitlab.com/api/v4/projects/{project}/repository/files/{file}/raw?ref={commit}"


def _archive_repository(url: str) -> Repository | None:
    credentials = source._archive_credentials(url)
    if not credentials:
        return None
    endpoint, token_variable, _ = credentials
    parts = urlsplit(endpoint).path.split("/")
    if token_variable == source.GITHUB_TOKEN_ENV:
        return Repository("github.com", "/".join(parts[2:4]))
    return Repository("gitlab.com", unquote(parts[4]))


def _repository_url(remote: str) -> Repository:
    url = source.https_url(remote)
    parts = url.path.strip("/").removesuffix(".git").split("/")
    if (url.query or url.hostname not in {"github.com", "gitlab.com"}
            or (len(parts) != 2 if url.hostname == "github.com" else len(parts) < 2)
            or any(not re.fullmatch(source.REPO_COMPONENT, part) for part in parts)):
        raise BuildError("Submodules need GitHub or GitLab repository URLs. You can also upload an initialized checkout.")
    return Repository(url.hostname, "/".join(parts))


def _submodule_repository(parent: Repository, remote: str) -> Repository:
    if remote.startswith(("./", "../")):
        remote = urljoin(f"https://{parent.host}/{parent.path}.git/", remote)
    else:
        remote = re.sub(r"^(?:ssh://git@|git@)(github\.com|gitlab\.com)[:/]", r"https://\1/", remote)
        if remote.startswith("git://"):
            remote = "https://" + remote.removeprefix("git://")
    return _repository_url(remote)


def _authorized_submodules(root: Repository) -> set[tuple[str, str]]:
    raw = os.getenv(SUBMODULE_ACCESS_ENV, "").strip()
    allowed = set()
    if not raw:
        return allowed
    try:
        if len(raw) > source.MAX_METADATA_BYTES:
            raise ValueError
        document = json.loads(raw)
        if not isinstance(document, dict):
            raise ValueError
        for url, dependencies in document.items():
            if not isinstance(dependencies, list) or any(not isinstance(child, str) for child in dependencies):
                raise ValueError
            parent = _repository_url(url)
            children = {_repository_url(child).access_key for child in dependencies}
            if parent.access_key == root.access_key:
                allowed.update(children)
    except (ValueError, RecursionError) as exc:
        raise BuildError(f"{SUBMODULE_ACCESS_ENV} must map HTTPS repository URLs to lists of permitted HTTPS repository URLs.") from exc
    return allowed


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


def _gitlab_directory_archive(location: ArchiveLocation) -> ArchiveLocation | None:
    repository = _archive_repository(location.url) if location.directory else None
    if repository is None or repository.host != "gitlab.com":
        return None
    query = urlsplit(location.url).query
    if "path" in parse_qs(query, keep_blank_values=True):
        return None
    separator = "&" if query else "?"
    path_query = urlencode({"path": location.directory})
    return ArchiveLocation(location.url + separator + path_query, location.directory)


def _extract_snapshot(archive: Path, destination: Path) -> SourceTree:
    with tempfile.TemporaryDirectory(prefix="extract-", dir=destination.parent) as temporary:
        candidate = Path(temporary) / "source"
        tree = source.extract_archive(archive, candidate)
        candidate.rename(destination)
        tree.root = destination
        return tree


async def _stage_archive(
    locations: list[ArchiveLocation], archive: Path, destination: Path,
) -> tuple[ArchiveLocation, dict[str, str] | None, SourceTree, github_snapshot.FolderSnapshot | None]:
    deadline = asyncio.get_running_loop().time() + 180
    downloaded = False

    async def attempt(location: ArchiveLocation) -> tuple[dict[str, str] | None, SourceTree]:
        nonlocal downloaded
        downloaded = False
        try:
            async with asyncio.timeout_at(deadline):
                headers = await source.download_archive(location.url, archive, max_bytes=source.MAX_SOURCE_BYTES)
        except TimeoutError as exc:
            raise BuildError("Could not download the project archive from its public HTTPS host.") from exc
        downloaded = True
        return headers, await asyncio.to_thread(_extract_snapshot, archive, destination)

    for index, location in enumerate(locations):
        try:
            headers, tree = await attempt(location)
        except ArchiveUnavailable as exc:
            if exc.status == 404 and index + 1 < len(locations):
                continue
            raise
        except ImportLimitError:
            repository = _archive_repository(location.url) if location.directory else None
            if repository is not None and repository.host == "github.com":
                ref = urlsplit(location.url).path.split("/", 4)[4]
                if downloaded:
                    ref = await asyncio.to_thread(_commit_from_archive, archive)
                archive.unlink(missing_ok=True)
                try:
                    async with asyncio.timeout_at(deadline):
                        snapshot = await github_snapshot.stage_folder(repository.path, ref, location.directory, destination)
                except (aiohttp.ClientError, DownloadError, TimeoutError) as exc:
                    raise BuildError("Could not download the selected GitHub folder over HTTPS.") from exc
                return location, snapshot.headers, snapshot.tree, snapshot
            scoped = _gitlab_directory_archive(location)
            if scoped is None:
                raise
            archive.unlink(missing_ok=True)
            location = scoped
            headers, tree = await attempt(location)
        return location, headers, tree, None
    raise BuildError("The repository link has no archive location.")


def _workspace_scope(root: Path, directory: Path) -> tuple[Path, str]:
    from .plan import detect_plan, workspace_stack

    declared = None
    if directory.is_dir() and not (directory / "autoyou.app.json").is_file():
        for ancestor in directory.parents:
            if not ancestor.is_relative_to(root):
                break
            if workspace_stack(ancestor, directory):
                member = directory.relative_to(ancestor).as_posix()
                if detect_plan(ancestor, workspace_member=member):
                    return ancestor, member
                if declared is None:
                    declared = ancestor, member
    if declared and detect_plan(directory) is None:
        return declared
    return directory, ""


async def stage_project_url(
    locations: list[ArchiveLocation], archive: Path, destination: Path,
) -> tuple[Path, str]:
    location, headers, tree, github_folder = await _stage_archive(locations, archive, destination)
    repository = _archive_repository(location.url)
    root = source.project_root(destination)
    if repository is None:
        return root, ""
    directory = root.joinpath(*source.relative_parts(location.directory)) if location.directory else root
    build_root, member = (await asyncio.to_thread(_workspace_scope, root, directory)) if location.directory else (root, "")
    archive_directory = None
    if (location.directory and repository.host == "gitlab.com"
            and parse_qs(urlsplit(location.url).query).get("path") == [location.directory]):
        archive_directory = directory
    try:
        async with asyncio.timeout(180):
            await _stage_dependencies(tree, root, repository, archive, headers,
                                      scope=build_root if location.directory else None, archive_directory=archive_directory,
                                      github_folder=github_folder)
    except (aiohttp.ClientError, DownloadError, TimeoutError) as exc:
        raise BuildError("Could not download the project's pinned dependencies over HTTPS.") from exc
    except (zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError) as exc:
        raise BuildError("Could not extract a pinned submodule archive.") from exc
    if location.directory and (directory.relative_to(destination).as_posix(), True) not in tree.paths.values():
        raise BuildError("The linked project folder does not exist at this repository ref. Open its folder page and copy that URL.")
    return build_root, member


async def _stage_gitlab_metadata(
    tree: SourceTree, root: Path, directory: Path, repository: Repository, commit: str,
    remaining_bytes: int, headers: dict[str, str] | None,
) -> int:
    paths = [root / ".gitmodules"]
    paths.extend(parent / ".gitattributes" for parent in reversed(directory.parents) if parent.is_relative_to(root))
    with tempfile.TemporaryDirectory(prefix="git-metadata-", dir=tree.root.parent) as temporary:
        download = Path(temporary) / "metadata.bin"
        async with source.open_public_https(max_bytes=source.MAX_METADATA_BYTES, seconds=45) as get:
            for path in paths:
                if path.is_file():
                    continue
                name = path.relative_to(root).as_posix()
                status = await source.fetch_download(
                    get, repository.gitlab_file(commit, name), download, headers,
                    min(remaining_bytes, source.MAX_METADATA_BYTES),
                    limit_message="Git metadata exceeds the remaining import or metadata limit.",
                )
                if status == 404:
                    continue
                if status != 200:
                    raise BuildError(f"Could not read metadata for the selected GitLab folder (HTTP {status}).")
                size = download.stat().st_size
                with download.open("rb") as stream:
                    tree.write(path.relative_to(tree.root).as_posix(), size, stream)
                remaining_bytes -= size
                download.unlink()
    return remaining_bytes


async def _stage_lfs(
    tree: SourceTree, directory: Path, repository: Repository, commit: str, pointers: list[git_lfs.LFSPointer],
    download: Path, remaining_bytes: int, headers: dict[str, str] | None,
) -> int:
    github_authorization = (headers or {}).get("Authorization") if repository.host == "github.com" else None
    async with source.open_public_https(max_bytes=remaining_bytes, seconds=180) as get:
        for start in range(0, len(pointers), git_lfs.GITHUB_BATCH_SIZE):
            batch = pointers[start:start + git_lfs.GITHUB_BATCH_SIZE]
            project_size = tree.size
            batch_bytes = 0
            for pointer in batch:
                project_size += pointer.size - pointer.pointer_size
                batch_bytes += pointer.size
                if batch_bytes > remaining_bytes or project_size > source.MAX_SOURCE_BYTES:
                    name = pointer.path.relative_to(directory).as_posix()
                    raise BuildError(f"Git LFS object {name} exceeds the remaining 256 MB project import allowance.")
            actions = None
            if github_authorization:
                actions = await git_lfs.github_downloads(repository.path, batch, github_authorization)
            for pointer in batch:
                name = pointer.path.relative_to(directory).as_posix()
                if actions is not None:
                    url, asset_headers = actions[pointer.oid]
                else:
                    url = repository.lfs_object(commit, name)
                    asset_headers = headers if repository.host == "gitlab.com" else None
                download.unlink(missing_ok=True)
                try:
                    status = await source.fetch_download(
                        get, url, download, asset_headers, pointer.size,
                        limit_message="The Git LFS object exceeded its declared size.",
                    )
                    if status != 200:
                        raise BuildError(
                            f"The provider returned HTTP {status}. Upload an initialized checkout if the file is unavailable."
                        )
                    await asyncio.to_thread(pointer.verify, download)
                    download.replace(pointer.path)
                    tree.size += pointer.size - pointer.pointer_size
                    remaining_bytes -= pointer.size
                except BuildError as exc:
                    raise BuildError(f"Could not import Git LFS object {name}. {exc}") from exc
                finally:
                    download.unlink(missing_ok=True)
    return remaining_bytes


async def _stage_dependencies(
    tree: SourceTree, root: Path, repository: Repository, archive: Path, headers: dict[str, str] | None,
    *, scope: Path | None = None, archive_directory: Path | None = None,
    github_folder: github_snapshot.FolderSnapshot | None = None,
) -> None:
    remaining_bytes = source.MAX_SOURCE_BYTES - (tree.size if github_folder else archive.stat().st_size)
    root_commit = github_folder.commit if github_folder else ""
    if archive_directory is not None:
        root_commit = await asyncio.to_thread(_commit_from_archive, archive)
        remaining_bytes = await _stage_gitlab_metadata(tree, root, archive_directory, repository, root_commit,
                                                       remaining_bytes, headers)
    pending = [(root, repository, root_commit, 0, headers)]
    download = archive.with_name("submodule-download.bin")
    count = 0
    authorized = None
    while pending:
        directory, parent, revision, depth, parent_headers = pending.pop()
        modules = await asyncio.to_thread(_submodules, directory / ".gitmodules")
        descendant = scope if scope is not None and scope != directory and scope.is_relative_to(directory) else None
        if descendant is not None:
            modules = {name: remote for name, remote in modules.items()
                       if (path := directory.joinpath(*name.split("/"))).is_relative_to(descendant)
                       or descendant.is_relative_to(path)}
        scoped_pins = github_folder.pins if github_folder and depth == 0 else None
        if scoped_pins is not None and scoped_pins.keys() - modules.keys():
            raise BuildError("The selected GitHub folder contains a submodule missing from .gitmodules.")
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
        pins = scoped_pins if scoped_pins is not None else await _pinned_submodules(parent, revision, set(modules), parent_headers)
        if pins and (depth >= MAX_SUBMODULE_DEPTH or count + len(pins) > MAX_SUBMODULES):
            raise BuildError("The project exceeds the pinned submodule count or nesting limit.")
        if pins and authorized is None:
            authorized = _authorized_submodules(repository)
        count += len(pins)
        for name, pin in sorted(pins.items()):
            child = _submodule_repository(parent, modules[name])
            allow_credentials = child.access_key in (authorized or ())
            location = directory.joinpath(*name.split("/"))
            download.unlink(missing_ok=True)
            try:
                # Authorization stays with the requested root across the whole
                # dependency tree. Each child uses its own provider's token.
                child_headers = await source.download_archive(
                    child.archive(pin), download, allow_credentials=allow_credentials,
                    max_bytes=remaining_bytes,
                )
                remaining_bytes -= download.stat().st_size
                await asyncio.to_thread(_extract_submodule, download, tree, location, pin)
            except ArchiveUnavailable as exc:
                hint = (f" To grant this root access to a private submodule, set {SUBMODULE_ACCESS_ENV} on the server."
                        if not allow_credentials and exc.status in {401, 403, 404} else "")
                raise BuildError(f"Could not import submodule {location.relative_to(root).as_posix()}. {exc}{hint}") from exc
            except BuildError as exc:
                raise BuildError(f"Could not import submodule {location.relative_to(root).as_posix()}. {exc}") from exc
            finally:
                download.unlink(missing_ok=True)
            pending.append((location, child, pin, depth + 1, child_headers))
