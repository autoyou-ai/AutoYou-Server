"""Stage public browser dependencies before a project is published."""

from __future__ import annotations

import asyncio
import hashlib
import html
import os
import re
import stat
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp

from .public_https import open_public_https


ASSET_ROUTE = "__autoyou_assets"
ASSET_DIRECTORY = "browser-assets"
MAX_DOCUMENT_BYTES = 256 * 1024
MAX_ASSET_BYTES = 2 * 1024 * 1024
MAX_ASSET_COUNT = 24
MAX_ASSET_REQUESTS = 32
MAX_ASSET_CACHE_BYTES = 12 * 1024 * 1024
ASSET_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
CDN_PATHS = {
    "ajax.googleapis.com": "/ajax/libs/",
    "cdnjs.cloudflare.com": "/ajax/libs/",
    "cdn.jsdelivr.net": "/npm/",
    "maxcdn.bootstrapcdn.com": "/bootstrap/",
    "stackpath.bootstrapcdn.com": "/bootstrap/",
    "unpkg.com": "/",
}
EXACT_CDN_FILES = {
    "d3js.org": re.compile(r"/d3\.v[3-7](?:\.min)?\.js"),
    "code.jquery.com": re.compile(r"/jquery-\d+\.\d+\.\d+(?:\.slim)?(?:\.min)?\.js"),
    "malsup.github.io": re.compile(r"/jquery\.form\.js"),
}
UNPKG_SCRIPT_ENTRIES = {
    "htmx.org": "/dist/htmx.min.js",
    "hyperscript.org": "/dist/_hyperscript.min.js",
}
ASSET_TYPES = {
    ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".png": "image/png", ".gif": "image/gif", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".avif": "image/avif", ".ico": "image/x-icon",
}
HTML_TEMPLATE_EXTENSIONS = {".html", ".htm", ".jinja", ".jinja2", ".j2", ".ejs", ".hbs", ".tera", ".tmpl"}
SKIP_DIRECTORIES = {"node_modules", "target", "__pycache__", "vendor"}
SAFE_CDN_PATH = re.compile(r"/[a-zA-Z0-9_./@+!~-]{1,768}")
ATTRIBUTE = re.compile(r'''([^\s=<>/]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s<>`]+))?''')
CSS_REFERENCE = re.compile(r'''\burl\(\s*(?:"([^"]+)"|'([^']+)'|([^\s)]+))\s*\)|@import\s+["']([^"']+)["']''', re.I)


@dataclass(frozen=True)
class BrowserAsset:
    host: str
    path: str
    media_type: str

    @property
    def url(self) -> str:
        return f"https://{self.host}{self.path}"

    def cached_file(self, folder: Path) -> Path:
        return folder / hashlib.sha256(self.url.encode("ascii")).hexdigest()

    def available_file(self, folder: Path) -> Path | None:
        path = self.cached_file(folder)
        try:
            info = path.stat(follow_symlinks=False)
        except OSError:
            return None
        return path if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_ASSET_BYTES else None


def parse_asset(url: str) -> BrowserAsset | None:
    if url.startswith("//"):
        url = "https:" + url
    if not url.isascii() or any(ord(char) <= 32 or char == "\\" for char in url):
        return None
    try:
        target = urlsplit(url)
    except ValueError:
        return None
    host, path = target.netloc.lower(), target.path
    if target.scheme != "https" or target.query or target.fragment or not SAFE_CDN_PATH.fullmatch(path):
        return None
    if any(segment in {"", ".", ".."} for segment in path[1:].split("/")):
        return None
    root, exact = CDN_PATHS.get(host), EXACT_CDN_FILES.get(host)
    if not ((root and path.startswith(root)) or (exact and exact.fullmatch(path))):
        return None
    if host == "unpkg.com":
        entry = re.fullmatch(r"/([a-z.]+)@[0-9]+\.[0-9]+\.[0-9]+", path)
        if entry and entry[1] in UNPKG_SCRIPT_ENTRIES:
            path += UNPKG_SCRIPT_ENTRIES[entry[1]]
    media_type = ASSET_TYPES.get(Path(path).suffix.lower())
    return BrowserAsset(host, path, media_type) if media_type else None


