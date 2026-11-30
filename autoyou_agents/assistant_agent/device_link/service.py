# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).

"""Runs the device service inside the server process and describes it."""

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"

import asyncio
import contextlib
import hashlib
import ipaddress
import logging
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import appearance, firmware, settings as device_settings
from .hub import DeviceHub
from .pairing import PairingManager
from .registry import DeviceRegistry, clean_label
from .turns import AssistantBackend

LOGGER = logging.getLogger(__name__)

MDNS_TYPE = "_autoyou-device._tcp.local."
MAX_UPDATE_ATTEMPTS = 3
FIRMWARE_DIR = "firmware"


class DeviceService:
    def __init__(self, server: Any, backend: Optional[Any] = None) -> None:
        self.server = server
        self.backend = backend if backend is not None else AssistantBackend(server)
        self.settings = device_settings.load_settings()
        self.registry = DeviceRegistry()
        self.pairing = PairingManager()
        self.appearance = appearance.AppearanceSync()
        self.hub = DeviceHub(self.registry, self.backend, self.appearance)
        self.stale_stock: set = set()
        self.error = ""
        self._tls: Any = None
        self._servers: List[Any] = []
        self._tasks: List[asyncio.Task] = []
        self._appearance_task: Optional[asyncio.Task] = None
        self._zeroconf: Any = None
        self._zeroconf_info: Any = None
        self._running_key: Optional[tuple] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = asyncio.Lock()

    # -- identity and certificates ------------------------------------------------

    def server_id(self) -> str:
        try:
            raw = str(self.server._get_stable_server_id())
        except Exception:
            raw = self.backend.server_name()
        return hashlib.sha256(f"autoyou-device:{raw}".encode("utf-8")).hexdigest()[:24]

    def tls_material(self) -> Any:
        if self._tls is None:
            from shared import local_tls

            self._tls = local_tls.ensure_enabled(self.server._CONFIG_DIR, include_vpn_addresses=self.allow_vpn())
        return self._tls

    def ca_pem(self) -> str:
        return Path(self.tls_material().ca_cert_path).read_text(encoding="ascii")

    def ca_fingerprint(self) -> bytes:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        certificate = x509.load_pem_x509_certificate(self.ca_pem().encode("ascii"))
        return hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).digest()

    def allow_vpn(self) -> bool:
        check = getattr(self.server, "_vpn_addresses_enabled", None)
        try:
            return bool(check()) if callable(check) else False
        except Exception:
            return False

    def internal_token(self) -> str:
        load = getattr(self.server, "_load_or_create_ai_agent_internal_api_token", None)
        try:
            return str(load() or "") if callable(load) else ""
        except Exception as exc:  # noqa: BLE001 - no token means no internal access
            LOGGER.warning("Assistant devices: the internal token is unavailable: %s", type(exc).__name__)
            return ""

    # -- lifecycle ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return bool(self._tasks) and all(not task.done() for task in self._tasks)

    async def sync(self) -> bool:
        """Start, restart or stop to match the saved settings; True while running."""
        async with self._lock:
            self.settings = device_settings.load_settings()
            key = (self.settings["https_port"], self.settings["http_port"], self.settings["advertise"],
                   self.backend.server_name(), device_settings.bind_host())
            if not self.settings["enabled"]:
                await self._stop()
                self.error = ""
                return False
            if self.running and self._running_key == key:
                return True
            await self._stop()
            try:
                await self._start()
                self._running_key = key
                self.error = ""
            except OSError as exc:
                self.error = f"A port is not available: {exc.strerror or exc}"
                LOGGER.error("Assistant devices could not start: %s", self.error)
                await self._stop()
            except Exception as exc:  # noqa: BLE001 - shown on the Admin page
                self.error = f"Could not start: {type(exc).__name__}"
                LOGGER.error("Assistant devices could not start", exc_info=True)
                await self._stop()
            return self.running

    async def _start(self) -> None:
        import uvicorn

        from .web import create_pairing_app, create_secure_app

        class EmbeddedServer(uvicorn.Server):
            """The admin server owns the process signals."""

            @contextlib.contextmanager
            def capture_signals(self):
                yield

            def install_signal_handlers(self) -> None:
                return None

        self._loop = asyncio.get_running_loop()
        self._tls = None
        material = await asyncio.to_thread(self.tls_material)
        host = device_settings.bind_host()
        sockets = []
        try:
            for port in (self.settings["https_port"], self.settings["http_port"]):
                family = socket.AF_INET6 if ":" in host else socket.AF_INET
                sockets.append(socket.create_server((host, port), family=family))
        except OSError:
            for item in sockets:
                item.close()
            raise
        listeners = (
            (create_secure_app(self), self.settings["https_port"], {
                "ssl_certfile": str(material.server_cert_path), "ssl_keyfile": str(material.server_key_path)}),
            (create_pairing_app(self), self.settings["http_port"], {}),
        )
        for (app, port, tls), sock in zip(listeners, sockets):
            config = uvicorn.Config(
                app, host=host, port=port, log_level="warning", access_log=False, lifespan="off",
                ws_max_size=256 * 1024, timeout_graceful_shutdown=3.0, proxy_headers=False, **tls,
            )
            server = EmbeddedServer(config)
            self._servers.append(server)
            self._tasks.append(asyncio.ensure_future(server.serve(sockets=[sock])))
        for _ in range(200):
            if all(server.started for server in self._servers):
                break
            for task in self._tasks:
                if task.done():
                    task.result()
                    raise RuntimeError("A listener stopped while starting.")
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("The listeners did not start in time.")
        LOGGER.info("Assistant devices listening on %s (secure %s, pairing %s)", host,
                    self.settings["https_port"], self.settings["http_port"])
        self._appearance_task = asyncio.create_task(self.appearance.run(self.hub))
        if self.settings["advertise"]:
            await self._advertise(host)

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        if self._appearance_task is not None:
            self._appearance_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._appearance_task
            self._appearance_task = None
        await self._unadvertise()
        await self.hub.close()
        for server in self._servers:
            server.should_exit = True
        if self._tasks:
            done, pending = await asyncio.wait(self._tasks, timeout=8.0)
            for task in pending:
                task.cancel()
            for task in done:
                if not task.cancelled() and task.exception() is not None:
                    LOGGER.warning("Assistant device listener ended: %r", task.exception())
        self._servers = []
        self._tasks = []
        self._running_key = None

    async def _advertise(self, host: str) -> None:
        try:
            from zeroconf import IPVersion, ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf

            from shared.local_server_discovery import advertised_addresses

            addresses = advertised_addresses(host)
            if not addresses:
                return
            name = clean_label(self.backend.server_name(), 60) or "AutoYou"
            service_id = self.server_id()
            info = ServiceInfo(
                MDNS_TYPE,
                f"AutoYou-{service_id[:12]}.{MDNS_TYPE}",
                port=self.settings["http_port"],
                parsed_addresses=addresses,
                server=f"autoyou-dev-{service_id[:12]}.local.",
                properties={"v": "1", "name": name, "id": service_id,
                            "https": str(self.settings["https_port"]),
                            "compat": "1" if self.settings["allow_stock_xiaozhi"] else "0"},
            )
            zeroconf = AsyncZeroconf(interfaces=addresses, ip_version=IPVersion.V4Only)
            await (await zeroconf.async_register_service(info))
            self._zeroconf, self._zeroconf_info = zeroconf, info
        except ImportError:
            LOGGER.info("Assistant devices: install zeroconf to let devices find this computer by themselves.")
        except Exception as exc:  # noqa: BLE001 - devices can still be given the address
            LOGGER.info("Assistant device discovery is unavailable: %s", type(exc).__name__)

    async def _unadvertise(self) -> None:
        zeroconf, info = self._zeroconf, self._zeroconf_info
        self._zeroconf = self._zeroconf_info = None
        if zeroconf is None:
            return
        try:
            await (await zeroconf.async_unregister_service(info))
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("Assistant device discovery shutdown failed: %s", type(exc).__name__)
        finally:
            with contextlib.suppress(Exception):
                await zeroconf.async_close()

    # -- devices ----------------------------------------------------------------------

    def device_list(self) -> List[Dict[str, Any]]:
        result = []
        for device in self.registry.list():
            item = {**device.public(), **self.hub.state(device.device_id)}
            update = self.registry.pending_update(device.device_id)
            item["pending_update"] = {"version": update["version"]} if update else None
            result.append(item)
        return result

    def find_device_id(self, wanted: str) -> Optional[str]:
        """A device by id or name; empty means the one that spoke last."""
        text = wanted.strip().casefold()
        if not text:
            return self.hub.default_device()
        devices = self.registry.list()
        for device in devices:
            if text in (device.device_id.casefold(), device.name.casefold()):
                return device.device_id
        partial = [device for device in devices if text in device.name.casefold()]
        return partial[0].device_id if len(partial) == 1 else None

    def addresses(self) -> List[str]:
        host = device_settings.bind_host()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return [host]
        if not address.is_unspecified:
            return [host]
        try:
            from shared.local_server_discovery import advertised_addresses

            return advertised_addresses(host)
        except Exception:
            return []

    def status(self) -> Dict[str, Any]:
        return {
            "settings": self.settings,
            "running": self.running,
            "error": self.error,
            "addresses": self.addresses(),
            "server_name": self.backend.server_name(),
            "server_id": self.server_id(),
            "wake": self._wake_summary(),
            "appearance": {"revision": self.appearance.revision, "state": self.appearance.state},
            "code_entry_locked_seconds": int(self.pairing.locked_for()),
        }

    def _wake_summary(self) -> Dict[str, Any]:
        try:
            return self.backend.wake_summary()
        except Exception as exc:  # noqa: BLE001 - the page then says nothing about it
            LOGGER.debug("Assistant device wake word summary unavailable: %s", exc)
            return {}

    # -- over-the-air updates ------------------------------------------------------------

    def _firmware_path(self, device_id: str) -> Path:
        directory = device_settings.device_dir() / FIRMWARE_DIR
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"{device_id}.bin"

    def set_update(self, device_id: str, data: bytes) -> Dict[str, str]:
        """Keep an application image for this device; installed at its next check."""
        device = self.registry.get(device_id)
        if device is None:
            raise ValueError("No such device.")
        if device.capabilities is not None and not device.capabilities["firmware_update"]:
            raise ValueError("This device does not support firmware updates from AutoYou.")
        info = firmware.inspect_image(data)
        if info["chip"] != "esp32s3":
            raise ValueError(f"This image is for {info['chip']}, not for an ESP32-S3 device.")
        if device.board and not firmware.names_board(data, device.board):
            raise ValueError(f"This image was not built for this device's board ({device.board}).")
        self._firmware_path(device_id).write_bytes(data)
        self.registry.set_update(device_id, {**info, "attempts": 0})
        return info

    def clear_update(self, device_id: str) -> None:
        self.registry.set_update(device_id, None)
        with contextlib.suppress(OSError):
            self._firmware_path(device_id).unlink()

    def offer_update(self, device_id: str, report: Dict[str, str]) -> Optional[Dict[str, Any]]:
        update = self.registry.pending_update(device_id)
        if update is None:
            return None
        if report.get("elf_sha256") and report["elf_sha256"] == update.get("elf_sha256"):
            LOGGER.info("Assistant device %s now runs the update", device_id)
            self.clear_update(device_id)
            return None
        attempts = int(update.get("attempts") or 0)
        if attempts >= MAX_UPDATE_ATTEMPTS or not self._firmware_path(device_id).is_file():
            LOGGER.warning("Assistant device %s did not take the update; giving up", device_id)
            self.clear_update(device_id)
            return None
        self.registry.set_update(device_id, {**update, "attempts": attempts + 1})
        return update

    def update_file(self, device_id: str) -> Optional[Path]:
        if self.registry.pending_update(device_id) is None:
            return None
        path = self._firmware_path(device_id)
        return path if path.is_file() else None

    async def remove_device(self, device_id: str) -> bool:
        link = self.hub.links.get(device_id)
        if link is not None:
            with contextlib.suppress(Exception):
                await link.send({"type": "command", "command": "unpair"})
        self.clear_update(device_id)
        removed = self.registry.remove(device_id)
        await self.hub.disconnect(device_id)
        return removed


