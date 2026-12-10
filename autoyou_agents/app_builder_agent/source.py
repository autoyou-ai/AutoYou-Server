"""Copy project inputs into private, size-limited build workspaces."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import stat
import tarfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit

import aiohttp
from yarl import URL


MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_FILES = 12_000
UPLOAD_CHUNK_BYTES = 384 * 1024
REMOTE_UPLOAD_CHUNK_BYTES = 32 * 1024
OMIT_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "__pycache__"}
REPO_COMPONENT = r"(?:[A-Za-z0-9_-]|\.(?=[A-Za-z0-9_-]))[A-Za-z0-9_.-]{0,99}"
ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
GITHUB_TOKEN_ENV = "AUTOYOU_APP_BUILDER_GITHUB_TOKEN"
GITLAB_TOKEN_ENV = "AUTOYOU_APP_BUILDER_GITLAB_TOKEN"


class BuildError(ValueError):
    """A failure that can be shown to the operator."""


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


def _gitlab_archive(project: str, ref: str = "", ref_type: str = "") -> str:
    url = f"https://gitlab.com/api/v4/projects/{quote(project, safe='')}/repository/archive.zip"
    if ref:
        query = {"sha": ref}
        if ref_type:
            query["ref_type"] = ref_type
        url += "?" + urlencode(query)
    return url


def project_url(value: str) -> tuple[str, str]:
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
                ref = _git_ref("/".join(route[1:]))
            elif route[:2] == ["releases", "tag"] and len(route) > 2:
                ref = "refs/tags/" + _git_ref("/".join(route[2:]))
            elif route[0] == "commit" and len(route) == 2:
                ref = _commit_ref(route[1])
            if ref:
                return f"https://codeload.github.com/{owner}/{repo}/zip/{quote(ref, safe='/')}", repo
    if parsed.hostname == "gitlab.com" and len(parts) >= 2 and parts[0] != "api":
        project_path, _, route = parsed.path.strip("/").partition("/-/")
        project_parts = project_path.split("/")
        project_parts[-1] = project_parts[-1].removesuffix(".git")
        if len(project_parts) >= 2 and all(re.fullmatch(REPO_COMPONENT, part) for part in project_parts):
            project = "/".join(project_parts)
            repo = project_parts[-1]
            action, _, ref = route.partition("/")
            if not route:
                return _gitlab_archive(project), repo
            if action == "tree" and ref:
                ref_type = parse_qs(parsed.query).get("ref_type", [""])[0]
                return _gitlab_archive(project, _git_ref(ref), ref_type if ref_type in {"heads", "tags"} else ""), repo
            if action == "releases" and ref and ref != "permalink/latest":
                return _gitlab_archive(project, _git_ref(ref), "tags"), repo
            if action == "commit" and ref:
                return _gitlab_archive(project, _commit_ref(ref)), repo
    for extension in ARCHIVE_EXTENSIONS:
        if parsed.path.lower().endswith(extension):
            return value, parts[-1][:-len(extension)][:100] or "Imported project"
    raise BuildError("Use a GitHub or GitLab repository, branch, tag, or commit URL, or an HTTPS ZIP or TAR link.")


class PublicResolver(aiohttp.abc.AbstractResolver):
    """Pin each connection to the public addresses we validated."""

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        result = []
        for resolved_family, _, protocol, _, sockaddr in answers:
            address = ipaddress.ip_address(sockaddr[0])
            address = getattr(address, "ipv4_mapped", None) or address
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise OSError("Archive server must have a public IP address")
            result.append({"hostname": host, "host": sockaddr[0], "port": port,
                           "family": resolved_family, "proto": protocol, "flags": socket.AI_NUMERICHOST})
        return result

    async def close(self):
        return None


def _reject_ip_literal(host: str) -> None:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return
    # aiohttp connects to IP literals without consulting the resolver.
    raise BuildError("Use a public archive hostname instead of an IP address.")


def _archive_credentials(url: str) -> tuple[str, str, dict[str, str]] | None:
    """Only attach credentials to the two repository archive endpoints."""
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


async def _fetch_archive(session, url: str, output: Path, headers: dict[str, str] | None = None) -> int:
    for _ in range(5):
        _reject_ip_literal(https_url(url).hostname)
        async with session.get(URL(url, encoded=True), headers=headers, allow_redirects=False) as response:
            if response.status in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                url = urljoin(url, response.headers["Location"])
                headers = None
                continue
            if response.status != 200:
                return response.status
            if (response.content_length or 0) > MAX_SOURCE_BYTES:
                raise BuildError("The project archive exceeds 256 MB.")
            size = 0
            with output.open("xb") as stream:
                async for part in response.content.iter_chunked(256 * 1024):
                    size += len(part)
                    if size > MAX_SOURCE_BYTES:
                        raise BuildError("The project archive exceeds 256 MB.")
                    stream.write(part)
            return response.status
    raise BuildError("The archive URL redirected too many times.")


async def download_archive(url: str, output: Path) -> None:
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    timeout = aiohttp.ClientTimeout(total=180, connect=15, sock_read=20)
    try:
        async with asyncio.timeout(180), aiohttp.ClientSession(
            connector=connector, timeout=timeout, trust_env=False, auto_decompress=False,
            headers={"Accept-Encoding": "identity"}, cookie_jar=aiohttp.DummyCookieJar(),
        ) as session:
            status = await _fetch_archive(session, url, output)
            if status in {401, 403, 404} and (credentials := _archive_credentials(url)):
                endpoint, variable, headers = credentials
                token = os.environ.get(variable, "").strip()
                if not token:
                    raise BuildError(f"The repository or ref is unavailable (HTTP {status}). Check the link, configure {variable} on the server for private access, or upload the checkout.")
                if not re.fullmatch(r"[!-~]{1,4096}", token):
                    raise BuildError(f"The server's {variable} value is invalid.")
                headers["Authorization"] = f"Bearer {token}"
                status = await _fetch_archive(session, endpoint, output, headers)
                if status != 200:
                    raise BuildError(f"The repository or ref is unavailable (HTTP {status}). Check the link and the server token's repository access, or upload the checkout.")
            if status != 200:
                raise BuildError(f"The archive host returned HTTP {status}. Use an accessible archive or upload the checkout.")
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise BuildError("Could not download the project archive from its public HTTPS host.") from exc


def relative_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if (not name or len(name) > 512 or len(parts) > 30 or any(
        part in {"", ".", ".."} or len(part.encode("utf-8")) > 240 or part.endswith((" ", "."))
        or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    )):
        raise BuildError("The project has a file name that cannot be copied safely across platforms.")
    return parts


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
            raise BuildError("The project exceeds the 256 MB or 12,000-entry import limit.")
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


def extract_archive(archive: Path, destination: Path) -> None:
    tree = SourceTree(destination)
    destination.mkdir()
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as package:
                if len(package.infolist()) > MAX_FILES:
                    raise BuildError("The archive contains too many entries.")
                for entry in package.infolist():
                    name = entry.orig_filename.removesuffix("/")
                    kind = stat.S_IFMT(entry.external_attr >> 16)
                    if kind not in {0, stat.S_IFREG, stat.S_IFDIR}:
                        raise BuildError("The archive contains a link or a special file.")
                    if entry.is_dir():
                        tree.entry(name, 0, directory=True)
                    else:
                        with package.open(entry) as reader:
                            tree.write(name, entry.file_size, reader)
        else:
            with tarfile.open(archive, mode="r|*") as package:
                for count, entry in enumerate(package, start=1):
                    if count > MAX_FILES:
                        raise BuildError("The archive contains too many entries.")
                    name = entry.name.removeprefix("./").removesuffix("/")
                    if entry.isdir():
                        if name not in {"", "."}:
                            tree.entry(name, 0, directory=True)
                    elif entry.isfile() and not entry.sparse:
                        with package.extractfile(entry) as reader:
                            tree.write(name, entry.size, reader)
                    else:
                        raise BuildError("The archive contains a link or a special file.")
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, RuntimeError, NotImplementedError) as exc:
        raise BuildError("Could not extract the project archive.") from exc


def copy_folder(source: Path, destination: Path) -> None:
    tree = SourceTree(destination)
    destination.mkdir()
    for parent, dirs, files in os.walk(source, followlinks=False):
        base = Path(parent)
        dirs[:] = [name for name in dirs if name.casefold() not in OMIT_DIRS]
        for name in dirs + files:
            item = base / name
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                raise BuildError("Import a folder without links or junctions, or upload its source files.")
            relative = item.relative_to(source).as_posix()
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


def project_tar(source: Path, output: Path) -> None:
    # Supply ownership for the unprivileged build user. Never package VCS metadata,
    # local dependency trees, or conventional dotenv credentials into the runner.
    def select(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        name = PurePosixPath(info.name).name.casefold()
        if name in OMIT_DIRS or name == ".env" or name.startswith(".env."):
            return None
        info.uid = info.gid = 1000
        info.uname = info.gname = ""
        info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
        return info

    with tarfile.open(output, "w") as package:
        package.add(source, arcname="work", filter=select)