class BrowserReferences(HTMLParser):
    """Find asset attributes while leaving the page's surrounding markup intact."""

    def __init__(self, document: str, replacements=None, *, app_prefix: str = "", upstream_authority: str = ""):
        super().__init__(convert_charrefs=False)
        self.assets: dict[str, BrowserAsset] = {}
        self.edits: list[tuple[int, int, str]] = []
        self.replacements = replacements
        self.app_prefix = app_prefix
        self.upstream_authority = upstream_authority
        self.document = document
        self.line = 1
        self.line_offset = 0
        try:
            self.feed(document)
            self.close()
        except AssertionError:
            # HTMLParser raises on malformed declaration names in imported markup.
            pass

    def handle_starttag(self, tag, attrs):
        if self.app_prefix:
            local = {}
            for name, value in attrs:
                if name in {"src", "href", "action", "poster"} and value:
                    path = self._app_path(value)
                    if path and not path.startswith(self.app_prefix):
                        local.setdefault(name, self.app_prefix.rstrip("/") + path)
            if local:
                self._replace_attributes(tag, local)
            return
        key = "href" if tag == "link" else "src"
        if tag not in {"script", "link", "img"}:
            return
        values = {}
        for name, value in attrs:
            values.setdefault(name, value)
        if not values.get(key):
            return
        asset = parse_asset(values[key])
        if not asset:
            return
        if tag == "link":
            relations = set((values.get("rel") or "").lower().split())
            if not relations.intersection({"stylesheet", "preload", "modulepreload", "icon"}):
                return
        elif (tag == "script" and asset.media_type != "text/javascript") or (
            tag == "img" and not asset.media_type.startswith("image/")
        ):
            return
        if len(self.assets) < MAX_ASSET_REQUESTS:
            self.assets.setdefault(asset.url, asset)
        replacement = self.replacements(asset) if self.replacements else None
        if replacement:
            self._replace_attributes(tag, {key: replacement})

    def _app_path(self, value: str) -> str | None:
        if value.startswith("/") and not value.startswith("//"):
            return value
        if not self.upstream_authority:
            return None
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.scheme not in {"", "http", "https"} or url.netloc.lower() != self.upstream_authority:
            return None
        return url._replace(scheme="", netloc="", path=url.path or "/").geturl()

    def _replace_attributes(self, tag: str, replacements: dict[str, str]) -> None:
        raw = self.get_starttag_text()
        line, column = self.getpos()
        while self.line < line:
            self.line_offset = self.document.index("\n", self.line_offset) + 1
            self.line += 1
        origin = self.line_offset + column
        for attribute in ATTRIBUTE.finditer(raw, len(tag) + 1):
            if attribute[2] is not None:
                value = replacements.pop(attribute[1].lower(), None)
                if value is not None:
                    start, end = attribute.span(2)
                    self.edits.append((origin + start, origin + end, '"' + html.escape(value, quote=True) + '"'))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def rewrite_app_links(document: str, prefix: str, upstream_authority: str = "") -> str:
    return _apply_edits(document, BrowserReferences(
        document, app_prefix=prefix, upstream_authority=upstream_authority,
    ).edits)


def rewrite_browser_assets(document: str, prefix: str, folder: Path) -> str:
    if "//" not in document or not folder.is_dir():
        return document

    def local_url(asset):
        if asset.available_file(folder):
            return f"{prefix}{ASSET_ROUTE}/{asset.host}{asset.path}"
        return None

    return _apply_edits(document, BrowserReferences(document, replacements=local_url).edits)


def _apply_edits(document: str, edits: list[tuple[int, int, str]]) -> str:
    parts = []
    position = 0
    for start, end, value in edits:
        parts.extend((document[position:start], value))
        position = end
    return "".join((*parts, document[position:]))


def css_dependencies(asset: BrowserAsset, content: bytes) -> list[BrowserAsset]:
    css = re.sub(r"/\*.*?\*/", "", content.decode("utf-8", errors="replace"), flags=re.S)
    dependencies = {}
    for match in CSS_REFERENCE.finditer(css):
        value = next(part for part in match.groups() if part is not None)
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.netloc or parsed.scheme or value.startswith(("/", "#")):
            continue
        dependency = parse_asset(urljoin(asset.url, value))
        if dependency and dependency.media_type != "text/javascript":
            dependencies[dependency.url] = dependency
        if len(dependencies) >= MAX_ASSET_REQUESTS:
            break
    return list(dependencies.values())


def _discovered_assets(source: Path, entry_html: str) -> dict[str, BrowserAsset]:
    found = BrowserReferences(entry_html[:MAX_DOCUMENT_BYTES]).assets
    remaining = MAX_DOCUMENT_BYTES * 12
    for directory, subdirectories, files in os.walk(source):
        subdirectories[:] = sorted(name for name in subdirectories if not name.startswith(".") and name not in SKIP_DIRECTORIES)
        for name in sorted(files):
            if Path(name).suffix.lower() not in HTML_TEMPLATE_EXTENSIONS:
                continue
            try:
                with (Path(directory) / name).open("rb") as stream:
                    data = stream.read(min(MAX_DOCUMENT_BYTES, remaining))
            except OSError:
                continue
            remaining -= len(data)
            for url, asset in BrowserReferences(data.decode("utf-8", errors="replace")).assets.items():
                if len(found) >= MAX_ASSET_REQUESTS:
                    return found
                found.setdefault(url, asset)
            if remaining <= 0:
                return found
    return found


