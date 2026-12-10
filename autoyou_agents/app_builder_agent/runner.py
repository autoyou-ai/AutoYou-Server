"""Own the isolated container lifecycle for a validated build plan."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from autoyou_agents.shared_tools._subprocess_env import scrubbed_subprocess_env

from .broker import BROKER
from .plan import IMAGES, BuildPlan
from .source import BuildError, project_tar


LOG_BYTES = 20_000
MAX_PREPARED_BYTES = 512 * 1024 * 1024
PREPARED_NAME = re.compile(r"prepared-[a-f0-9]{16}\.tar\.gz")
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
DOCKER_LABEL = "com.autoyou.app-builder"
LOOPBACK = "127.0.0.1"
RELAY_PORT = 8080
DOCKER_SOCKET_ENV = "AUTOYOU_APP_BUILDER_DOCKER_SOCKET"
PREVIEW_NETWORK_ENV = "AUTOYOU_APP_BUILDER_PREVIEW_NETWORK"
RUNNER_USER = "1000:1000"
CONTAINER_LIMITS = ["--user", RUNNER_USER, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--read-only", "--init", "--log-opt", "max-size=1m", "--log-opt", "max-file=1"]
SERVE = '''
umask 077
printf '%s' "$$" > /tmp/autoyou-serve.pid
"$@" > /tmp/autoyou-serve.log 2>&1
printf '%s' "$?" > /tmp/autoyou-serve.exit
'''
STOP = '''
if test -f /tmp/autoyou-serve.pid; then
    pid=$(cat /tmp/autoyou-serve.pid)
    case "$pid" in ''|*[!0-9]*) exit 1;; esac
    test "$pid" -gt 1 || exit 1
    kill -TERM "-$pid" 2>/dev/null || true
    for second in 1 2 3 4 5; do
        if ! kill -0 "-$pid" 2>/dev/null; then break; fi
        sleep 1
    done
    kill -KILL "-$pid" 2>/dev/null || true
fi
rm -f /tmp/autoyou-serve.pid /tmp/autoyou-serve.exit
'''
ARCHIVE = '''
set -- work
if test -d /tmp/.local; then set -- "$@" tmp/.local; fi
exec tar -czf - -C / -- "$@"
'''
PYTHON_STATIC = r'''
import http.server
import os
from pathlib import Path

assert Path("index.html").is_file(), "The static build has no index.html."
class Handler(http.server.SimpleHTTPRequestHandler):
    def list_directory(self, path):
        self.send_error(404)
    def send_head(self):
        if not Path(self.translate_path(self.path)).exists() and "text/html" in self.headers.get("Accept", ""):
            self.path = "/index.html"
        return super().send_head()
http.server.ThreadingHTTPServer(("0.0.0.0", int(os.environ["PORT"])), Handler).serve_forever()
'''
NODE_STATIC = r'''
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const root = fs.realpathSync('.');
fs.accessSync('index.html', fs.constants.R_OK);
const types = {'.html':'text/html; charset=utf-8','.js':'text/javascript','.mjs':'text/javascript',
  '.css':'text/css','.json':'application/json','.svg':'image/svg+xml','.png':'image/png','.jpg':'image/jpeg',
  '.webp':'image/webp','.woff2':'font/woff2','.wasm':'application/wasm','.ico':'image/x-icon'};
http.createServer((req, res) => {
  if (!['GET','HEAD'].includes(req.method)) return res.writeHead(405).end();
  try {
    const pathname = decodeURIComponent(new URL(req.url, 'http://local').pathname);
    let file = path.resolve(root, '.' + pathname);
    if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
    if (!fs.existsSync(file) && !path.extname(pathname) && (req.headers.accept || '').includes('text/html')) {
      file = path.join(root, 'index.html');
    }
    file = fs.realpathSync(file);
    const stat = fs.statSync(file);
    if (!file.startsWith(root + path.sep) || !stat.isFile()) return res.writeHead(404).end();
    res.writeHead(200, {'content-type': types[path.extname(file)] || 'application/octet-stream',
                        'content-length': stat.size});
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(file).on('error', () => res.destroy()).pipe(res);
  } catch (_) { res.writeHead(404).end(); }
}).listen(Number(process.env.PORT), '0.0.0.0');
'''


class RuntimeUnavailable(BuildError):
    """The container engine cannot start an isolated job."""


@dataclass(frozen=True)
class AppEndpoint:
    port: int | None
    fingerprint: str = ""
    path: str = "/"
    view: str = "web"
    host: str = LOOPBACK


def relay_name(job_id: str) -> str:
    return f"autoyou-app-{job_id}-relay"


def docker_executable() -> str | None:
    # Native GUI launchers can start with the system PATH rather than the
    # PATH from a terminal. Windows also ships an extensionless Docker shim.
    resolved = shutil.which("docker.exe" if sys.platform == "win32" else "docker")
    if resolved:
        return resolved
    if sys.platform == "win32":
        candidate = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/resources/bin/docker.exe"
        return str(candidate) if candidate.is_file() else None
    if sys.platform == "darwin":
        candidates = (
            Path.home() / ".docker/bin/docker",
            Path("/Applications/Docker.app/Contents/Resources/bin/docker"),
        )
        return next((str(candidate) for candidate in candidates if candidate.is_file()), None)
    return None


def run_command(argv: list[str], *, timeout: float, stdin=None, archive: BinaryIO | None = None) -> tuple[int, str]:
    """Capture a bounded diagnostic tail without handing subprocesses a shell."""
    environment = scrubbed_subprocess_env()
    if argv[1:2] == ["--host"]:
        environment.pop("DOCKER_CONTEXT", None)
    try:
        child = subprocess.Popen(argv, stdin=stdin or subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL if archive else subprocess.STDOUT,
                                 env=environment,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        raise RuntimeUnavailable("Could not start the local Docker CLI.") from exc
    tail = bytearray()
    archive_failed = False

    def capture():
        nonlocal archive_failed
        with child.stdout:
            if archive is None:
                while data := child.stdout.read(8192):
                    tail.extend(data)
                    if len(tail) > LOG_BYTES:
                        del tail[:-LOG_BYTES]
                return
            try:
                size = 0
                while data := child.stdout.read(128 * 1024):
                    size += len(data)
                    if size > MAX_PREPARED_BYTES:
                        raise OSError("The prepared build exceeds the archive limit.")
                    archive.write(data)
            except OSError:
                archive_failed = True
                with suppress(OSError):
                    child.kill()

    reader = threading.Thread(target=capture, daemon=True)
    reader.start()
    try:
        code = child.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        child.kill()
        child.wait()
        raise BuildError("The container operation timed out.") from exc
    finally:
        reader.join(timeout=3)
    if archive_failed or (archive is not None and reader.is_alive()):
        raise BuildError("The prepared runtime could not be saved within its disk limit.")
    output = tail.decode("utf-8", errors="replace")
    return code, re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", output).strip()


class DockerRunner:
    def __init__(self, job_id: str):
        if not re.fullmatch(r"[0-9a-f]{24}", job_id):
            raise ValueError("Invalid App Builder ID")
        self.name = f"autoyou-app-{job_id}"
        self.relay = relay_name(job_id)
        self.network = f"{self.name}-net"
        self.preview_network = os.getenv(PREVIEW_NETWORK_ENV, "").strip()
        dedicated_socket = os.getenv(DOCKER_SOCKET_ENV, "").strip()
        if self.preview_network or dedicated_socket:
            if not dedicated_socket or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", self.preview_network):
                raise RuntimeUnavailable("Configure both the App Builder Docker socket and its private preview network.")
            self._check_socket(dedicated_socket)
        docker = docker_executable()
        if not docker:
            raise RuntimeUnavailable("App Builder requires a local Docker engine with Linux containers.")
        self.cli = [docker]
        configured_host = os.getenv("DOCKER_HOST")
        if dedicated_socket:
            self.cli.extend(["--host", f"unix://{dedicated_socket}"])
        elif configured_host and not os.getenv("DOCKER_CONTEXT"):
            self._require_local_transport(configured_host)
            self.cli.extend(["--host", configured_host])
        else:
            context = self._engine_command(["context", "show"])
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", context):
                raise RuntimeUnavailable("App Builder could not resolve the local Docker context.")
            transport = self._engine_command(["context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}"])
            self._require_local_transport(transport)
            self.cli.extend(["--context", context])
        details = self._engine_command(["version", "--format", "{{.Server.Os}} {{.Server.Version}}"])
        match = re.fullmatch(r"linux (\d+)\..+", details)
        if not match or int(match[1]) < 28:
            raise RuntimeUnavailable("App Builder requires Docker Engine 28 or newer in Linux container mode.")
        if self.preview_network:
            try:
                mode = self.docker("network", "inspect", "--format",
                                   '{{.Driver}} {{.Internal}} {{index .Options "com.docker.network.bridge.gateway_mode_ipv4"}}',
                                   self.preview_network, timeout=12)
            except BuildError as exc:
                raise RuntimeUnavailable("App Builder's private preview network is missing from this Docker engine.") from exc
            if mode != "bridge true isolated":
                raise RuntimeUnavailable("App Builder's preview network must be an isolated internal Docker bridge.")

    @staticmethod
    def _check_socket(path: str) -> None:
        try:
            if not path.startswith("/") or not stat.S_ISSOCK(Path(path).stat().st_mode):
                raise OSError
        except OSError as exc:
            raise RuntimeUnavailable("Mount the App Builder Docker engine's Unix socket on the server container.") from exc

    @staticmethod
    def _require_local_transport(transport: str) -> None:
        if not (transport.startswith("unix:///") or transport.startswith("npipe:////./pipe/")):
            raise RuntimeUnavailable("App Builder requires a local Docker Unix socket or Windows named pipe.")

    def _engine_command(self, args: list[str]) -> str:
        code, output = run_command(self.cli + args, timeout=15)
        if code:
            raise RuntimeUnavailable("Docker is unavailable. Start the local Linux Docker engine and try again.")
        return output

    def docker(self, *args: str, timeout: float = 30, stdin=None, archive: BinaryIO | None = None) -> str:
        code, output = run_command(self.cli + list(args), timeout=timeout, stdin=stdin, archive=archive)
        if code:
            raise BuildError(output[-2000:] or f"Docker {args[0]} exited with code {code}.")
        return output

    def _remove(self, kind: str, name: str) -> None:
        code, output = run_command(self.cli + [kind, "inspect", "--format", "{{json .Labels}}" if kind == "network"
                                               else "{{json .Config.Labels}}", name], timeout=12)
        if code and ("No such" in output or "not found" in output):
            return
        try:
            labels = json.loads(output) or {}
        except ValueError:
            labels = {}
        if code or labels.get(DOCKER_LABEL) != self.name:
            raise BuildError("Could not confirm ownership of App Builder's Docker resources.")
        self.docker(kind, "rm", *(["-f"] if kind == "container" else []), name)

    def clean(self) -> None:
        self._remove("container", self.relay)
        self._remove("container", self.name)
        self._remove("network", self.network)

    def _workload_running(self) -> bool:
        template = f'{{{{index .Config.Labels "{DOCKER_LABEL}"}}}} {{{{.State.Running}}}}'
        code, output = run_command(self.cli + ["container", "inspect", "--format", template, self.name], timeout=12)
        if code and ("No such" in output or "not found" in output):
            return False
        if code or output not in {f"{self.name} true", f"{self.name} false"}:
            raise BuildError("Could not verify the app's Docker workload.")
        return output.endswith(" true")

    def running(self, port: int | None) -> bool:
        if not self._workload_running():
            return False
        if port is None:
            return True
        if self.preview_network:
            return port == RELAY_PORT and bool(self._network_ip(self.relay, self.preview_network))
        return self.docker("port", self.relay, f"{RELAY_PORT}/tcp") == f"{LOOPBACK}:{port}"

    def _network_ip(self, name: str, network: str = "") -> str:
        network_map = json.loads(self.docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", name))
        try:
            return str(ipaddress.IPv4Address(network_map[network or self.network]["IPAddress"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise BuildError("A Docker container is disconnected from its App Builder network.") from exc

    def _relay(self, plan: BuildPlan, *, building: bool, tls: tuple[str, str] | None = None, image: str = IMAGES["python"]) -> None:
        network = "bridge"
        if building:
            options = ["--env", "BUILD_PROXY=1"]
        else:
            certificate, private_key = tls
            options = ["--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=1m,uid=1000,mode=0700",
                       "--env", f"RELAY_CERT={certificate}", "--env", f"RELAY_KEY={private_key}"]
            if self.preview_network:
                network = self.preview_network
            else:
                options.extend(["--publish", f"{LOOPBACK}::{RELAY_PORT}"])
        self.docker("run", "-d", "--name", self.relay, "--label", f"{DOCKER_LABEL}={self.name}", "--network", network,
                    "--pull", "never",
                    *CONTAINER_LIMITS, "--memory", "128m", "--pids-limit", "48", "--cpus", "0.5", *options,
                    "--env", f"PROJECT_IP={self._network_ip(self.name)}", "--env", f"PROJECT_PORT={plan.port}",
                    image, "python", "-B", "-c", BROKER)
        self.docker("network", "connect", self.network, self.relay)

    def _preview_port(self, certificate: Path) -> int:
        if not self.preview_network:
            port_text = self.docker("port", self.relay, f"{RELAY_PORT}/tcp")
            match = re.fullmatch(r"127\.0\.0\.1:(\d+)", port_text)
            if not match:
                raise BuildError("Docker did not provide a loopback-only app port.")
            return int(match[1])
        # Verify the server can reach this relay independently of the app's
        # health. A disconnected deployment must not consume a model repair.
        context = ssl.create_default_context(cafile=str(certificate))
        end = time.monotonic() + 8
        while time.monotonic() < end:
            try:
                with socket.create_connection((self.relay, RELAY_PORT), timeout=2) as connection:
                    with context.wrap_socket(connection, server_hostname=self.relay):
                        return RELAY_PORT
            except OSError:
                time.sleep(0.25)
        raise RuntimeUnavailable("The AutoYou server could not reach the app relay on its private Docker network.")

    def _exec(self, plan: BuildPlan, argv: list[str], *options: str, **kwargs) -> str:
        workdir = "/work" if plan.workdir == "." else f"/work/{plan.workdir}"
        return self.docker("exec", "--workdir", workdir, *options, self.name, *argv, **kwargs)

    def _ensure_images(self, *images: str) -> None:
        # The trusted relay also uses the Python base. Docker resolves and pulls
        # only these operator-maintained image tags, independently of repo input.
        for image in dict.fromkeys(images):
            code, _ = run_command(self.cli + ["image", "inspect", image], timeout=15)
            if code:
                try:
                    self.docker("pull", image, timeout=360)
                except BuildError as exc:
                    raise RuntimeUnavailable(f"Docker could not fetch {image}. Check access to the container registry.") from exc

    def _create_workload(self, plan: BuildPlan, image: str) -> None:
        self.clean()
        self.docker("network", "create", "--internal", "--driver", "bridge",
                    "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                    "--label", f"{DOCKER_LABEL}={self.name}", self.network)
        self.docker("run", "-d", "--name", self.name, "--label", f"{DOCKER_LABEL}={self.name}", "--network", self.network,
                    "--pull", "never",
                    *CONTAINER_LIMITS, "--memory", "2g", "--memory-swap", "2g", "--pids-limit", "160", "--cpus", "2",
                    "--tmpfs", "/work:rw,exec,nosuid,nodev,size=1400m,uid=1000,gid=1000,mode=0700",
                    "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700",
                    "--env", "HOME=/tmp", "--env", "PATH=/tmp/.local/bin:/usr/local/bin:/usr/bin:/bin",
                    "--env", "PIP_DISABLE_PIP_VERSION_CHECK=1", "--env", "PYTHONUNBUFFERED=1",
                    "--env", f"PORT={plan.port}", "--env", "HOST=0.0.0.0", "--env", "BROWSER=none",
                    image, "sleep", "infinity")

    def prepare(self, source: Path, plan: BuildPlan, workspace: Path, update) -> None:
        update("preparing", "Preparing the isolated Linux runtime.")
        self._ensure_images(plan.image, IMAGES["python"])
        self._create_workload(plan, plan.image)
        archive = workspace / "runner.tar"
        try:
            project_tar(source, archive)
            with archive.open("rb") as stream:
                self.docker("exec", "-i", self.name, "tar", "-xf", "-", "-C", "/work", "--strip-components=1",
                            "--no-same-owner", timeout=90, stdin=stream)
        finally:
            archive.unlink(missing_ok=True)
        if plan.install or plan.build:
            self._relay(plan, building=True)
            proxy = f"http://{self._network_ip(self.relay)}:8888"
            options = ["--env", f"HTTPS_PROXY={proxy}", "--env", f"https_proxy={proxy}",
                       "--env", "PIP_USER=1", "--env", "PIP_INDEX_URL=https://pypi.org/simple/",
                       "--env", "npm_config_registry=https://registry.npmjs.org/"]
            for stage, argv in (("installing", plan.install), ("building", plan.build)):
                if argv:
                    update(stage, "Installing dependencies." if stage == "installing" else "Building the project.")
                    self._exec(plan, argv, *options, timeout=360)
            self._remove("container", self.relay)
        self.docker("exec", self.name, "touch", "/tmp/autoyou-prepared")

    def cache_build(self, workspace: Path) -> dict[str, str] | None:
        """Save the prepared files as an opaque archive. Only a container restores it."""
        name = f"prepared-{secrets.token_hex(8)}.tar.gz"
        path = workspace / name
        try:
            image = self.docker("container", "inspect", "--format", "{{.Image}}", self.name)
            relay_image = self.docker("image", "inspect", "--format", "{{.Id}}", IMAGES["python"])
            if not IMAGE_ID.fullmatch(image) or not IMAGE_ID.fullmatch(relay_image):
                return None
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as archive:
                self.docker("exec", self.name, "/bin/sh", "-c", ARCHIVE, timeout=120, archive=archive)
            return {"archive": name, "image": image, "relay_image": relay_image}
        except (BuildError, OSError):
            path.unlink(missing_ok=True)
            return None

    def restore(self, plan: BuildPlan, workspace: Path, cache: dict) -> AppEndpoint | None:
        name, image, relay_image = (cache.get(field, "") for field in ("archive", "image", "relay_image"))
        if not (isinstance(name, str) and PREPARED_NAME.fullmatch(name)
                and isinstance(image, str) and IMAGE_ID.fullmatch(image)
                and isinstance(relay_image, str) and IMAGE_ID.fullmatch(relay_image)):
            return None
        path = workspace / name
        if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= MAX_PREPARED_BYTES:
            return None
        for exact in dict.fromkeys((image, relay_image)):
            code, output = run_command(self.cli + ["image", "inspect", "--format", "{{.Id}}", exact], timeout=15)
            if code or output != exact:
                return None
        self._create_workload(plan, image)
        with path.open("rb") as stream:
            self.docker("exec", "-i", self.name, "tar", "-xzf", "-", "-C", "/", "--no-same-owner", timeout=120, stdin=stream)
        self.docker("exec", self.name, "touch", "/tmp/autoyou-prepared")
        return self.launch(plan, workspace, relay_image=relay_image)

    def restart(self, plan: BuildPlan, workspace: Path) -> AppEndpoint | None:
        """Start the app in a surviving workload and retain its writable files."""
        if not self._workload_running():
            return None
        prepared = self.docker("exec", self.name, "sh", "-c", "if test -f /tmp/autoyou-prepared; then echo ready; fi")
        if prepared != "ready":
            return None
        if plan.mode != "cli":
            self._remove("container", self.relay)
            self._exec(plan, ["/bin/sh", "-eu", "-c", STOP], timeout=12)
        return self.launch(plan, workspace)

    def launch(self, plan: BuildPlan, workspace: Path, *, relay_image: str = IMAGES["python"]) -> AppEndpoint:
        if plan.mode == "cli":
            self.invoke(plan, ["--help"])
            return AppEndpoint(None, view="cli")
        command = plan.run
        if plan.mode == "static":
            static = ["python", "-c", PYTHON_STATIC] if plan.stack == "python" else ["node", "-e", NODE_STATIC]
            command = ["sh", "-c", 'cd "$1" && shift && exec "$@"', "serve-static", plan.directory, *static]
        self._exec(plan, ["/usr/bin/setsid", "/bin/sh", "-c", SERVE, "serve-project", *command], "-d")
        host = self.relay if self.preview_network else LOOPBACK
        certificate_path = workspace / "relay.pem"
        certificate, private_key, fingerprint = _relay_certificate(certificate_path, host)
        self._relay(plan, building=False, tls=(certificate, private_key), image=relay_image)
        port = self._preview_port(certificate_path)
        end = time.monotonic() + 45
        while time.monotonic() < end:
            health_type = probe_http(port, plan.health_path, certificate_path, host)
            root_type = health_type if plan.health_path == "/" else probe_http(port, "/", certificate_path, host)
            if root_type and (health_type or plan.health_path == "/"):
                return AppEndpoint(port, fingerprint, view="web" if root_type == "text/html" else "api", host=host)
            schema_type = probe_http(port, "/openapi.json", certificate_path, host) if plan.mode == "web" and not root_type else None
            if schema_type == "application/json" and (plan.health_path == "/" or health_type):
                return AppEndpoint(port, fingerprint, path="/openapi.json", view="api", host=host)
            if health_type and plan.health_path != "/":
                return AppEndpoint(port, fingerprint, path=plan.health_path,
                                   view="web" if health_type == "text/html" else "api", host=host)
            if self._exec(plan, ["sh", "-c", "test ! -f /tmp/autoyou-serve.exit || cat /tmp/autoyou-serve.exit"], timeout=5):
                break
            time.sleep(0.7)
        try:
            detail = self._exec(plan, ["tail", "-c", "2000", "/tmp/autoyou-serve.log"])
        except BuildError:
            detail = ""
        raise BuildError(f"The project did not serve a healthy HTTP response on port {plan.port}. {detail}".strip())

    def invoke(self, plan: BuildPlan, arguments: list[str]) -> str:
        return self._exec(plan, [*plan.run, *arguments], timeout=30)


def _relay_certificate(path: Path, host: str = LOOPBACK) -> tuple[str, str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    identity = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AutoYou App Builder relay")])
    now = datetime.now(timezone.utc)
    name = x509.IPAddress(ipaddress.IPv4Address(LOOPBACK)) if host == LOOPBACK else x509.DNSName(host)
    certificate = (x509.CertificateBuilder().subject_name(identity).issuer_name(identity)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
                   .add_extension(x509.SubjectAlternativeName([name]), False)
                   .sign(key, hashes.SHA256()))
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    path.write_bytes(pem)
    private_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    return pem.decode("ascii"), private_pem.decode("ascii"), certificate.fingerprint(hashes.SHA256()).hex()


def verify_http(port: int, path: str, certificate: Path, host: str = LOOPBACK) -> bool:
    return probe_http(port, path, certificate, host) is not None


def probe_http(port: int, path: str, certificate: Path, host: str = LOOPBACK) -> str | None:
    origin = f"https://{host}:{port}"
    try:
        with requests.Session() as session:
            session.trust_env = False
            session.verify = str(certificate)
            with session.get(f"{origin}{path}", timeout=(2, 3), stream=True,
                             allow_redirects=False, headers={"Accept": "text/html, application/json"}) as response:
                if 200 <= response.status_code < 300:
                    return response.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0].lower()
                location = response.headers.get("Location", "")
                if response.status_code in {301, 302, 303, 307, 308} and location.startswith("/") and not location.startswith("//"):
                    with session.get(f"{origin}{location}", timeout=(2, 3), stream=True,
                                     allow_redirects=False) as destination:
                        if 200 <= destination.status_code < 300:
                            return destination.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0].lower()
    except requests.RequestException:
        pass
    return None
