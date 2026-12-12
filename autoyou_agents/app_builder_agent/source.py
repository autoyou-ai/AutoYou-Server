"""Copy project inputs into private, size-limited build workspaces."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import tarfile
import unicodedata
import zipfile
from io import BytesIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit

import aiohttp

from .public_https import DownloadError, DownloadLimitError, open_public_https


MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_FILES = 12_000
MAX_METADATA_BYTES = 128 * 1024
MAX_PATH_PARTS = 30
UPLOAD_CHUNK_BYTES = 384 * 1024
REMOTE_UPLOAD_CHUNK_BYTES = 32 * 1024
OMIT_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "__pycache__"}
REPO_COMPONENT = r"(?:[A-Za-z0-9_-]|\.(?=[A-Za-z0-9_-]))[A-Za-z0-9_.-]{0,99}"
ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
DEFAULT_PROJECT_TITLE = "Imported project"
GITHUB_TOKEN_ENV = "AUTOYOU_APP_BUILDER_GITHUB_TOKEN"
GITLAB_TOKEN_ENV = "AUTOYOU_APP_BUILDER_GITLAB_TOKEN"


class BuildError(ValueError):
    """A failure that can be shown to the operator."""


class ImportLimitError(BuildError):
    """An import exceeded its transfer, expanded size, or entry limit."""


class ArchiveUnavailable(BuildError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class ArchiveLocation(NamedTuple):
    url: str
    directory: str = ""


def read_yaml_mapping(path: Path) -> dict:
    import yaml

    try:
        with path.open("rb") as stream:
            content = stream.read(MAX_METADATA_BYTES + 1)
        if len(content) > MAX_METADATA_BYTES:
            return {}
        document = yaml.load(content, Loader=yaml.BaseLoader)
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return {}
    return document if isinstance(document, dict) else {}


def https_url(value: str):
    if len(value) > 2048 or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise BuildError("Enter a valid HTTPS project URL.")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.port not in {None, 443} or "\\" in value or parsed.fragment):
            raise ValueError
    except ValueError as exc:
        raise BuildError("Use an HTTPS project URL without embedded credentials or a fragment.") from exc
    return parsed


def _git_ref(value: str) -> str:
    try:
        ref = unquote(value, errors="strict")
    except UnicodeDecodeError as exc:
        raise BuildError("Use a valid branch, tag, or commit link.") from exc
    if (not ref or len(ref.encode("utf-8")) > 512 or ref == "@" or ref.endswith(".")
            or ".." in ref or "@{" in ref
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in ref.split("/"))
            or any(ord(char) < 33 or ord(char) == 127 or char in "~^:?*[\\" for char in ref)):
        raise BuildError("Use a valid branch, tag, or commit link.")
    return ref


def _commit_ref(value: str) -> str:
    if not re.fullmatch(r"[a-fA-F0-9]{7,40}", value):
        raise BuildError("Use a commit link with the commit hash.")
    return value


def _github_archive(owner: str, repo: str, ref: str) -> str:
    return f"https://codeload.github.com/{owner}/{repo}/zip/{quote(ref, safe='/')}"


def _gitlab_archive(project: str, ref: str = "", ref_type: str = "") -> str:
    url = f"https://gitlab.com/api/v4/projects/{quote(project, safe='')}/repository/archive.zip"
    if ref:
        query = {"sha": ref}
        if ref_type:
            query["ref_type"] = ref_type
        url += "?" + urlencode(query)
    return url


def _tree_archives(route: str, archive_url: Callable[[str], str]) -> tuple[ArchiveLocation, ...]:
    pieces = route.split("/")
    candidates = []
    # Resolve the whole ref first, then the longest ref that leaves a valid folder path.
    for split in range(len(pieces), max(0, len(pieces) - MAX_PATH_PARTS - 1), -1):
        try:
            ref = _git_ref("/".join(pieces[:split]))
            tail = [unquote(part, errors="strict") for part in pieces[split:]]
            directory = "/".join(tail)
            if tail and (relative_parts(directory) != tuple(tail) or not all(map(is_runtime_entry, tail))):
                continue
        except (BuildError, UnicodeDecodeError):
            continue
        candidates.append(ArchiveLocation(archive_url(ref), directory))
    if not candidates:
        raise BuildError("Use a valid branch, tag, commit, or repository folder link.")
    return tuple(candidates)


def project_archives(value: str) -> tuple[tuple[ArchiveLocation, ...], str]:
    value = value.strip().split("#", 1)[0]
    if re.match(r"^(?:github|gitlab)\.com/", value, re.I):
        value = "https://" + value
    parsed = https_url(value)
    parts = parsed.path.strip("/").split("/")
    if parsed.hostname == "github.com" and len(parts) >= 2:
        owner, repo = parts[0], parts[1].removesuffix(".git")
        if all(re.fullmatch(REPO_COMPONENT, part) for part in (owner, repo)):
            route = parts[2:]
            ref = ""
            if not route:
                ref = "HEAD"
            elif route[0] == "tree" and len(route) > 1:
                return _tree_archives("/".join(route[1:]), lambda ref: _github_archive(owner, repo, ref)), repo
            elif route[:2] == ["releases", "tag"] and len(route) > 2:
                ref = "refs/tags/" + _git_ref("/".join(route[2:]))
            elif route[0] == "commit" and len(route) == 2:
                ref = _commit_ref(route[1])
            elif route[0] == "archive" and not parsed.query:
                archive = re.fullmatch(r"(.+)\.(?:zip|tar\.gz)", "/".join(route[1:]))
                if archive:
                    ref = _git_ref(archive[1])
            if ref:
                return (ArchiveLocation(_github_archive(owner, repo, ref)),), repo
    if parsed.hostname == "api.github.com" and not parsed.query:
        archive = re.fullmatch(
            rf"/repos/({REPO_COMPONENT})/({REPO_COMPONENT})/(?:zipball|tarball)(?:/(.+))?", parsed.path,
        )
        if archive:
            owner, repo, encoded_ref = archive.groups()
            ref = _git_ref(encoded_ref) if encoded_ref else "HEAD"
            return (ArchiveLocation(_github_archive(owner, repo, ref)),), repo
    if parsed.hostname == "gitlab.com" and len(parts) >= 2 and parts[0] != "api":
        project_path, _, route = parsed.path.strip("/").partition("/-/")
        project_parts = project_path.split("/")
        project_parts[-1] = project_parts[-1].removesuffix(".git")
        if len(project_parts) >= 2 and all(re.fullmatch(REPO_COMPONENT, part) for part in project_parts):
            project = "/".join(project_parts)
            repo = project_parts[-1]
            action, _, ref = route.partition("/")
            if not route:
                return (ArchiveLocation(_gitlab_archive(project)),), repo
            query = parse_qs(parsed.query, keep_blank_values=True)
            ref_type = query.get("ref_type", [""])[0]
            if ref_type not in {"heads", "tags"}:
                ref_type = ""
            if action == "tree" and ref:
                return _tree_archives(ref, lambda branch: _gitlab_archive(project, branch, ref_type)), repo
            if action == "archive" and query.keys() <= {"path", "ref_type", "append_sha"} and all(
                len(values) == 1 for values in query.values()
            ):
                archive_ref, _, filename = ref.rpartition("/")
                if archive_ref and filename.endswith((".zip", ".tar", ".tar.gz", ".tar.bz2")):
                    directory = query.get("path", [""])[0].removesuffix("/")
                    if directory and not all(map(is_runtime_entry, relative_parts(directory))):
                        raise BuildError("Use a repository folder outside excluded project files and directories.")
                    # Keep repository metadata and shared workspace files for directory downloads.
                    url = _gitlab_archive(project, _git_ref(archive_ref), ref_type)
                    return (ArchiveLocation(url, directory),), repo
            if action == "releases" and ref and ref != "permalink/latest" and "/downloads/" not in ref:
                return (ArchiveLocation(_gitlab_archive(project, _git_ref(ref), "tags")),), repo
            if action == "commit" and ref:
                return (ArchiveLocation(_gitlab_archive(project, _commit_ref(ref))),), repo
    for extension in ARCHIVE_EXTENSIONS:
        if parsed.path.lower().endswith(extension):
            return (ArchiveLocation(value),), parts[-1][:-len(extension)][:100] or DEFAULT_PROJECT_TITLE
    return (ArchiveLocation(value),), DEFAULT_PROJECT_TITLE


def project_url(value: str) -> tuple[str, str]:
    locations, title = project_archives(value)
    return locations[0].url, title


def _archive_credentials(url: str) -> tuple[str, str, dict[str, str]] | None:
    """Recognize repository archive URLs eligible for provider authentication."""
    parsed = https_url(url)
    if parsed.hostname == "codeload.github.com" and not parsed.query:
        match = re.fullmatch(rf"/({REPO_COMPONENT})/({REPO_COMPONENT})/zip/(.+)", parsed.path)
        if match:
            owner, repo, encoded_ref = match.groups()
            ref = _git_ref(encoded_ref)
            endpoint = f"https://api.github.com/repos/{owner}/{repo}/zipball"
            if ref != "HEAD":
                endpoint += "/" + quote(ref, safe="")
            return endpoint, GITHUB_TOKEN_ENV, {"Accept": "application/vnd.github+json"}
    if parsed.hostname == "gitlab.com":
        project = rf"{REPO_COMPONENT}(?:%2F{REPO_COMPONENT})+"
        if re.fullmatch(rf"/api/v4/projects/{project}/repository/archive\.zip", parsed.path):
            return url, GITLAB_TOKEN_ENV, {}
    return None


def repository_auth_headers(variable: str, headers: dict[str, str]) -> dict[str, str] | None:
    token = os.environ.get(variable, "").strip()
    if not token:
        return None
    if not re.fullmatch(r"[!-~]{1,4096}", token):
        raise BuildError(f"The server's {variable} value is invalid.")
    return {**headers, "Authorization": f"Bearer {token}"}


async def fetch_download(
    get, url: str, output: Path, headers: dict[str, str] | None, max_bytes: int, *, limit_message: str,
    on_chunk: Callable[[bytes], None] | None = None,
) -> int:
    try:
        for _ in range(5):
            https_url(url)
            async with get(url, headers=headers) as response:
                if response.status in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                    url = urljoin(url, response.headers["Location"])
                    headers = None
                    continue
                if response.status != 200:
                    return response.status
                if (response.content_length or 0) > max_bytes:
                    raise ImportLimitError(limit_message)
                size = 0
                with output.open("xb") as stream:
                    async for part in response.chunks(256 * 1024):
                        size += len(part)
                        if size > max_bytes:
                            raise ImportLimitError(limit_message)
                        stream.write(part)
                        if on_chunk is not None:
                            on_chunk(part)
                return response.status
    except DownloadLimitError as exc:
        raise ImportLimitError(limit_message) from exc
    raise BuildError("The download URL redirected too many times.")


async def download_archive(
    url: str, output: Path, *, allow_credentials: bool = True, max_bytes: int = MAX_SOURCE_BYTES,
) -> dict[str, str] | None:
    headers = None
    limit_message = "The project archives exceed the 256 MB import limit."
    try:
        async with asyncio.timeout(180), open_public_https(max_bytes=max_bytes, seconds=180) as get:
            status = await fetch_download(get, url, output, headers, max_bytes, limit_message=limit_message)
            if allow_credentials and status in {401, 403, 404} and (credentials := _archive_credentials(url)):
                endpoint, variable, request_headers = credentials
                headers = repository_auth_headers(variable, request_headers)
                if headers is None:
                    raise ArchiveUnavailable(status, f"The repository or ref is unavailable (HTTP {status}). Check the link, configure {variable} on the server for private access, or upload the checkout.")
                status = await fetch_download(get, endpoint, output, headers, max_bytes, limit_message=limit_message)
                if status != 200:
                    raise ArchiveUnavailable(status, f"The repository or ref is unavailable (HTTP {status}). Check the link and the server token's repository access, or upload the checkout.")
            if status != 200:
                raise ArchiveUnavailable(status, f"The archive host returned HTTP {status}. Use an accessible archive or upload the checkout.")
            return headers
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise BuildError("Could not download the project archive from its public HTTPS host.") from exc
    except DownloadError as exc:
        raise BuildError(str(exc)) from exc


def relative_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if (not name or len(name) > 512 or len(parts) > MAX_PATH_PARTS or any(
        part in {"", ".", ".."} or len(part.encode("utf-8")) > 240 or part.endswith((" ", "."))
        or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    )):
        raise BuildError("The project has a file name that cannot be copied safely across platforms.")
    return parts


def _ignored_skill_link(name: str, target: str) -> bool:
    parts = relative_parts(name)
    if (len(parts) < 3 or parts[-3] not in {".agents", ".claude"} or parts[-2] != "skills"
            or not target or len(target) > 512):
        return False
    root = parts[:-3]
    resolved = list(parts[:-1])
    for segment in target.split("/"):
        if segment == "..":
            if len(resolved) <= len(root):
                return False
            resolved.pop()
        elif segment != ".":
            resolved.extend(relative_parts(segment))
    return len(resolved) > len(root) and resolved[len(root)].casefold() in OMIT_DIRS


class SourceTree:
    def __init__(self, root: Path):
        self.root = root
        self.size = 0
        self.paths: dict[str, tuple[str, bool]] = {}

    def entry(self, path: str, size: int, *, directory: bool = False) -> Path:
        parts = relative_parts(path)
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            key = unicodedata.normalize("NFC", prefix).casefold()
            is_directory = directory or depth < len(parts)
            previous = self.paths.setdefault(key, (prefix, is_directory))
            if previous != (prefix, is_directory):
                raise BuildError("The project has conflicting file names.")
        self.size += size
        if self.size > MAX_SOURCE_BYTES or len(self.paths) > MAX_FILES:
            raise ImportLimitError("The project exceeds the 256 MB or 12,000-entry import limit.")
        candidate = self.root.joinpath(*parts)
        if directory:
            candidate.mkdir(parents=True, exist_ok=True)
        else:
            candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def write(self, name: str, size: int, reader) -> None:
        target = self.entry(name, size)
        try:
            with target.open("xb") as writer:
                left = size
                while left:
                    part = reader.read(min(left, 256 * 1024))
                    if not part:
                        raise BuildError("The project contains a truncated file.")
                    writer.write(part)
                    left -= len(part)
                if reader.read(1):
                    raise BuildError("The project contains a file with an invalid size.")
        except FileExistsError as exc:
            raise BuildError("The project contains duplicate files.") from exc


def extract_zip(package: zipfile.ZipFile, tree: SourceTree, *, mount: str = "") -> None:
    entries = package.infolist()
    if len(entries) > MAX_FILES:
        raise ImportLimitError("The archive contains too many entries.")
    wrapper = entries[0].orig_filename.split("/", 1)[0] if mount and entries else ""
    for entry in entries:
        name = entry.orig_filename.removesuffix("/")
        kind = stat.S_IFMT(entry.external_attr >> 16)
        if kind == stat.S_IFLNK and entry.file_size <= 512:
            with package.open(entry) as reader:
                destination = reader.read(513).decode("utf-8", errors="replace")
            if _ignored_skill_link(name, destination):
                continue
        if kind not in {0, stat.S_IFREG, stat.S_IFDIR}:
            raise BuildError("The archive contains a link or a special file.")
        if mount:
            parts = relative_parts(name)
            if parts[0] != wrapper or (len(parts) == 1 and not entry.is_dir()):
                raise BuildError("A submodule archive must contain one project directory.")
            name = "/".join((mount, *parts[1:]))
        if entry.is_dir():
            tree.entry(name, 0, directory=True)
        else:
            with package.open(entry) as reader:
                tree.write(name, entry.file_size, reader)


def extract_archive(archive: Path, destination: Path) -> SourceTree:
    tree = SourceTree(destination)
    destination.mkdir()
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as package:
                extract_zip(package, tree)
        else:
            with tarfile.open(archive, mode="r|*") as package:
                for count, entry in enumerate(package, start=1):
                    if count > MAX_FILES:
                        raise ImportLimitError("The archive contains too many entries.")
                    name = entry.name.removeprefix("./").removesuffix("/")
                    if entry.isdir():
                        if name not in {"", "."}:
                            tree.entry(name, 0, directory=True)
                    elif entry.isfile() and not entry.sparse:
                        with package.extractfile(entry) as reader:
                            tree.write(name, entry.size, reader)
                    elif entry.issym() and _ignored_skill_link(name, entry.linkname):
                        continue
                    else:
                        raise BuildError("The archive contains a link or a special file.")
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError) as exc:
        raise BuildError("Could not extract the project archive. Use a readable ZIP or TAR file.") from exc
    return tree


def copy_folder(source: Path, destination: Path) -> None:
    tree = SourceTree(destination)
    destination.mkdir()
    for parent, dirs, files in os.walk(source, followlinks=False):
        base = Path(parent)
        dirs[:] = [name for name in dirs if name.casefold() not in OMIT_DIRS]
        for name in dirs + files:
            item = base / name
            info = item.lstat()
            relative = item.relative_to(source).as_posix()
            if stat.S_ISLNK(info.st_mode) and _ignored_skill_link(relative, os.readlink(item)):
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                raise BuildError("Import a folder without links or junctions, or upload its source files.")
            if stat.S_ISDIR(info.st_mode):
                tree.entry(relative, 0, directory=True)
            elif stat.S_ISREG(info.st_mode):
                with item.open("rb") as reader:
                    tree.write(relative, info.st_size, reader)
            else:
                raise BuildError("The folder contains a special file.")


def project_root(root: Path) -> Path:
    children = [child for child in root.iterdir() if child.name != "__MACOSX"]
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return root


class FolderFile:
    """Read one declared file from the concatenated browser upload."""

    def __init__(self, reader, size: int):
        self.reader = reader
        self.remaining = size

    def read(self, size: int) -> bytes:
        data = self.reader.read(min(size, self.remaining))
        self.remaining -= len(data)
        return data


def unpack_browser_folder(upload: Path, destination: Path) -> None:
    tree = SourceTree(destination)
    destination.mkdir()
    with upload.open("rb") as reader:
        prefix = reader.read(4)
        size = int.from_bytes(prefix, "big")
        if len(prefix) != 4 or not 0 < size <= 4 * 1024 * 1024:
            raise BuildError("The folder upload has an invalid file list.")
        try:
            manifest = json.loads(reader.read(size))
        except (ValueError, UnicodeError) as exc:
            raise BuildError("The folder upload has an invalid file list.") from exc
        if not isinstance(manifest, list) or not 1 <= len(manifest) <= MAX_FILES:
            raise BuildError("The folder contains no files or exceeds the import limit.")
        for entry in manifest:
            if (not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str)
                    or type(entry[1]) is not int or entry[1] < 0):
                raise BuildError("The folder upload has an invalid file entry.")
            name, length = entry
            tree.write(name, length, FolderFile(reader, length))
        if reader.read(1):
            raise BuildError("The folder upload contains unexpected data.")


def is_runtime_entry(name: str) -> bool:
    name = name.casefold()
    return name not in OMIT_DIRS and name != ".env" and not name.startswith(".env.")


def project_tar(source: Path, output: Path, *, replacements: dict[str, bytes] | None = None) -> None:
    # Supply ownership for the unprivileged build user. Never package VCS metadata,
    # local dependency trees, or conventional dotenv credentials into the runner.
    repaired = {}

    def select(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if not is_runtime_entry(PurePosixPath(info.name).name):
            return None
        info.uid = info.gid = 1000
        info.uname = info.gname = ""
        info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
        relative = info.name.removeprefix("work/")
        if replacements and relative in replacements:
            if not info.isfile():
                raise BuildError("A repaired build file must be a regular project file.")
            repaired[relative] = info
            return None
        return info

    with tarfile.open(output, "w") as package:
        package.add(source, arcname="work", filter=select)
        for relative, content in (replacements or {}).items():
            if relative not in repaired:
                raise BuildError("A repaired file is missing from the build copy.")
            info = repaired[relative]
            info.size = len(content)
            package.addfile(info, BytesIO(content))