_SERVICE: Optional[DeviceService] = None


def get_service(server: Any) -> DeviceService:
    global _SERVICE
    if _SERVICE is None or _SERVICE.server is not server:
        _SERVICE = DeviceService(server)
    return _SERVICE


async def sync_device_service(server: Any) -> bool:
    """Called wherever the server (re)starts its companion services."""
    if _SERVICE is None and not device_settings.load_settings()["enabled"]:
        return False
    return await get_service(server).sync()


async def stop_device_service() -> None:
    if _SERVICE is not None:
        await _SERVICE.stop()


async def announce_on_device(device_id: str, message: str) -> Dict[str, Any]:
    """Speak a scheduled message on a speaker; the scheduler retries failures."""
    service = _SERVICE
    if service is None or not service.running or service._loop is None:
        return {"status": "error", "message": "Speaker devices are turned off."}
    try:
        if service._loop is asyncio.get_running_loop():
            await service.hub.announce(device_id, message)
        else:
            future = asyncio.run_coroutine_threadsafe(service.hub.announce(device_id, message), service._loop)
            await asyncio.wait_for(asyncio.wrap_future(future), 90)
    except Exception as exc:  # noqa: BLE001 - offline or no voice: retried later
        return {"status": "error", "message": str(exc) or "The speaker is not connected."}
    return {"status": "success", "message": "Spoken on the speaker."}
