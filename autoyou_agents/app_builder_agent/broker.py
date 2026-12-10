"""Trusted relay source executed in a separate, unprivileged container."""

# The repository container has only an isolated Docker network. This process
# never accepts an ingress destination from HTTP and never relays to a private
# address. Only the build-phase relay starts the package proxy listener.
BROKER = r'''
import asyncio
import ipaddress
import os
import socket
import ssl

MAX_CONNECTIONS = 48
active = 0
PACKAGE_HOSTS = {
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "nodejs.org",
}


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
    addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
        host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM), 5)
    upstream = None
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            continue
        try:
            upstream = await asyncio.wait_for(asyncio.open_connection(str(ip), 443), 6)
            break
        except (OSError, TimeoutError):
            continue
    if upstream is None:
        return
    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await writer.drain()
    await bridge(reader, writer, *upstream)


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


asyncio.run(main())
'''
