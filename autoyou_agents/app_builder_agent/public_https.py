"""Read public HTTPS resources, including over Windows interop from WSL."""

from __future__ import annotations

import asyncio
import http.client
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass

import aiohttp
from multidict import CIMultiDict
from yarl import URL

from autoyou_agents.shared_tools._subprocess_env import scrubbed_subprocess_env


CURL_FILESIZE_EXCEEDED = 63


class DownloadError(OSError):
    """A public HTTPS transfer failed."""


class DownloadLimitError(DownloadError):
    """A public HTTPS transfer exceeded its byte limit."""


class PublicAddressError(DownloadError):
    """A destination does not resolve exclusively to public addresses."""


class PublicResolver(aiohttp.abc.AbstractResolver):
    """Pin each connection to the public addresses we validated."""

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        result = []
        for resolved_family, _, protocol, _, sockaddr in answers:
            address = ipaddress.ip_address(sockaddr[0])
            address = getattr(address, "ipv4_mapped", None) or address
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise PublicAddressError("Archive server must have a public IP address")
            result.append({"hostname": host, "host": sockaddr[0], "port": port,
                           "family": resolved_family, "proto": protocol, "flags": socket.AI_NUMERICHOST})
        return result

    async def close(self):
        return None


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    content_length: int | None
    chunks: Callable[[int], AsyncIterator[bytes]]

    @property
    def content_type(self) -> str:
        return self.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0].strip().lower()


def _windows_curl() -> str | None:
    if sys.platform == "linux" and os.getenv("WSL_DISTRO_NAME"):
        return shutil.which("curl.exe")
    return None


def _curl_config(option: str, value: str) -> str:
    if not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise DownloadError("The HTTPS request contains an invalid character.")
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'{option} = "{value}"\n'


async def _read_curl_response(process: asyncio.subprocess.Process) -> Response:
    try:
        for _ in range(5):
            status_line, _, fields = (await process.stdout.readuntil(b"\r\n\r\n")).partition(b"\r\n")
            match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?", status_line)
            if not match:
                raise DownloadError("Windows curl returned an invalid HTTPS response.")
            status = int(match[1])
            if status >= 200:
                break
        else:
            raise DownloadError("Windows curl returned an invalid HTTPS response.")
        headers = CIMultiDict(http.client.parse_headers(io.BytesIO(fields)).items())
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, http.client.HTTPException) as exc:
        if isinstance(exc, asyncio.IncompleteReadError) and await process.wait() == CURL_FILESIZE_EXCEEDED:
            raise DownloadLimitError("The HTTPS download exceeded its size limit.") from exc
        raise DownloadError("Windows curl could not read the HTTPS response.") from exc
    length = headers.get("Content-Length", "")

    async def chunks(size: int) -> AsyncIterator[bytes]:
        while data := await process.stdout.read(size):
            yield data
        code = await process.wait()
        if code == CURL_FILESIZE_EXCEEDED:
            raise DownloadLimitError("The HTTPS download exceeded its size limit.")
        if code:
            raise DownloadError("Windows curl could not finish the HTTPS download.")

    return Response(status, headers, int(length) if re.fullmatch(r"[0-9]{1,19}", length) else None, chunks)


@asynccontextmanager
async def _curl_request(
    executable: str, url: URL, headers, *, max_bytes: int, seconds: int, data: str | None = None,
):
    config = _curl_config("url", str(url))
    for name, value in (headers or {}).items():
        config += _curl_config("header", f"{name}: {value}")
    if data is not None:
        config += _curl_config("data-binary", data)
    try:
        answers = await PublicResolver().resolve(url.raw_host, 443)
    except socket.gaierror as exc:
        raise DownloadError("Could not resolve the public HTTPS hostname.") from exc
    pins = list(dict.fromkeys(answer["host"] for answer in answers))[:16]
    if not pins:
        raise PublicAddressError("Archive server must have a public IP address")
    addresses = ",".join(f"[{ip}]" if ":" in ip else ip for ip in pins)
    # The fixed DNS alias pins every TCP connection while curl still checks
    # TLS and sends HTTP headers for the original URL's hostname.
    try:
        process = await asyncio.create_subprocess_exec(
            executable, "-q", "--config", "-", "--globoff", "--path-as-is", "--silent", "--include", "--no-buffer",
            "--http1.1", "--proto", "=https", "--noproxy", "*", "--header", "Accept-Encoding: identity",
            "--connect-to", "::autoyou-download.invalid:443", "--resolve", f"autoyou-download.invalid:443:{addresses}",
            "--connect-timeout", str(min(seconds, 8)), "--max-time", str(seconds), "--max-filesize", str(max_bytes),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env=scrubbed_subprocess_env(),
        )
    except OSError as exc:
        raise DownloadError("Could not start the Windows HTTPS download.") from exc
    try:
        try:
            process.stdin.write(config.encode("ascii"))
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise DownloadError("Windows curl could not start the HTTPS request.") from exc
        process.stdin.close()
        yield await _read_curl_response(process)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await process.communicate()


@asynccontextmanager
async def open_public_https(*, max_bytes: int, seconds: int):
    executable = _windows_curl()
    use_windows = False
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=4, limit_per_host=2)
    async with aiohttp.ClientSession(
        connector=connector, trust_env=False, auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=seconds, connect=min(seconds, 3 if executable else 15), sock_read=20),
        headers={"Accept-Encoding": "identity"},
    ) as session:
        @asynccontextmanager
        async def request(url: str, headers: dict[str, str] | None = None, *, json_body: dict | None = None):
            nonlocal use_windows
            target = URL(url, encoded=True)
            if (target.scheme != "https" or not target.raw_host or target.port != 443
                    or target.user is not None or target.password is not None or target.fragment):
                raise DownloadError("Use a public HTTPS URL without embedded credentials.")
            try:
                ipaddress.ip_address(target.raw_host)
            except ValueError:
                pass
            else:
                raise DownloadError("Use a public archive hostname instead of an IP address.")
            data = json.dumps(json_body, separators=(",", ":")) if json_body is not None else None
            if not use_windows:
                async with AsyncExitStack() as stack:
                    try:
                        if data is None:
                            result = session.get(target, headers=headers, allow_redirects=False)
                        else:
                            result = session.post(
                                target, headers=headers, data=data.encode("ascii"), allow_redirects=False,
                            )
                        response = await stack.enter_async_context(result)
                    except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as exc:
                        cause = getattr(exc, "os_error", None)
                        if (not executable or isinstance(exc, aiohttp.ClientSSLError)
                                or isinstance(cause, (PublicAddressError, PermissionError))):
                            raise
                    else:
                        yield Response(response.status, response.headers, response.content_length, response.content.iter_chunked)
                        return
            async with _curl_request(executable, target, headers, max_bytes=max_bytes, seconds=seconds, data=data) as response:
                use_windows = True
                yield response

        yield request
