"""Trusted relay source executed in a separate, unprivileged container."""

from urllib.parse import urlsplit


REGISTRY_UNAVAILABLE = "App Builder package registry unavailable"
REGISTRY_FAILURES_PATH = "/tmp/autoyou-package-registry-failures"


def registry_proxy_environment(url: str, no_proxy: str) -> dict[str, str]:
    """Validate the server's existing HTTPS proxy as an HTTP CONNECT endpoint."""
    if not url:
        return {}
    try:
        proxy = urlsplit(url)
        if (proxy.scheme != "http" or not proxy.hostname or proxy.username is not None or proxy.password is not None
                or proxy.path not in ("", "/") or proxy.query or proxy.fragment or proxy.port == 0
                or any(character.isspace() for character in url)):
            raise ValueError
        return {"REGISTRY_PROXY_HOST": proxy.hostname, "REGISTRY_PROXY_PORT": str(proxy.port or 80),
                "REGISTRY_NO_PROXY": no_proxy}
    except ValueError as exc:
        raise ValueError("Use an HTTP CONNECT endpoint without embedded credentials for App Builder's HTTPS proxy.") from exc


# The repository container has only an isolated Docker network. This process
# never accepts an ingress destination from HTTP and never relays to a private
# address. Only the build-phase relay starts the package proxy listener.
BROKER = (f"REGISTRY_UNAVAILABLE = {REGISTRY_UNAVAILABLE!r}\n"
          f"REGISTRY_FAILURES_PATH = {REGISTRY_FAILURES_PATH!r}\n") + r'''
import asyncio
import contextlib
import http.client
import http.server
import ipaddress
import os
import socket
import ssl
import threading
import time
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import proxy_bypass_environment

MAX_CONNECTIONS = 48
REGISTRY_ADDRESS_TIMEOUT = 6
REGISTRY_CONNECT_BUDGET = 12
active = 0
registry_failures = set()
registry_lock = threading.Lock()
PROXY_HOST = os.getenv("REGISTRY_PROXY_HOST", "")
PROXY_PORT = int(os.getenv("REGISTRY_PROXY_PORT", "80"))
PROXY_EXCLUSIONS = {"no": os.getenv("REGISTRY_NO_PROXY", "")}
PACKAGE_HOSTS = {
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "nodejs.org",
}
BUILD_STACK = os.getenv("BUILD_STACK")
if BUILD_STACK == "node":
    PACKAGE_HOSTS.add("registry.yarnpkg.com")
elif BUILD_STACK == "go":
    PACKAGE_HOSTS = {"sum.golang.org"}
elif BUILD_STACK == "rust":
    PACKAGE_HOSTS = {"index.crates.io", "static.crates.io"}
elif BUILD_STACK == "dotnet":
    PACKAGE_HOSTS = {"api.nuget.org", "globalcdn.nuget.org"}
elif BUILD_STACK == "java":
    PACKAGE_HOSTS = {"repo.maven.apache.org", "repo1.maven.org"}
elif BUILD_STACK == "php":
    PACKAGE_HOSTS = {"repo.packagist.org", "packagist.org", "api.github.com", "codeload.github.com", "github.com",
                     "registry.npmjs.org", "fonts.bunny.net", "fonts.googleapis.com", "fonts.gstatic.com"}


def public_addresses(records):
    for _, _, _, _, address in records:
        ip = ipaddress.ip_address(address[0])
        if ip.is_global and not ip.is_multicast and not ip.is_reserved:
            yield str(ip)


def use_registry_proxy(host):
    return bool(PROXY_HOST) and not proxy_bypass_environment(host, PROXY_EXCLUSIONS)


def open_registry_tunnel(address, timeout):
    # Only validated public IPs reach CONNECT. The package client still
    # performs TLS against the registry's original hostname.
    with contextlib.closing(http.client.HTTPConnection(PROXY_HOST, PROXY_PORT, timeout=timeout)) as proxy:
        proxy.set_tunnel(address, port=443)
        try:
            proxy.connect()
        except http.client.HTTPException as exc:
            raise OSError("Invalid registry proxy response") from exc
        raw, proxy.sock = proxy.sock, None
        return raw


async def registry_upstream(host, address, timeout):
    if not use_registry_proxy(host):
        return await asyncio.wait_for(asyncio.open_connection(address, 443), timeout)
    raw = await asyncio.to_thread(open_registry_tunnel, address, timeout)
    try:
        return await asyncio.open_connection(sock=raw)
    except BaseException:
        raw.close()
        raise


def record_registry_connection(host, reachable):
    with registry_lock:
        if (host not in registry_failures) == reachable:
            return
        if reachable:
            registry_failures.remove(host)
        else:
            registry_failures.add(host)
        pending = REGISTRY_FAILURES_PATH + ".pending"
        with contextlib.suppress(OSError):
            with open(pending, "w", encoding="ascii") as stream:
                stream.write("\n".join(sorted(registry_failures)))
            os.replace(pending, REGISTRY_FAILURES_PATH)


async def pipe(reader, writer):
    while data := await asyncio.wait_for(reader.read(64 * 1024), 60):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()
    else:
        writer.close()


async def bridge(reader, writer, upstream_reader, upstream_writer):
    peers = [asyncio.create_task(pipe(reader, upstream_writer)),
             asyncio.create_task(pipe(upstream_reader, writer))]
    try:
        await asyncio.gather(*peers)
    finally:
        for peer in peers:
            peer.cancel()
        await asyncio.gather(*peers, return_exceptions=True)
        upstream_writer.close()


async def ingress(reader, writer):
    upstream = await asyncio.wait_for(asyncio.open_connection(
        os.environ["PROJECT_IP"], int(os.environ["PROJECT_PORT"])), 4)
    await bridge(reader, writer, *upstream)


async def egress(reader, writer):
    header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 6)
    method, authority, _ = header.split(b"\r\n", 1)[0].decode("ascii").split(" ")
    host, _, port = authority.lower().partition(":")
    if method != "CONNECT" or host not in PACKAGE_HOSTS or port != "443":
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        return
    try:
        addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM), 5)
    except (OSError, TimeoutError):
        addresses = []
    upstream = None
    candidates = tuple(dict.fromkeys(public_addresses(addresses)))
    deadline = time.monotonic() + REGISTRY_CONNECT_BUDGET
    for index, address in enumerate(candidates):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Leave time for later DNS answers when a registry IP is unreachable.
        timeout = min(REGISTRY_ADDRESS_TIMEOUT, remaining / (len(candidates) - index))
        try:
            upstream = await registry_upstream(host, address, timeout)
            break
        except (OSError, TimeoutError):
            continue
    if upstream is None:
        record_registry_connection(host, False)
        writer.write(f"HTTP/1.1 503 {REGISTRY_UNAVAILABLE}\r\nContent-Length: 0\r\n\r\n".encode("ascii"))
        await writer.drain()
        return
    record_registry_connection(host, True)
    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await writer.drain()
    await bridge(reader, writer, *upstream)


GO_REGISTRY = "https://proxy.golang.org"
GO_MODULE_LIMIT = 512 * 1024 * 1024


def go_download_target(url):
    target = urlsplit(url)
    if target.scheme != "https" or target.port not in (None, 443) or target.username is not None or target.fragment:
        raise ValueError("Unexpected Go registry download URL")
    if target.hostname == "proxy.golang.org":
        return target
    path = unquote(target.path)
    if (target.hostname == "storage.googleapis.com" and path.startswith("/proxy-golang-org-prod/")
            and "\\" not in path and not {".", ".."}.intersection(path.split("/"))):
        return target
    raise ValueError("Unexpected Go registry redirect")


class PublicRegistryConnection(http.client.HTTPSConnection):
    def connect(self):
        records = socket.getaddrinfo(self.host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM)
        for address in public_addresses(records):
            try:
                if use_registry_proxy(self.host):
                    raw = open_registry_tunnel(address, self.timeout)
                else:
                    raw = socket.create_connection((address, 443), self.timeout)
                try:
                    self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                except Exception:
                    raw.close()
                    raise
                return
            except OSError:
                continue
        raise OSError("Could not reach the public package registry")


class GoModuleRequest(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        # The caller provides only a Go proxy protocol path. Only the official
        # registry can send this fetcher to its signed Cloud Storage archive.
        if not self.path.startswith("/") or self.path.startswith("//") or any(c in self.path for c in "?#\r\n\\"):
            self.send_error(400)
            return
        url = GO_REGISTRY + self.path
        headers_sent = False
        target = None
        try:
            for _ in range(4):
                target = go_download_target(url)
                path = target.path + ("?" + target.query if target.query else "")
                with contextlib.closing(PublicRegistryConnection(target.hostname, timeout=15)) as connection:
                    connection.request("GET", path)
                    with connection.getresponse() as response:
                        record_registry_connection(target.hostname, True)
                        if response.status in (301, 302, 303, 307, 308):
                            url = urljoin(url, response.getheader("Location") or "")
                            continue
                        length = response.getheader("Content-Length")
                        if length is not None and not 0 <= int(length) <= GO_MODULE_LIMIT:
                            self.send_error(413)
                            return
                        self.send_response(response.status)
                        if length is not None:
                            self.send_header("Content-Length", str(int(length)))
                        headers_sent = True
                        self.end_headers()
                        remaining = GO_MODULE_LIMIT + 1
                        while (chunk := response.read(min(64 * 1024, remaining))) and len(chunk) < remaining:
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                        return
            self.send_error(502)
        except OSError:
            if not headers_sent:
                if target is not None:
                    record_registry_connection(target.hostname, False)
                self.send_error(503, REGISTRY_UNAVAILABLE)
        except (ValueError, http.client.HTTPException):
            if not headers_sent:
                self.send_error(502)


class GoModuleServer(http.server.ThreadingHTTPServer):
    request_queue_size = 16

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address


def listen(handler):
    async def serve(reader, writer):
        global active
        if active >= MAX_CONNECTIONS:
            writer.close()
            return
        active += 1
        try:
            await handler(reader, writer)
        except (TimeoutError, OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()
            active -= 1
    return serve


async def main():
    if os.getenv("BUILD_PROXY") == "1":
        server = await asyncio.start_server(listen(egress), "0.0.0.0", 8888, limit=8192)
        if BUILD_STACK == "go":
            modules = GoModuleServer(("0.0.0.0", 8889), GoModuleRequest)
            threading.Thread(target=modules.serve_forever, daemon=True).start()
    elif os.getenv("APP_LOOPBACK_BRIDGE") == "1":
        server = await asyncio.start_server(listen(ingress), os.environ["APP_BRIDGE_IP"], 0, limit=64 * 1024)
        print(server.sockets[0].getsockname()[1], flush=True)
    else:
        for file, variable in (("/tmp/relay.crt", "RELAY_CERT"), ("/tmp/relay.key", "RELAY_KEY")):
            with open(file, "x") as stream:
                stream.write(os.environ.pop(variable))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain("/tmp/relay.crt", "/tmp/relay.key")
        server = await asyncio.start_server(listen(ingress), "0.0.0.0", 8080, limit=64 * 1024,
                                            ssl=context, ssl_handshake_timeout=6)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
'''