def _matches_content_type(asset: BrowserAsset, media_type: str) -> bool:
    if media_type == asset.media_type:
        return True
    if asset.media_type == "text/javascript":
        return media_type in {"application/javascript", "application/x-javascript"}
    return asset.media_type.startswith("font/") and media_type in {
        "application/octet-stream", "application/font-woff", "application/font-woff2", "application/x-font-ttf", "application/x-font-opentype",
    }


async def _read_entry_document(entry_url: str, fingerprint: str) -> str:
    target = urlsplit(entry_url)
    body = bytearray()
    try:
        async with aiohttp.ClientSession(
            trust_env=False, auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=4), headers={"Accept": "text/html", "Accept-Encoding": "identity"},
        ) as session:
            tls = aiohttp.Fingerprint(bytes.fromhex(fingerprint))
            for _ in range(2):
                async with session.get(entry_url, allow_redirects=False, ssl=tls) as response:
                    if 200 <= response.status < 300:
                        if (response.content_type == "text/html"
                                and response.headers.get("Content-Encoding", "identity").lower() == "identity"):
                            async for chunk in response.content.iter_chunked(32 * 1024):
                                body.extend(chunk[:MAX_DOCUMENT_BYTES - len(body)])
                                if len(body) >= MAX_DOCUMENT_BYTES:
                                    break
                        break
                    location = response.headers.get("Location", "")
                    if (response.status not in {301, 302, 303, 307, 308}
                            or not location.startswith("/") or location.startswith("//") or "\\" in location):
                        break
                    entry_url = f"{target.scheme}://{target.netloc}{location}"
    except (aiohttp.ClientError, OSError, TimeoutError):
        pass
    return body.decode("utf-8", errors="replace")


async def _download_asset(get, asset: BrowserAsset) -> bytes:
    url = asset.url
    try:
        for _ in range(4):
            async with get(url) as response:
                if response.status in ASSET_REDIRECT_STATUSES:
                    location = response.headers.get("Location")
                    redirect = parse_asset(urljoin(url, location)) if location else None
                    if redirect is None or redirect.host != asset.host or redirect.media_type != asset.media_type:
                        return b""
                    url = redirect.url
                    continue
                if (response.status != 200 or not _matches_content_type(asset, response.content_type)
                        or (response.content_length or 0) > MAX_ASSET_BYTES
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    return b""
                content = bytearray()
                async for chunk in response.chunks(64 * 1024):
                    if len(content) + len(chunk) > MAX_ASSET_BYTES:
                        return b""
                    content.extend(chunk)
                return bytes(content)
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
        pass
    return b""


async def prepare_browser_assets(workspace: Path, source: Path, entry_url: str = "", fingerprint: str = "",
                                 *, entry_html: str = "") -> None:
    folder = workspace / ASSET_DIRECTORY
    marker = folder / "prepared-v2"
    if marker.is_file():
        return
    certificate = workspace / "relay.pem"
    if entry_url and certificate.is_file() and certificate.stat().st_size:
        entry_html = await _read_entry_document(entry_url, fingerprint)
    discovered = await asyncio.to_thread(_discovered_assets, source, entry_html)
    folder.mkdir(exist_ok=True)
    pending = list(discovered.values())
    cache_files = [item for item in folder.iterdir() if item.is_file() and re.fullmatch(r"[a-f0-9]{64}", item.name)]
    files = len(cache_files)
    total = sum(item.stat().st_size for item in cache_files)
    attempted = set()
    missed = False
    try:
        async with asyncio.timeout(14), open_public_https(max_bytes=MAX_ASSET_BYTES, seconds=5) as read_url:
            async def get(asset):
                path = asset.available_file(folder)
                return path.read_bytes() if path else await _download_asset(read_url, asset)

            while pending and len(attempted) < MAX_ASSET_REQUESTS and files < MAX_ASSET_COUNT:
                batch, pending = pending[:4], pending[4:]
                batch = list({asset.url: asset for asset in batch if asset.url not in attempted}.values())
                batch = batch[:MAX_ASSET_REQUESTS - len(attempted)]
                attempted.update(asset.url for asset in batch)
                for asset, data in zip(batch, await asyncio.gather(*(get(asset) for asset in batch))):
                    if not data:
                        missed = True
                        continue
                    path = asset.cached_file(folder)
                    if not asset.available_file(folder):
                        if len(data) + total > MAX_ASSET_CACHE_BYTES or files >= MAX_ASSET_COUNT:
                            continue
                        temporary = path.with_suffix(".partial")
                        try:
                            temporary.write_bytes(data)
                            temporary.replace(path)
                        finally:
                            temporary.unlink(missing_ok=True)
                        files += 1
                        total += len(data)
                    if asset.media_type == "text/css":
                        pending.extend(dependency for dependency in css_dependencies(asset, data) if dependency.url not in attempted)
    except TimeoutError:
        return
    if not missed:
        marker.touch()
