"""Own the isolated container lifecycle for a validated build plan."""

from __future__ import annotations

import base64
import hashlib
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
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from autoyou_agents.shared_tools._subprocess_env import scrubbed_subprocess_env
from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .broker import BROKER, REGISTRY_FAILURES_PATH, REGISTRY_UNAVAILABLE, registry_proxy_environment
from .container_plan import (SECRET_NAMES, data_mounts, image_repository, public_image, published_app_environment,
                             published_app_secrets, runtime_user)
from .fastapi_project import ADAPT_FRONTEND, INITIAL_EMAIL, credentials
from .php_runtime import LARAVEL_APP_KEY, LARAVEL_INITIALIZE, PHP_RECIPE_LABEL, php_image_recipe
from .plan import (BUILD_CACHE_DIR, DEFAULT_DATA_DIRS, DEFAULT_IMAGE_VERSIONS, DOTNET_PUBLISH_DIR, IMAGES, MAVEN_APP,
                   NATIVE_APP, PYTHON_ENV_DIR, RUNNER_USER_BIN, BuildPlan, FrontendPlan)
from .project_edits import ProjectEdit, edited_files
from .services import MYSQL_SERVICES, SERVICE_VERSIONS, CompanionService, service_password
from .source import MAX_SOURCE_BYTES, BuildError, extract_archive, project_tar
from .static_site import verify_static_site
from .vite_preview import vite_router_config


LOG_BYTES = 20_000
MAX_PREPARED_BYTES = 512 * 1024 * 1024
MAX_OPENAPI_BYTES = 1024 * 1024
PREPARED_NAME = re.compile(r"prepared-[a-f0-9]{16}\.tar\.gz")
FRONTEND_NAME = re.compile(r"frontend-[a-f0-9]{16}\.tar")
FRONTEND_IMAGE = "nginx:stable-alpine"
MAX_FRONTEND_ARCHIVE_BYTES = MAX_SOURCE_BYTES + 32 * 1024 * 1024
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
DJANGO_SIGNING_KEY = re.compile(r"autoyou-django-[a-f0-9]{64}")
DOCKER_LABEL = "com.autoyou.app-builder"
LOOPBACK = "127.0.0.1"
RELAY_PORT = 8080
GO_MODULE_PORT = 8889
STARTUP_TIMEOUT = 45
DESKTOP_STARTUP_TIMEOUT = 60
PREFERRED_PORT_WAIT = 6
LISTENER_STABILITY = 1
WSL_ENGINE_GUIDANCE = "Enable Docker Desktop WSL integration for this distro or start a Docker Engine inside it."
DOCKER_SOCKET_ENV = "AUTOYOU_APP_BUILDER_DOCKER_SOCKET"
PREVIEW_NETWORK_ENV = "AUTOYOU_APP_BUILDER_PREVIEW_NETWORK"
RUNNER_USER = "1000:1000"
PHP_IMAGE_BUILD_LOCK = threading.Lock()
NODE_TOOL_PREFIX = "/tmp/.local"
NPM_REGISTRY = "https://registry.npmjs.org/"
UV_VERSION = "0.13.14"
UV_TOOL_PREFIX = f"{BUILD_CACHE_DIR}/uv-tool"
POETRY_VERSION = "2.5.3"
POETRY_TOOL_ENV = f"{BUILD_CACHE_DIR}/poetry-tool"
MAVEN_SETTINGS = "/tmp/autoyou-maven-settings.xml"
MAVEN_PROXY_SETTINGS = """<settings><proxies><proxy>
  <id>autoyou</id><active>true</active><protocol>http</protocol><host>{host}</host><port>8888</port>
</proxy></proxies></settings>"""
WRITE_MAVEN_SETTINGS = 'umask 077; printf "%s\\n" "$1" > "$2"'
STAGE_MAVEN_APP = r'''
scratch=$(mktemp /tmp/autoyou-maven-XXXXXXXX.java)
trap 'rm -f -- "$scratch"' EXIT
printf '%s\n' "$1" > "$scratch"
java "$scratch" "$2"
'''
MAVEN_ARTIFACT_SELECTOR = '''
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.jar.JarFile;

class SelectArtifact {
    public static void main(String[] args) throws Exception {
        var launchPath = Path.of(args[0]);
        var candidates = new ArrayList<Path>();
        var bootCandidates = new ArrayList<Path>();
        try (var files = Files.newDirectoryStream(launchPath.getParent())) {
            for (var path : files) {
                var name = path.getFileName().toString();
                if (path.equals(launchPath) || !Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)
                        || !(name.endsWith(".jar") || name.endsWith(".war"))) {
                    continue;
                }
                try (var archive = new JarFile(path.toFile(), false)) {
                    var manifest = archive.getManifest();
                    if (manifest == null) continue;
                    var attributes = manifest.getMainAttributes();
                    var main = attributes.getValue("Main-Class");
                    if (main == null || main.isBlank()) continue;
                    candidates.add(path);
                    if (main.startsWith("org.springframework.boot.loader.") && attributes.getValue("Start-Class") != null) {
                        bootCandidates.add(path);
                    }
                }
            }
        }
        List<Path> outputs = bootCandidates.isEmpty() ? candidates : bootCandidates;
        if (outputs.size() != 1) {
            System.err.println("Expected one executable Maven archive in target. Specify the archive path if the project builds several.");
            System.exit(1);
        }
        // Keep the launch link alongside the archive so relative class paths still resolve.
        Files.deleteIfExists(launchPath);
        Files.createSymbolicLink(launchPath, outputs.get(0).getFileName());
    }
}
'''
CONTAINER_LIMITS = [
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--init", "--log-driver", "local",
    "--log-opt", "max-size=1m", "--log-opt", "max-file=1", "--log-opt", "compress=false",
    # Docker can inject proxy URLs from its client configuration at container
    # creation. Only the trusted build relay receives a server proxy address.
    "--env", "HTTPS_PROXY=", "--env", "https_proxy=", "--env", "HTTP_PROXY=", "--env", "http_proxy=",
    "--env", "ALL_PROXY=", "--env", "all_proxy=", "--env", "FTP_PROXY=", "--env", "ftp_proxy=",
    "--env", "NO_PROXY=", "--env", "no_proxy=",
]
FRONTEND_CONFIG = """
worker_processes 1;
pid /tmp/nginx.pid;
error_log stderr warn;
events {{ worker_connections 64; }}
http {{
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    server_tokens off;
    access_log off;
    client_body_temp_path /tmp/client;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    client_max_body_size 2m;
    map $http_upgrade $connection_upgrade {{
        default upgrade;
        '' close;
    }}
    server {{
        listen {port};
        root /site;
        index index.html;
        disable_symlinks on;
        absolute_redirect off;
        location / {{
            try_files $uri $uri/ {fallback};
        }}
        location {prefix} {{
            proxy_pass http://{backend}{rewrite};
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection $connection_upgrade;
            proxy_buffering off;
            proxy_ignore_headers X-Accel-Redirect;
            proxy_read_timeout 300s;
        }}
    }}
}}
"""
POSTGRES_HEALTH = 'pg_isready -q -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
POSTGRES_SETUP = r'''
psql --no-psqlrc --quiet --host /var/run/postgresql --username "$POSTGRES_USER" --dbname postgres \
    --set ON_ERROR_STOP=1 --set app_user="$AUTOYOU_POSTGRES_USER" --set app_db="$AUTOYOU_POSTGRES_DATABASE" \
    --set app_password="$AUTOYOU_POSTGRES_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'app_user') \gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
              :'app_user', :'app_password') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'app_db', :'app_user')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'app_db') \gexec
ALTER DATABASE :"app_db" OWNER TO :"app_user";
SQL
'''
REDIS_HEALTH = 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw ping | grep -qx PONG'
MYSQL_HEALTH = ('MYSQL_PWD="$MYSQL_PASSWORD" {client} --protocol=TCP --host=127.0.0.1 --connect-timeout=2 '
                '--user="$MYSQL_USER" --database="$MYSQL_DATABASE" --batch --execute "SELECT 1" >/dev/null')
RUN_REDIS = '''
exec redis-server --requirepass "$REDIS_PASSWORD" --dir /data --appendonly yes \
    --maxmemory 64mb --maxmemory-policy noeviction
'''
INIT_DATA_VOLUME = '''
case $(stat -c '%u:%g' /data) in
    0:0) chmod 0700 /data && chown "$1" /data ;;
    "$1") ;;
    *) exit 1 ;;
esac
'''
LINK_DATA_DIRS = '''
[ "${AUTOYOU_APP_DATA_DIR:-}" = /data ] || exit 0
[ ! -f /tmp/autoyou-data-linked ] || exit 0
umask 077
for name do
    [ ! -L "$name" ] || continue
    [ ! -e "$name" ] || [ -d "$name" ] || continue
    target=/data/$name
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then
        if [ -d "$name" ]; then
            seed=$(mktemp -d /data/.autoyou-seed.XXXXXXXX)
            trap 'rm -rf -- "$seed"' EXIT
            cp -a -- "$name/." "$seed/"
            mv -T -- "$seed" "$target"
            trap - EXIT
        else
            mkdir -- "$target"
        fi
    fi
    [ -d "$target" ] && [ ! -L "$target" ] || exit 1
    if [ -d "$name" ]; then rm -rf -- "$name"; fi
    ln -sT -- "$target" "$name"
done
touch /tmp/autoyou-data-linked
'''
SERVE = '''
umask 077
printf '%s' "$$" > /tmp/autoyou-serve.pid
"$@" > /tmp/autoyou-serve.log 2>&1
printf '%s' "$?" > /tmp/autoyou-serve.exit
'''
START_COMMAND_EXITED = "The start command exited."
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
LISTENING_ADDRESSES = '''
if [ -f /tmp/autoyou-serve.exit ]; then
    printf 'exited\n'
elif [ -r /proc/net/tcp ]; then
    set -- /proc/net/tcp
    if [ -r /proc/net/tcp6 ]; then set -- "$@" /proc/net/tcp6; fi
    awk 'FNR > 1 && $4 == "0A" {print $2}' "$@"
else
    printf 'unavailable\n'
fi
'''
ARCHIVE = '''
set -- work
if test -d /tmp/.local; then set -- "$@" tmp/.local; fi
exec tar -czf - -C / -- "$@"
'''
WAIT_FOR_PACKAGE_RELAY = r'''
import socket
import sys
import time

deadline = time.monotonic() + 8
for port in sys.argv[1:]:
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)
    else:
        raise SystemExit("Package relay did not start")
'''
CLEAR_BUILD_CACHE = '''
find -P "$1" -type d -exec chmod u+w {} +
find -P "$1" -mindepth 1 -delete
'''
CHECK_NODE_PACKAGE = '''
const fs = require('node:fs');
const crypto = require('node:crypto');
const [path, algorithm, expected] = process.argv.slice(1);
const actual = crypto.createHash(algorithm).update(fs.readFileSync(path)).digest('hex');
if (actual !== expected) {
    console.error("The package manager download did not match the project's checksum.");
    process.exitCode = 1;
}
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
    def end_headers(self):
        if self.path == "/index.html":
            self.send_header("Content-Location", self.path)
        super().end_headers()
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
    const extension = path.extname(file);
    const headers = {'content-type': types[extension] || 'application/octet-stream', 'content-length': stat.size};
    if (extension === '.html') {
      headers['content-location'] = '/' + path.relative(root, file).split(path.sep).map(encodeURIComponent).join('/');
    }
    res.writeHead(200, headers);
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(file).on('error', () => res.destroy()).pipe(res);
  } catch (_) { res.writeHead(404).end(); }
}).listen(Number(process.env.PORT), '0.0.0.0');
'''


class RuntimeUnavailable(BuildError):
    """The container engine cannot start an isolated job."""


class DockerCommandError(BuildError):
    def __init__(self, command: str, code: int, output: str):
        super().__init__(output[-2000:] or f"Docker {command} exited with code {code}.")
        self.output = output


class FrontendBuildError(BuildError):
    def __init__(self, cause: BuildError):
        super().__init__(f"The frontend build failed. {cause}")
        self.cause = cause


@dataclass(frozen=True)
class AppEndpoint:
    port: int | None
    fingerprint: str = ""
    path: str = "/"
    view: str = "web"
    host: str = LOOPBACK
    openapi_path: str = ""
    health_path: str = ""


def _project_listeners(output: str, project_ip: str) -> dict[int, str]:
    # Linux reports these addresses in little-endian 32-bit words. Ignore
    # bridge infrastructure such as Docker's DNS socket on 127.0.0.11.
    app_ipv4 = ipaddress.IPv4Address(project_ip).packed[::-1].hex().upper()
    destinations = {
        "00000000": "", app_ipv4: "",
        "00000000000000000000000000000000": "",
        f"0000000000000000FFFF0000{app_ipv4}": "",
        "0100007F": LOOPBACK, "00000000000000000000000001000000": "::1",
    }
    listeners = {}
    for line in output.splitlines():
        address, _, value = line.partition(":")
        if address not in destinations or not re.fullmatch(r"[A-Fa-f0-9]{4}", value):
            continue
        port = int(value, 16)
        destination = destinations[address]
        if port >= 1024 and (port not in listeners or not destination):
            listeners[port] = destination
    return listeners


def relay_name(job_id: str) -> str:
    return f"autoyou-app-{job_id}-relay"


def docker_executable() -> str | None:
    # Native GUI launchers can start with the system PATH rather than the
    # PATH from a terminal. Windows also ships an extensionless Docker shim.
    resolved = shutil.which("docker.exe" if sys.platform == "win32" else "docker")
    if resolved and sys.platform == "linux" and os.getenv("WSL_DISTRO_NAME"):
        windows_cli = shutil.which("docker.exe")
        if windows_cli and resolved == os.path.splitext(windows_cli)[0]:
            return shutil.which("docker", path=os.defpath)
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


def run_command(argv: list[str], *, timeout: float, stdin=None, archive: BinaryIO | None = None,
                env: dict[str, str] | None = None) -> tuple[int, str]:
    """Capture a bounded diagnostic tail without handing subprocesses a shell."""
    environment = scrubbed_subprocess_env()
    if argv[1:2] == ["--host"]:
        environment.pop("DOCKER_CONTEXT", None)
    if env:
        environment.update(env)
        if sys.platform == "linux" and os.getenv("WSL_DISTRO_NAME") and argv[0].lower().endswith(".exe"):
            # WSL only forwards explicitly shared variables to the Windows CLI.
            def inherited(flag: str) -> bool:
                name = flag.split("/", 1)[0]
                return name in environment and name not in env

            shared = [flag for flag in environment.get("WSLENV", "").split(":") if inherited(flag)]
            environment["WSLENV"] = ":".join([*shared, *(f"{name}/w" for name in env)])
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
    def __init__(self, job_id: str, *, start_engine: bool = False):
        if not re.fullmatch(r"[0-9a-f]{24}", job_id):
            raise ValueError("Invalid App Builder ID")
        self.name = f"autoyou-app-{job_id}"
        self.relay = relay_name(job_id)
        self.loopback_bridge = f"{self.name}-loopback"
        self.frontend_name = f"{self.name}-frontend"
        self.frontend_archive = ""
        self.container_cache: dict[str, str] = {}
        self.container_secrets: tuple[str, ...] = ()
        self.prepared_frontend: tuple[FrontendPlan, tuple[ProjectEdit, ...]] | None = None
        self.network = f"{self.name}-net"
        self.data_volume = f"{self.name}-data"
        self.preview_network = os.getenv(PREVIEW_NETWORK_ENV, "").strip()
        dedicated_socket = os.getenv(DOCKER_SOCKET_ENV, "").strip()
        if self.preview_network or dedicated_socket:
            if not dedicated_socket or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", self.preview_network):
                raise RuntimeUnavailable("Configure both the App Builder Docker socket and its private preview network.")
            self._check_socket(dedicated_socket)
        configured_host = os.getenv("DOCKER_HOST")
        configured_context = os.getenv("DOCKER_CONTEXT")
        wsl = sys.platform == "linux" and bool(os.getenv("WSL_DISTRO_NAME"))
        allow_windows_cli = wsl and not (dedicated_socket or configured_host or configured_context)
        docker = docker_executable()
        self.wsl_windows_cli = False
        if not docker and allow_windows_cli:
            docker = shutil.which("docker.exe")
            self.wsl_windows_cli = bool(docker)
        if not docker:
            if wsl:
                raise RuntimeUnavailable(WSL_ENGINE_GUIDANCE)
            raise RuntimeUnavailable("App Builder requires a local Docker engine with Linux containers.")
        self.cli = [docker]
        transport = configured_host or ""
        if dedicated_socket:
            transport = f"unix://{dedicated_socket}"
            self.cli.extend(["--host", transport])
        elif configured_host and not configured_context:
            self._require_local_transport(configured_host)
            self.cli.extend(["--host", configured_host])
        else:
            context, transport = self._current_context()
            if (allow_windows_cli and not self.wsl_windows_cli and context == "default"
                    and transport == "unix:///var/run/docker.sock" and not Path("/var/run/docker.sock").is_socket()):
                windows_cli = shutil.which("docker.exe")
                if windows_cli:
                    self.cli = [windows_cli]
                    self.wsl_windows_cli = True
                    context, transport = self._current_context()
            self.cli.extend(["--context", context])
        self.transport = transport
        version = ["version", "--format", "{{.Server.Os}} {{.Server.Version}}"]
        try:
            details = self._engine_command(version)
        except BuildError:
            # Package tests use temporary AppData. Starting Docker there creates a separate disk.
            can_start_desktop = start_engine and not (dedicated_socket or os.getenv("AUTOYOU_TEST_ROOT"))
            launcher = self._desktop_launcher(transport) if can_start_desktop else None
            if not launcher:
                raise
            details = self._wait_for_desktop(launcher, version)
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

    def _current_context(self) -> tuple[str, str]:
        context = self._engine_command(["context", "show"])
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", context):
            raise RuntimeUnavailable("App Builder could not resolve the local Docker context.")
        transport = self._engine_command(["context", "inspect", context, "--format", "{{.Endpoints.docker.Host}}"])
        self._require_local_transport(transport)
        return context, transport

    def _desktop_launcher(self, transport: str) -> str | None:
        if sys.platform == "win32" or self.wsl_windows_cli:
            if transport.lower() == "npipe:////./pipe/dockerdesktoplinuxengine":
                return self.cli[0]
            return None
        if not transport.startswith("unix:///"):
            return None
        with suppress(OSError, RuntimeError):
            socket_path = Path(transport.removeprefix("unix://")).resolve()
            if sys.platform == "linux" and os.getenv("WSL_DISTRO_NAME"):
                if socket_path.is_relative_to("/mnt/wsl/docker-desktop"):
                    return shutil.which("docker.exe")
            desktop_socket = ".docker/run/docker.sock" if sys.platform == "darwin" else ".docker/desktop/docker.sock"
            if socket_path == (Path.home() / desktop_socket).resolve():
                return self.cli[0]
        return None

    def _wait_for_desktop(self, launcher: str, version: list[str]) -> str:
        state = None
        with suppress(BuildError, ValueError):
            code, output = run_command([launcher, "desktop", "status", "--format", "json"], timeout=5)
            status = json.loads(output) if not code else None
            if isinstance(status, dict):
                state = status.get("Status")
        if state not in ("starting", "running"):
            try:
                code, _ = run_command([launcher, "desktop", "start", "--detach"], timeout=10)
            except BuildError:
                code = 1
            if code:
                raise RuntimeUnavailable("Docker Desktop could not start. Open Docker Desktop and retry the build.")

        deadline = time.monotonic() + DESKTOP_STARTUP_TIMEOUT
        while (remaining := deadline - time.monotonic()) > 0:
            with suppress(BuildError):
                return self._engine_command(version, timeout=min(5, remaining))
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        raise RuntimeUnavailable("Docker Desktop's Linux engine did not become ready. Check Docker Desktop and retry the build.")

    def _engine_command(self, args: list[str], *, timeout: float = 15) -> str:
        code, output = run_command(self.cli + args, timeout=timeout)
        if code:
            if os.getenv("WSL_DISTRO_NAME") or "wsl integration" in output.lower():
                raise RuntimeUnavailable(WSL_ENGINE_GUIDANCE)
            raise RuntimeUnavailable("Docker is unavailable. Start the local Linux Docker engine and try again.")
        return output

    def docker(self, *args: str, timeout: float = 30, stdin=None, archive: BinaryIO | None = None,
               env: dict[str, str] | None = None) -> str:
        options = {"env": env} if env else {}
        code, output = run_command(self.cli + list(args), timeout=timeout, stdin=stdin, archive=archive, **options)
        if code:
            raise DockerCommandError(args[0], code, output)
        return output

    def _inspect(self, kind: str, name: str, template: str) -> str | None:
        code, output = run_command(self.cli + [kind, "inspect", "--format", template, name], timeout=12)
        if code and ("no such" in output.lower() or "not found" in output.lower()):
            return None
        if code:
            raise BuildError("Could not inspect App Builder's Docker resources.")
        return output

    def _remove(self, kind: str, name: str) -> None:
        template = {"container": "{{json .Config.Labels}}", "network": "{{json .Labels}}", "volume": "{{json .}}"}[kind]
        output = self._inspect(kind, name, template)
        if output is None:
            return
        try:
            metadata = json.loads(output)
        except ValueError:
            metadata = None
        owned = (self._owns_data_volume(metadata, name) if kind == "volume"
                 else isinstance(metadata, dict) and metadata.get(DOCKER_LABEL) == self.name)
        if not owned:
            raise BuildError("Could not confirm ownership of App Builder's Docker resources.")
        self.docker(kind, "rm", *(["-f"] if kind == "container" else []), name)

    def clean(self, *, remove_data: bool = False) -> None:
        self._remove("container", self.relay)
        self._remove("container", self.frontend_name)
        self._remove("container", self.loopback_bridge)
        self._remove("container", self.name)
        for kind in SERVICE_VERSIONS:
            self._remove("container", f"{self.name}-{kind}")
        self._remove("network", self.network)
        if remove_data:
            self._remove("volume", self.data_volume)
            for kind in SERVICE_VERSIONS:
                self._remove("volume", f"{self.name}-{kind}-data")

    def _workload_running(self) -> bool:
        template = f'{{{{index .Config.Labels "{DOCKER_LABEL}"}}}} {{{{.State.Running}}}}'
        code, output = run_command(self.cli + ["container", "inspect", "--format", template, self.name], timeout=12)
        if code and ("No such" in output or "not found" in output):
            return False
        if code or output not in {f"{self.name} true", f"{self.name} false"}:
            raise BuildError("Could not verify the app's Docker workload.")
        return output.endswith(" true")

    def running(self, port: int | None, *, service_kinds: tuple[str, ...] = ()) -> bool:
        if not self._workload_running():
            return False
        if any(self._service_state(kind) != "healthy" for kind in service_kinds):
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

    def _relay(self, plan: BuildPlan, *, building: bool, tls: tuple[str, str] | None = None,
               image: str = IMAGES["python"], project_port: int | None = None, project_container: str = "") -> None:
        network = "bridge"
        options = ["--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=1m,uid=1000,mode=0700"]
        env = {}
        if building:
            try:
                env = registry_proxy_environment(os.getenv("https_proxy", os.getenv("HTTPS_PROXY", "")),
                                                 os.getenv("no_proxy", os.getenv("NO_PROXY", "")))
            except ValueError as exc:
                raise RuntimeUnavailable(str(exc)) from exc
            options.extend(["--env", "BUILD_PROXY=1", "--env", f"BUILD_STACK={plan.stack}", *_docker_env_options(env)])
        else:
            certificate, private_key = tls
            options.extend(["--env", f"RELAY_CERT={certificate}", "--env", f"RELAY_KEY={private_key}"])
            if self.preview_network:
                network = self.preview_network
            else:
                options.extend(["--publish", f"{LOOPBACK}::{RELAY_PORT}"])
        self.docker("run", "-d", "--name", self.relay, "--label", f"{DOCKER_LABEL}={self.name}", "--network", network,
                    "--pull", "never",
                    *CONTAINER_LIMITS, "--user", RUNNER_USER, "--memory", "128m", "--pids-limit", "48", "--cpus", "0.5", *options,
                    "--env", f"PROJECT_IP={self._network_ip(project_container or self.name)}",
                    "--env", f"PROJECT_PORT={project_port or plan.port}",
                    image, "python", "-B", "-c", BROKER, env=env)
        self.docker("network", "connect", self.network, self.relay)
        if building:
            ports = ["8888", str(GO_MODULE_PORT)] if plan.stack == "go" else ["8888"]
            try:
                self.docker("exec", self.relay, "python", "-B", "-c", WAIT_FOR_PACKAGE_RELAY, *ports, timeout=12)
            except BuildError as exc:
                raise RuntimeUnavailable("App Builder could not start its package registry relay.") from exc

    @contextmanager
    def _package_registry_proxy(self, plan: BuildPlan):
        self._relay(plan, building=True)
        try:
            yield self._network_ip(self.relay)
        except BuildError as exc:
            # Package managers can discard the CONNECT response and report that
            # no matching package was found. Read the relay's own status.
            failures = ""
            with suppress(BuildError):
                failures = self.docker("exec", self.relay, "cat", REGISTRY_FAILURES_PATH, timeout=5)
            if failures:
                raise BuildError(f"{REGISTRY_UNAVAILABLE}.\n{exc}") from exc
            raise
        else:
            self._remove("container", self.relay)

    def _bridge_loopback(self, port: int, address: str, image: str) -> int:
        # Share only the app network namespace. Keep the authenticated TLS
        # relay in its own container and leave the app's ports unpublished.
        self.docker("run", "-d", "--name", self.loopback_bridge, "--label", f"{DOCKER_LABEL}={self.name}",
                    "--network", f"container:{self.name}", "--pull", "never", *CONTAINER_LIMITS, "--user", RUNNER_USER,
                    "--memory", "64m", "--pids-limit", "32", "--cpus", "0.5",
                    "--env", "APP_LOOPBACK_BRIDGE=1", "--env", f"APP_BRIDGE_IP={self._network_ip(self.name)}",
                    "--env", f"PROJECT_IP={address}", "--env", f"PROJECT_PORT={port}",
                    image, "python", "-B", "-c", BROKER)
        end = time.monotonic() + 6
        while time.monotonic() < end:
            output = self.docker("logs", "--tail", "1", self.loopback_bridge, timeout=5)
            if re.fullmatch(r"\d{4,5}", output) and 1024 <= int(output) <= 65535:
                return int(output)
            time.sleep(0.2)
        raise RuntimeUnavailable("App Builder could not start the private relay for the app's localhost listener.")

    def _preview_port(self, certificate: Path) -> int:
        if self.preview_network:
            host, port = self.relay, RELAY_PORT
        else:
            port_text = self.docker("port", self.relay, f"{RELAY_PORT}/tcp")
            match = re.fullmatch(r"127\.0\.0\.1:(\d+)", port_text)
            if not match:
                raise BuildError("Docker did not provide a loopback-only app port.")
            host, port = LOOPBACK, int(match[1])
            if not self.wsl_windows_cli:
                return port
        # Verify the server can reach this relay independently of the app's
        # health. A disconnected deployment must not consume a model repair.
        context = ssl.create_default_context(cafile=str(certificate))
        end = time.monotonic() + 8
        while time.monotonic() < end:
            try:
                with socket.create_connection((host, port), timeout=2) as connection:
                    with context.wrap_socket(connection, server_hostname=host):
                        return port
            except OSError:
                time.sleep(0.25)
        if self.wsl_windows_cli:
            raise RuntimeUnavailable("This WSL distro could not reach the Docker Desktop app relay over loopback. " + WSL_ENGINE_GUIDANCE)
        raise RuntimeUnavailable("The AutoYou server could not reach the app relay on its private Docker network.")

    def _exec(self, plan: BuildPlan, argv: list[str], *options: str, workdir: str = "", **kwargs) -> str:
        relative = workdir or plan.workdir
        directory = "/work" if relative == "." else f"/work/{relative}"
        return self.docker("exec", "--workdir", directory, *options, self.name, *argv, **kwargs)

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

    def _docker_path(self, path: Path) -> str:
        if not self.wsl_windows_cli:
            return str(path)
        code, translated = run_command(["wslpath", "-w", str(path)], timeout=5)
        if code or not translated:
            raise RuntimeUnavailable("Docker Desktop could not access App Builder's temporary files.")
        return translated

    def _pull_public_image(self, reference: str) -> str:
        with tempfile.TemporaryDirectory(prefix="autoyou-container-pull-") as directory:
            config = Path(directory)
            # A nonempty auth map prevents the CLI from discovering the owner's
            # default credential helper. This pull is deliberately anonymous.
            (config / "config.json").write_text('{"auths":{"example.invalid":{}}}', encoding="utf-8")
            code, output = run_command(
                [self.cli[0], "--host", self.transport, "--config", self._docker_path(config),
                 "image", "pull", reference], timeout=360, env={"DOCKER_AUTH_CONFIG": "{}"},
            )
        if code:
            raise RuntimeUnavailable(f"Docker could not pull {reference} anonymously. Check that the image and tag are public.")
        if "@" in reference:
            return reference
        digest = re.search(r"(?m)^Digest: (sha256:[a-f0-9]{64})\r?$", output)
        if not digest:
            raise RuntimeUnavailable("Docker did not report a verified digest for the published app.")
        return image_repository(reference) + "@" + digest[1]

    def _published_image(self, reference: str, cache: dict | None) -> tuple[dict, str]:
        template = ('{"id":{{json .Id}},"os":{{json .Os}},'
                    '"user":{{json (index .Config "User")}},"volumes":{{json (index .Config "Volumes")}}}')
        expected_id = ""
        if cache is not None:
            candidate = public_image(cache.get("container_reference"))
            expected_id = cache.get("container_image", "")
            if ("@" not in candidate or image_repository(candidate) != image_repository(reference)
                    or not isinstance(expected_id, str) or not IMAGE_ID.fullmatch(expected_id)
                    or ("@" in reference and candidate != reference)):
                raise BuildError("The app's saved image digest is invalid.")
            metadata = self._inspect("image", candidate, template)
            if metadata is None:
                self._pull_public_image(candidate)
                metadata = self._inspect("image", candidate, template)
        else:
            candidate = self._pull_public_image(reference)
            metadata = self._inspect("image", candidate, template)
        try:
            image = json.loads(metadata or "")
        except ValueError as exc:
            raise BuildError("Docker could not verify the published app image.") from exc
        if (not isinstance(image, dict) or image.get("os") != "linux"
                or not isinstance(image.get("id"), str) or not IMAGE_ID.fullmatch(image["id"])
                or (expected_id and image["id"] != expected_id)):
            raise BuildError("Docker did not return the expected Linux image for the app.")
        return image, candidate

    def _ensure_php_image(self, plan: BuildPlan) -> None:
        version = plan.runtime_version or DEFAULT_IMAGE_VERSIONS["php"]
        recipe = php_image_recipe(version, node_assets=plan.php_node_assets).encode("ascii")
        digest = hashlib.sha256(recipe).hexdigest()
        with PHP_IMAGE_BUILD_LOCK:
            label = self._inspect("image", plan.image, f'{{{{index .Config.Labels "{PHP_RECIPE_LABEL}"}}}}')
            if label == digest:
                return
            try:
                with tempfile.TemporaryFile() as stream:
                    stream.write(recipe + f"\nLABEL {PHP_RECIPE_LABEL}={digest}\n".encode("ascii"))
                    stream.seek(0)
                    self.docker("build", "--tag", plan.image, "-", timeout=600, stdin=stream)
            except BuildError as exc:
                raise RuntimeUnavailable(f"Docker could not prepare the PHP {version} runtime. {exc}") from exc

    def _owns_data_volume(self, volume: object, name: str) -> bool:
        return (isinstance(volume, dict) and volume.get("Name") == name
                and volume.get("Driver") == "local" and volume.get("Scope") == "local" and not volume.get("Options")
                and isinstance(volume.get("Labels"), dict) and volume["Labels"].get(DOCKER_LABEL) == self.name)

    def _local_data_mount(self, image: str, name: str, directory: str, owner: str) -> list[str]:
        try:
            self.docker("volume", "create", "--driver", "local", "--label", f"{DOCKER_LABEL}={self.name}", name)
            volume = json.loads(self.docker("volume", "inspect", "--format", "{{json .}}", name))
        except ValueError as exc:
            raise RuntimeUnavailable("Docker could not create the app's local data volume.") from exc
        if not self._owns_data_volume(volume, name):
            raise RuntimeUnavailable("Could not confirm ownership of the app's local data volume.")
        try:
            # A new Docker volume is root-owned. Initialize its top-level directory
            # in a trusted container with no network and no project files mounted.
            self.docker("run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--user", "0:0",
                        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--security-opt", "no-new-privileges",
                        "--memory", "32m", "--pids-limit", "16",
                        "--mount", f"type=volume,source={name},target=/data,volume-nocopy",
                        "--entrypoint", "/bin/sh", image, "-eu", "-c", INIT_DATA_VOLUME, "app-data-owner", owner)
        except BuildError as exc:
            raise RuntimeUnavailable("Docker could not initialize the app's private data directory.") from exc
        return ["--mount", f"type=volume,source={name},target={directory},volume-nocopy"]

    def _data_mount_options(self, image: str) -> list[str]:
        mount = self._local_data_mount(image, self.data_volume, "/data", RUNNER_USER)
        return [*mount, "--env", "AUTOYOU_APP_DATA_DIR=/data", "--env", "DATA_DIR=/data"]

    def _published_data(self, targets: list[str], owner: str) -> list[str]:
        if not targets:
            return []
        helper = IMAGES["python"]
        base = self._local_data_mount(helper, self.data_volume, "/data", owner)
        directories = {target: hashlib.sha256(target.encode("ascii")).hexdigest()[:24] for target in targets}
        self.docker("run", "--rm", "--pull", "never", "--network", "none", "--read-only",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--user", owner, "--memory", "32m", "--pids-limit", "16", *base,
                    "--entrypoint", "/bin/sh", helper, "-eu", "-c",
                    'for name do test ! -L "/data/$name"; mkdir -m 700 -p "/data/$name"; done',
                    "app-data-mounts", *directories.values())
        options = []
        for target, directory in directories.items():
            options.extend(["--mount", f"type=volume,source={self.data_volume},target={target},volume-subpath={directory},volume-nocopy"])
        return options

    def _service_state(self, kind: str) -> str | None:
        template = (f'{{{{index .Config.Labels "{DOCKER_LABEL}"}}}} {{{{.State.Running}}}} '
                    "{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}")
        result = self._inspect("container", f"{self.name}-{kind}", template)
        if result is None:
            return None
        values = result.split()
        if (len(values) != 3 or values[0] != self.name or values[1] not in {"true", "false"}
                or values[2] not in {"healthy", "starting", "unhealthy"}):
            raise RuntimeUnavailable("Could not confirm ownership and health of the app's database service.")
        return values[2] if values[1] == "true" else "stopped"

    def _create_service(self, service: CompanionService, volume: str, password: str) -> None:
        self._ensure_images(service.image)
        mount = self._local_data_mount(service.image, volume, service.data_path, service.owner)
        env = service.service_environment(password)
        if service.kind == "postgres":
            health, memory = POSTGRES_HEALTH, "256m"
            options = ["--tmpfs", "/var/run/postgresql:rw,nosuid,nodev,noexec,size=4m,uid=999,gid=999,mode=0770"]
            command = ["postgres", "-c", "listen_addresses=*", "-c", "max_connections=32", "-c", "shared_buffers=32MB"]
        elif service.kind in MYSQL_SERVICES:
            mysql = service.kind == "mysql"
            health = MYSQL_HEALTH.format(client="mysql" if mysql else "mariadb")
            memory = "512m"
            options = ["--tmpfs", "/var/run/mysqld:rw,nosuid,nodev,noexec,size=4m,uid=999,gid=999,mode=0770"]
            command = ["mysqld" if mysql else "mariadbd", "--bind-address=0.0.0.0", "--port=3306",
                       "--max-connections=32", "--innodb-buffer-pool-size=64M",
                       "--socket=/var/run/mysqld/mysqld.sock", "--pid-file=/var/run/mysqld/mysqld.pid"]
            if mysql:
                command.append("--mysqlx=OFF")
        else:
            health, memory, options = REDIS_HEALTH, "192m", []
            command = ["/bin/sh", "-eu", "-c", RUN_REDIS]
        aliases = ["--network-alias", service.kind]
        if service.name != service.kind:
            aliases.extend(["--network-alias", service.name])
        scratch_size = "32m" if service.kind in MYSQL_SERVICES else "16m"
        self.docker("run", "-d", "--name", f"{self.name}-{service.kind}", "--label", f"{DOCKER_LABEL}={self.name}",
                    "--network", self.network, *aliases, "--pull", "never", *CONTAINER_LIMITS, "--user", service.owner,
                    "--memory", memory, "--memory-swap", memory, "--pids-limit", "96", "--cpus", "1",
                    "--tmpfs", f"/tmp:rw,nosuid,nodev,size={scratch_size},uid=999,gid={service.owner.split(':')[1]},mode=0700",
                    "--health-cmd", health, "--health-interval", "2s", "--health-timeout", "2s", "--health-retries", "30",
                    *mount, *options, *_docker_env_options(env), service.image, *command, env=env)

    def _ensure_services(self, plan: BuildPlan, workspace: Path) -> dict[str, str]:
        app_env = {}
        for service in plan.services or ():
            name = f"{self.name}-{service.kind}"
            volume = f"{name}-data"
            try:
                existing_data = self._inspect("volume", volume, "{{.Name}}") is not None
                if plan.framework == "fastapi-project" and service.kind == "postgres":
                    saved = credentials(workspace, create=not existing_data)
                    app_env.update(PROJECT_NAME="FastAPI", SECRET_KEY=saved["signing_key"],
                                   FIRST_SUPERUSER=INITIAL_EMAIL, FIRST_SUPERUSER_PASSWORD=saved["password"])
                password = service_password(service, workspace, existing_data=existing_data)
                state = self._service_state(service.kind)
                if state is None:
                    self._create_service(service, volume, password)
                elif state == "stopped":
                    self.docker("start", name)
                elif state == "unhealthy":
                    self.docker("restart", "--time", "5", name)
                deadline = time.monotonic() + 65
                while time.monotonic() < deadline:
                    state = self._service_state(service.kind)
                    if state == "healthy":
                        break
                    if state in {None, "stopped", "unhealthy"}:
                        raise BuildError(f"The managed {service.kind} service could not start.")
                    time.sleep(0.5)
                else:
                    raise BuildError(f"The managed {service.kind} service did not become ready.")
                if service.kind == "postgres":
                    # Only trusted Docker exec can reach this container's local admin socket.
                    self.docker("exec", name, "/bin/sh", "-eu", "-c", POSTGRES_SETUP, timeout=25)
            except RuntimeUnavailable:
                raise
            except BuildError as exc:
                raise RuntimeUnavailable(str(exc)) from exc
            app_env.update(service.app_environment(password))
        return app_env

    def _create_network(self) -> None:
        self.docker("network", "create", "--internal", "--driver", "bridge",
                    "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated",
                    "--label", f"{DOCKER_LABEL}={self.name}", self.network)

    def _create_published(self, plan: BuildPlan, workspace: Path, cache: dict | None = None) -> None:
        container = plan.container
        self._ensure_images(IMAGES["python"])
        image, reference = self._published_image(container.reference, cache)
        volumes = image.get("volumes") or {}
        if not isinstance(volumes, dict):
            raise BuildError("Docker did not report valid image data directories.")
        targets = data_mounts(list(dict.fromkeys([*container.mounts, *volumes])))
        if cache is not None:
            volumes = [f"{self.name}-{service.kind}-data" for service in plan.services or ()]
            if targets:
                volumes.append(self.data_volume)
            if any(self._inspect("volume", name, "{{.Name}}") is None for name in volumes):
                raise BuildError("A saved data volume for the published app is missing.")
        owner = container.user
        environment = {}
        if not owner:
            try:
                owner = runtime_user(image.get("user"))
            except BuildError:
                owner = RUNNER_USER
                environment["HOME"] = "/tmp"
        generated = published_app_secrets(workspace, container.generate_secrets, restoring=cache is not None)
        self.clean()
        mounts = self._published_data(targets, owner)
        self._create_network()
        environment.update(published_app_environment(container.environment, self._ensure_services(plan, workspace)))
        environment.update(generated)
        self.container_secrets = tuple(sorted(
            {value for name, value in environment.items() if value and (name in SECRET_NAMES or name.endswith("PASSWORD"))},
            key=len, reverse=True,
        ))
        with tempfile.TemporaryDirectory(prefix="autoyou-container-env-") as directory:
            env_file = Path(directory) / "container.env"
            env_file.write_text("".join(f"{name}={value}\n" for name, value in environment.items()), encoding="utf-8")
            self.docker("run", "-d", "--name", self.name, "--label", f"{DOCKER_LABEL}={self.name}",
                        "--network", self.network, "--pull", "never", "--no-healthcheck", *CONTAINER_LIMITS,
                        "--user", owner, "--memory", "2g", "--memory-swap", "2g", "--pids-limit", "160", "--cpus", "2",
                        "--tmpfs", f"/tmp:rw,nosuid,nodev,size=256m,uid={owner.split(':')[0]},gid={owner.split(':')[1]},mode=0700",
                        "--env-file", self._docker_path(env_file), *mounts, image["id"], *container.command)
        self.container_cache = {"container_image": image["id"], "container_reference": reference}

    def _create_workload(self, plan: BuildPlan, image: str, workspace: Path) -> None:
        self.clean()
        data_options = self._data_mount_options(image) if plan.mode != "static" else []
        self._create_network()
        app_env = self._ensure_services(plan, workspace)
        app_env.update(self._framework_environment(plan, workspace, app_env))
        paths = [RUNNER_USER_BIN, "/usr/local/bin", "/usr/bin", "/bin"]
        runtime_options = []
        if plan.uses_python_environment:
            paths.insert(0, f"{PYTHON_ENV_DIR}/bin")
            runtime_options = ["--env", f"VIRTUAL_ENV={PYTHON_ENV_DIR}"]
        elif plan.stack == "go":
            paths.insert(1, "/usr/local/go/bin")
            runtime_options = ["--env", f"GOPATH={BUILD_CACHE_DIR}/go", "--env", f"GOCACHE={BUILD_CACHE_DIR}/go-build",
                               "--env", f"GOTMPDIR={BUILD_CACHE_DIR}", "--env", "GOTOOLCHAIN=local", "--env", "GOTELEMETRY=off"]
        elif plan.stack == "rust":
            paths.insert(1, "/usr/local/cargo/bin")
            runtime_options = ["--env", f"CARGO_HOME={BUILD_CACHE_DIR}/cargo", "--env", f"CARGO_TARGET_DIR={BUILD_CACHE_DIR}/target",
                               "--env", f"RUSTUP_TOOLCHAIN={plan.rust_toolchain}", "--env", "CARGO_PROFILE_DEV_DEBUG=0",
                               "--env", "CARGO_INCREMENTAL=0", "--env", "ROCKET_ADDRESS=0.0.0.0", "--env", f"ROCKET_PORT={plan.port}"]
        elif plan.stack == "dotnet":
            runtime_options = ["--env", "DOTNET_CLI_TELEMETRY_OPTOUT=1", "--env", "DOTNET_NOLOGO=1",
                               "--env", "DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE=true",
                               "--env", "DOTNET_GENERATE_ASPNET_CERTIFICATE=false",
                               "--env", f"NUGET_PACKAGES={BUILD_CACHE_DIR}/nuget",
                               "--env", f"NUGET_HTTP_CACHE_PATH={BUILD_CACHE_DIR}/nuget-http",
                               "--env", f"ASPNETCORE_URLS=http://0.0.0.0:{plan.port}"]
        elif plan.stack == "java":
            paths.insert(1, "/opt/java/openjdk/bin")
            runtime_options = ["--entrypoint", "", "--env", f"MAVEN_OPTS=-Duser.home=/tmp -Dmaven.repo.local={BUILD_CACHE_DIR}/maven",
                               "--env", f"SERVER_PORT={plan.port}", "--env", "SERVER_ADDRESS=0.0.0.0",
                               "--env", "SPRING_DOCKER_COMPOSE_ENABLED=false"]
        elif plan.stack == "php":
            paths.append("/usr/sbin")
            document_root = PurePosixPath("/work", plan.workdir, plan.directory)
            runtime_options = ["--env", f"AUTOYOU_PHP_DOCUMENT_ROOT={document_root}", "--env", "COMPOSER_HOME=/tmp/composer",
                               "--env", f"COMPOSER_CACHE_DIR={BUILD_CACHE_DIR}/composer",
                               "--env", f"npm_config_cache={BUILD_CACHE_DIR}/npm"]
        if plan.node_manager == "pnpm":
            runtime_options = [
                "--env", f"PNPM_CONFIG_STORE_DIR={BUILD_CACHE_DIR}/pnpm",
                "--env", f"npm_config_store_dir={BUILD_CACHE_DIR}/pnpm",
                "--env", "PNPM_CONFIG_ENABLE_GLOBAL_VIRTUAL_STORE=false",
                "--env", "npm_config_enable_global_virtual_store=false",
            ]
        elif plan.node_manager == "yarn":
            runtime_options = ["--env", f"YARN_NPM_REGISTRY_SERVER={NPM_REGISTRY}",
                               "--env", "YARN_ENABLE_GLOBAL_CACHE=false"]
            if plan.package_manager.startswith("yarn@1."):
                runtime_options.extend(["--env", f"YARN_CACHE_FOLDER={BUILD_CACHE_DIR}/yarn"])
        elif plan.node_manager == "bun":
            runtime_options = ["--env", f"BUN_INSTALL_CACHE_DIR={BUILD_CACHE_DIR}/bun",
                               "--env", f"npm_config_cache={BUILD_CACHE_DIR}/npm"]
        if runtime_options:
            runtime_options.extend(["--tmpfs", f"{BUILD_CACHE_DIR}:rw,exec,nosuid,nodev,size=1024m,uid=1000,gid=1000,mode=0700"])
        recipe_environment = [argument for name, value in (plan.environment or {}).items()
                              for argument in ("--env", f"{name}={value}")]
        self.docker("run", "-d", "--name", self.name, "--label", f"{DOCKER_LABEL}={self.name}", "--network", self.network,
                    "--pull", "never",
                    *CONTAINER_LIMITS, "--user", RUNNER_USER, "--memory", "2g", "--memory-swap", "2g", "--pids-limit", "160", "--cpus", "2",
                    "--tmpfs", "/work:rw,exec,nosuid,nodev,size=1400m,uid=1000,gid=1000,mode=0700",
                    "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700",
                    "--env", "HOME=/tmp", "--env", "PATH=" + ":".join(paths),
                    "--env", "PIP_DISABLE_PIP_VERSION_CHECK=1", "--env", "PYTHONUNBUFFERED=1",
                    "--env", f"PORT={plan.port}", "--env", "HOST=0.0.0.0", "--env", "BROWSER=none",
                    *runtime_options, *recipe_environment, *data_options,
                    *_docker_env_options(app_env), image, "sleep", "infinity", env=app_env)

    def _framework_environment(self, plan: BuildPlan, workspace: Path, services: dict[str, str]) -> dict[str, str]:
        if plan.framework not in {"django", "django-render", "laravel"}:
            return {}
        laravel = plan.framework == "laravel"
        framework = "Laravel" if laravel else "Django"
        path = workspace / f"{framework.lower()}-signing-key.json"
        pattern = LARAVEL_APP_KEY if laravel else DJANGO_SIGNING_KEY
        try:
            key = load_secure_json(path)
            if key is None and not path.exists():
                key = ("base64:" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")
                       if laravel else "autoyou-django-" + secrets.token_hex(32))
                save_secure_json(path, key)
        except (OSError, SecureStorageError) as exc:
            raise RuntimeUnavailable(f"App Builder could not open the app's {framework} signing key.") from exc
        if not isinstance(key, str) or not pattern.fullmatch(key):
            raise RuntimeUnavailable(f"App Builder needs the original {framework} signing key to reopen the app.")
        if laravel:
            environment = {"APP_KEY": key, "APP_ENV": "production", "APP_DEBUG": "false"}
            if "DATABASE_URL" in services:
                driver = "pgsql" if "PGHOST" in services else "mysql"
                environment.update(DB_CONNECTION=driver, DB_DATABASE=services["DB_NAME"], DB_USERNAME=services["DB_USER"],
                                   DB_URL=services["DATABASE_URL"])
            else:
                environment.update(DB_CONNECTION="sqlite", DB_DATABASE="/data/database.sqlite")
            return environment
        environment = {"SECRET_KEY": key}
        if plan.framework == "django-render":
            environment.update(RENDER="1", RENDER_EXTERNAL_HOSTNAME=self.relay if self.preview_network else LOOPBACK)
        return environment

    def _link_data_dirs(self, plan: BuildPlan) -> None:
        data_dirs = DEFAULT_DATA_DIRS if plan.data_dirs is None else plan.data_dirs
        if plan.mode != "static" and data_dirs:
            self._exec(plan, ["/bin/sh", "-eu", "-c", LINK_DATA_DIRS, "link-app-data", *data_dirs], timeout=45)

    def _setup_data_available(self, plan: BuildPlan) -> bool:
        if not plan.setup:
            return True
        volumes = [f"{self.name}-{service.kind}-data" for service in plan.services or ()]
        if plan.mode != "static":
            volumes.append(self.data_volume)
        # The prepared archive can contain links and outputs from setup. A
        # replacement data volume needs a fresh setup from the saved project.
        return all(self._inspect("volume", volume, "{{.Name}}") is not None for volume in volumes)

    def _install_node_manager(self, plan: BuildPlan, options: list[str]) -> None:
        manager, _, descriptor = plan.package_manager.partition("@")
        version, _, integrity = descriptor.partition("+")
        modern_yarn = manager == "yarn" and not version.startswith("1.")
        package = "@yarnpkg/cli-dist" if modern_yarn else manager
        install_source = f"{package}@{version}"
        algorithm, _, expected = integrity.partition(".")

        def bootstrap(*command: str) -> str:
            return self.docker("exec", "--workdir", "/tmp", *options, self.name, *command, timeout=180)

        try:
            # Bootstrap through the image's npm in a fresh directory, with the
            # official registry and executable package fixed by the plan type.
            if integrity and not modern_yarn:
                bootstrap("npm", "pack", "--ignore-scripts", "--pack-destination", "/tmp", install_source)
                install_source = f"/tmp/{package}-{version}.tgz"
                bootstrap("node", "-e", CHECK_NODE_PACKAGE, install_source, algorithm, expected)
            bootstrap("npm", "install", "--global", "--prefix", NODE_TOOL_PREFIX, "--ignore-scripts",
                      "--no-audit", "--no-fund", "--registry", NPM_REGISTRY, install_source)
            if manager == "pnpm" and int(version.split(".", 1)[0]) >= 12:
                # The official installer replaces the npm placeholders with
                # the platform binary already installed as an npm dependency.
                bootstrap("node", f"{NODE_TOOL_PREFIX}/lib/node_modules/pnpm/install.js")
            if manager == "bun":
                bootstrap("node", f"{NODE_TOOL_PREFIX}/lib/node_modules/bun/install.js")
            if integrity and modern_yarn:
                # Corepack records the standalone Yarn executable's digest.
                executable = f"{NODE_TOOL_PREFIX}/lib/node_modules/@yarnpkg/cli-dist/bin/yarn.js"
                bootstrap("node", "-e", CHECK_NODE_PACKAGE, executable, algorithm, expected)
            if bootstrap(manager, "--version") != version:
                raise BuildError("The installed package manager did not report the pinned version.")
        except BuildError as exc:
            raise RuntimeUnavailable(f"Could not prepare {manager} {version}. {exc}") from exc

    def _install_poetry_dependencies(self, plan: BuildPlan, options: list[str], update) -> None:
        update("installing", "Preparing the project's Python package manager.")
        for directory in (POETRY_TOOL_ENV, PYTHON_ENV_DIR):
            self.docker("exec", "--workdir", "/tmp", self.name, "/usr/local/bin/python", "-I", "-m", "venv",
                        directory, timeout=90)
        tool_python = f"{POETRY_TOOL_ENV}/bin/python"
        self.docker("exec", "--workdir", "/tmp", *options, self.name, tool_python, "-I", "-m", "pip",
                    "--isolated", "install", "--no-cache-dir", "--only-binary=:all:",
                    "--index-url", "https://pypi.org/simple/", f"poetry=={POETRY_VERSION}", timeout=180)
        environment = [*options, "--env", "POETRY_VIRTUALENVS_CREATE=false", "--env", "POETRY_KEYRING_ENABLED=false",
                       "--env", f"POETRY_CACHE_DIR={BUILD_CACHE_DIR}/poetry",
                       "--env", f"POETRY_CONFIG_DIR={BUILD_CACHE_DIR}/poetry-config"]
        poetry = [tool_python, "-I", "-m", "poetry"]
        install = [*poetry, *plan.install[1:]]
        update("installing", "Installing dependencies from poetry.lock.")
        try:
            self._exec(plan, install, *environment, workdir=plan.install_workdir, timeout=360)
        except DockerCommandError as exc:
            if "pyproject.toml changed significantly since poetry.lock was last generated" not in str(exc):
                raise
            update("repairing", "Refreshing the stale Poetry lockfile in the build container.")
            self._exec(plan, [*poetry, "lock", "--no-interaction", "--no-ansi"], *environment,
                       workdir=plan.install_workdir, timeout=360)
            self._exec(plan, install, *environment, workdir=plan.install_workdir, timeout=360)

    def _build_vite_preview(self, plan: BuildPlan, argv: list[str], options: list[str], config: str) -> None:
        config_path = str(PurePosixPath("/work", plan.workdir, f".autoyou-preview-{secrets.token_hex(8)}.mjs"))
        with tempfile.TemporaryFile() as stream:
            stream.write(config.encode("utf-8"))
            stream.seek(0)
            self._exec(plan, ["/bin/sh", "-eu", "-c", 'umask 077; set -C; cat > "$1"', "vite-preview", config_path],
                       "-i", stdin=stream)
        separator = ["--"] if plan.node_manager == "npm" and argv[3:4] != ["--"] else []
        try:
            self._exec(plan, [*argv, *separator, "--config", config_path], *options, timeout=360)
        finally:
            with suppress(BuildError):
                self._exec(plan, ["rm", "-f", "--", config_path])

    def prepare(self, source: Path, plan: BuildPlan, workspace: Path, update) -> None:
        self.container_cache = {}
        if plan.container:
            update("preparing", "Pulling and preparing the project's published container.")
            self._create_published(plan, workspace)
            return
        replacements = edited_files(source, plan.edits)
        frontend_key = (plan.frontend, tuple(plan.edits or ())) if plan.frontend else None
        if frontend_key is None:
            self.frontend_archive = ""
            self.prepared_frontend = None
        elif self.prepared_frontend != frontend_key or self._frontend_artifact(workspace) is None:
            update("preparing", "Preparing the separate frontend build.")
            frontend = frontend_key[0].node_plan()
            try:
                self._prepare_workload(source, frontend, workspace, update, replacements,
                                       adapt_frontend=plan.framework == "fastapi-project")
                self._save_frontend(frontend, workspace)
            except RuntimeUnavailable:
                raise
            except BuildError as exc:
                raise FrontendBuildError(exc) from exc
            self.prepared_frontend = frontend_key
        self._prepare_workload(source, plan, workspace, update, replacements)

    def _prepare_workload(self, source: Path, plan: BuildPlan, workspace: Path, update, replacements: dict[str, bytes],
                          *, adapt_frontend: bool = False) -> None:
        update("preparing", "Preparing the isolated Linux runtime.")
        if plan.stack == "php":
            self._ensure_php_image(plan)
            self._ensure_images(IMAGES["python"])
        else:
            self._ensure_images(plan.image, IMAGES["python"])
        if plan.services:
            update("preparing", "Starting the app's private database services.")
        self._create_workload(plan, plan.image, workspace)
        archive = workspace / "runner.tar"
        try:
            project_tar(source, archive, replacements=replacements)
            with archive.open("rb") as stream:
                self.docker("exec", "-i", self.name, "tar", "-xf", "-", "-C", "/work", "--strip-components=1",
                            "--no-same-owner", timeout=90, stdin=stream)
        finally:
            archive.unlink(missing_ok=True)
        if adapt_frontend:
            self._exec(plan, ["node", "-e", ADAPT_FRONTEND])
        if plan.frontend and plan.frontend.target_directory:
            self._embed_frontend(plan, workspace)
        if plan.framework == "laravel":
            self._link_data_dirs(plan)
            self._exec(plan, ["/bin/sh", "-eu", "-c", LARAVEL_INITIALIZE], timeout=45)
        if plan.package_manager or plan.install or plan.build:
            with self._package_registry_proxy(plan) as relay_ip:
                proxy = f"http://{relay_ip}:8888"
                options = ["--env", f"HTTPS_PROXY={proxy}", "--env", f"https_proxy={proxy}",
                           "--env", f"PIP_USER={int(not plan.uses_python_environment)}",
                           "--env", "PIP_INDEX_URL=https://pypi.org/simple/",
                           "--env", f"npm_config_registry={NPM_REGISTRY}"]
                if plan.stack == "node" or plan.php_node_assets:
                    # Keep npm's fetch retries short so the build can classify and retry a relay outage.
                    options.extend(["--env", "npm_config_fetch_retry_mintimeout=1000",
                                    "--env", "npm_config_fetch_retry_maxtimeout=3000"])
                if plan.uses_uv:
                    update("installing", "Preparing the project's Python package manager.")
                    self.docker("exec", "--workdir", "/tmp", *options, self.name,
                                "/usr/local/bin/python", "-I", "-m", "pip", "--isolated", "install", "--no-cache-dir",
                                "--only-binary=:all:", "--no-deps", "--index-url", "https://pypi.org/simple/",
                                "--prefix", UV_TOOL_PREFIX, f"uv=={UV_VERSION}", timeout=180)
                    options.extend(["--env", f"UV_PROJECT_ENVIRONMENT={PYTHON_ENV_DIR}", "--env", "UV_PYTHON=/usr/local/bin/python",
                                    "--env", "UV_PYTHON_DOWNLOADS=0", "--env", f"UV_CACHE_DIR={BUILD_CACHE_DIR}/uv",
                                    "--env", "UV_LINK_MODE=copy"])
                elif plan.framework == "streamlit" and not plan.uses_poetry:
                    self.docker("exec", "--workdir", "/tmp", self.name, "/usr/local/bin/python", "-I", "-m", "venv",
                                PYTHON_ENV_DIR, timeout=90)
                    options.extend(["--env", "PIP_NO_CACHE_DIR=1", "--env", f"TMPDIR={BUILD_CACHE_DIR}"])
                elif plan.stack == "go":
                    options.extend(["--env", f"GOPROXY=http://{relay_ip}:{GO_MODULE_PORT}"])
                elif plan.stack == "java":
                    self._exec(plan, ["/bin/sh", "-eu", "-c", WRITE_MAVEN_SETTINGS, "maven-settings",
                                      MAVEN_PROXY_SETTINGS.format(host=relay_ip), MAVEN_SETTINGS])
                elif plan.php_node_assets:
                    # Vite's font providers use Node's fetch independently of npm.
                    options.extend(["--env", "NODE_USE_ENV_PROXY=1"])
                elif plan.node_manager == "yarn":
                    options.extend(["--env", f"YARN_HTTPS_PROXY={proxy}", "--env", f"TMPDIR={BUILD_CACHE_DIR}",
                                    "--env", "YARN_NETWORK_CONCURRENCY=8"])
                if plan.package_manager:
                    update("installing", "Preparing the project's Node package manager.")
                    self._install_node_manager(plan, options)
                for stage, argv in (("installing", plan.install), ("building", plan.build)):
                    if argv:
                        if argv[0] == "poetry":
                            self._install_poetry_dependencies(plan, options, update)
                            continue
                        update(stage, "Installing dependencies." if stage == "installing" else "Building the project.")
                        if argv[0] == "uv":
                            argv = [f"{UV_TOOL_PREFIX}/bin/uv", *argv[1:]]
                        if stage == "building" and plan.stack == "rust":
                            argv = [*argv, "--profile", "dev"]
                        if plan.stack == "java" and argv[0] == "mvn":
                            argv = ["mvn", "--settings", MAVEN_SETTINGS, *argv[1:]]
                        if stage == "building" and plan.php_node_assets:
                            source_dir = source / plan.workdir
                            locked = any((source_dir / lock).is_file() for lock in ("package-lock.json", "npm-shrinkwrap.json"))
                            self._exec(plan, ["npm", "ci" if locked else "install", "--no-audit", "--no-fund"], *options, timeout=360)
                        if stage == "building" and plan.stack == "node" and plan.mode == "static":
                            manifest = replacements.get(PurePosixPath(plan.workdir, "package.json").as_posix())
                            config = vite_router_config(source / plan.workdir, argv, plan.node_manager, manifest)
                            if config:
                                self._build_vite_preview(plan, argv, options, config)
                                continue
                        self._exec(plan, argv, *options, workdir=plan.install_workdir if stage == "installing" else "", timeout=360)
                        if stage == "installing" and plan.node_manager == "bun":
                            # The installed packages live in /work. Release duplicate
                            # registry data before the frontend compiler uses memory.
                            self._exec(plan, ["/bin/sh", "-eu", "-c", CLEAR_BUILD_CACHE, "build-cache", BUILD_CACHE_DIR])
        if plan.stack == "rust":
            self._exec(plan, ["install", "-m", "0700", "--", f"{BUILD_CACHE_DIR}/target/debug/{plan.build[3]}", NATIVE_APP])
        if plan.stack == "java" and plan.run[:3] == ["java", "-jar", MAVEN_APP]:
            self._exec(plan, ["/bin/sh", "-eu", "-c", STAGE_MAVEN_APP, "maven-artifact",
                              MAVEN_ARTIFACT_SELECTOR, MAVEN_APP])
        if plan.uses_python_environment or plan.stack in {"go", "rust", "dotnet", "java", "php"} or plan.node_manager in {"pnpm", "yarn", "bun"}:
            self._exec(plan, ["/bin/sh", "-eu", "-c", CLEAR_BUILD_CACHE, "build-cache", BUILD_CACHE_DIR])
        if plan.setup:
            update("configuring", "Running the project's setup commands.")
            self._link_data_dirs(plan)
            for command in plan.setup:
                self._exec(plan, command, timeout=360)
        self.docker("exec", self.name, "touch", "/tmp/autoyou-prepared")

    def _save_frontend(self, plan: BuildPlan, workspace: Path) -> None:
        name = f"frontend-{secrets.token_hex(8)}.tar"
        with tempfile.TemporaryDirectory(dir=workspace, prefix="frontend-stage-") as scratch:
            path = Path(scratch) / "output.tar"
            with path.open("wb") as archive:
                try:
                    self._exec(plan, ["tar", "-cf", "-", "-C", plan.directory, "."], timeout=90, archive=archive)
                except DockerCommandError as exc:
                    raise BuildError("The frontend build did not produce the configured output directory.") from exc
            site = Path(scratch) / "site"
            extract_archive(path, site)
            if not verify_static_site(site, "/"):
                raise BuildError("The frontend build needs an index.html in its output directory.")
            project_tar(site, workspace / name)
        self.frontend_archive = name

    def _frontend_artifact(self, workspace: Path) -> Path | None:
        if not isinstance(self.frontend_archive, str) or not FRONTEND_NAME.fullmatch(self.frontend_archive):
            return None
        path = workspace / self.frontend_archive
        if path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_FRONTEND_ARCHIVE_BYTES:
            return path
        return None

    def _embed_frontend(self, plan: BuildPlan, workspace: Path) -> None:
        artifact = self._frontend_artifact(workspace)
        if artifact is None:
            raise BuildError("The prepared frontend files are unavailable.")
        directory = f"/work/{plan.frontend.target_directory}"
        self.docker("exec", self.name, "mkdir", "-p", "--", directory)
        with artifact.open("rb") as stream:
            self.docker("exec", "-i", self.name, "tar", "-xf", "-", "-C", directory, "--strip-components=1",
                        "--no-same-owner", timeout=90, stdin=stream)

    def _start_frontend(self, plan: FrontendPlan, workspace: Path, backend_port: int) -> None:
        artifact = self._frontend_artifact(workspace)
        if artifact is None:
            raise BuildError("The prepared frontend files are unavailable.")
        self._ensure_images(FRONTEND_IMAGE)
        self._remove("container", self.frontend_name)
        config = FRONTEND_CONFIG.format(port=RELAY_PORT, backend=f"{self._network_ip(self.name)}:{backend_port}",
                                        prefix=plan.api_prefix, rewrite="/" if plan.strip_prefix else "",
                                        fallback="/index.html" if plan.spa else "=404")
        self.docker("run", "-d", "--name", self.frontend_name, "--label", f"{DOCKER_LABEL}={self.name}",
                    "--network", self.network, "--pull", "never", *CONTAINER_LIMITS, "--user", RUNNER_USER,
                    "--memory", "384m", "--memory-swap", "384m", "--pids-limit", "32", "--cpus", "0.5",
                    "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=8m,uid=1000,gid=1000,mode=0700",
                    "--tmpfs", "/site:rw,nosuid,nodev,noexec,size=280m,uid=1000,gid=1000,mode=0700",
                    "--entrypoint", "/bin/sh", FRONTEND_IMAGE, "-eu", "-c",
                    'while [ ! -f /tmp/start ]; do sleep 0.2; done; exec nginx -c /tmp/autoyou.conf -g "daemon off;"')
        with artifact.open("rb") as stream:
            self.docker("exec", "-i", self.frontend_name, "tar", "-xf", "-", "-C", "/site", "--strip-components=1",
                        "--no-same-owner", timeout=90, stdin=stream)
        with tempfile.TemporaryFile() as stream:
            stream.write(config.encode("ascii"))
            stream.seek(0)
            self.docker("exec", "-i", self.frontend_name, "/bin/sh", "-eu", "-c",
                        "cat > /tmp/autoyou.conf && nginx -t -c /tmp/autoyou.conf && touch /tmp/start", stdin=stream)

    def cache_build(self, workspace: Path) -> dict[str, str] | None:
        """Save the prepared files as an opaque archive. Only a container restores it."""
        if self.container_cache:
            return self.container_cache.copy()
        cache = {"frontend": self.frontend_archive} if self.frontend_archive else {}
        name = f"prepared-{secrets.token_hex(8)}.tar.gz"
        path = workspace / name
        try:
            image = self.docker("container", "inspect", "--format", "{{.Image}}", self.name)
            relay_image = self.docker("image", "inspect", "--format", "{{.Id}}", IMAGES["python"])
            if not IMAGE_ID.fullmatch(image) or not IMAGE_ID.fullmatch(relay_image):
                return cache or None
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as archive:
                self.docker("exec", self.name, "/bin/sh", "-c", ARCHIVE, timeout=120, archive=archive)
            return {**cache, "archive": name, "image": image, "relay_image": relay_image}
        except (BuildError, OSError):
            path.unlink(missing_ok=True)
            return cache or None

    def restore(self, plan: BuildPlan, workspace: Path, cache: dict) -> AppEndpoint | None:
        if plan.container:
            self._create_published(plan, workspace, cache)
            return self.launch(plan, workspace)
        self.frontend_archive = cache.get("frontend", "") if plan.frontend else ""
        if plan.frontend and plan.frontend.api_prefix and self._frontend_artifact(workspace) is None:
            return None
        name, image, relay_image = (cache.get(field, "") for field in ("archive", "image", "relay_image"))
        if not (isinstance(name, str) and PREPARED_NAME.fullmatch(name)
                and isinstance(image, str) and IMAGE_ID.fullmatch(image)
                and isinstance(relay_image, str) and IMAGE_ID.fullmatch(relay_image)):
            return None
        path = workspace / name
        if (not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= MAX_PREPARED_BYTES
                or not self._setup_data_available(plan)):
            return None
        for exact in dict.fromkeys((image, relay_image)):
            code, output = run_command(self.cli + ["image", "inspect", "--format", "{{.Id}}", exact], timeout=15)
            if code or output != exact:
                return None
        self._create_workload(plan, image, workspace)
        with path.open("rb") as stream:
            self.docker("exec", "-i", self.name, "tar", "-xzf", "-", "-C", "/", "--no-same-owner", timeout=120, stdin=stream)
        self.docker("exec", self.name, "touch", "/tmp/autoyou-prepared")
        return self.launch(plan, workspace, relay_image=relay_image)

    def restart(self, plan: BuildPlan, workspace: Path) -> AppEndpoint | None:
        """Start the app in a surviving workload and retain its writable files."""
        if (plan.container or (plan.frontend and plan.frontend.api_prefix and self._frontend_artifact(workspace) is None)
                or not self._workload_running() or not self._setup_data_available(plan)):
            return None
        prepared = self.docker("exec", self.name, "sh", "-c", "if test -f /tmp/autoyou-prepared; then echo ready; fi")
        if prepared != "ready":
            return None
        self._ensure_services(plan, workspace)
        if plan.mode != "cli":
            self._remove("container", self.relay)
            self._remove("container", self.loopback_bridge)
            self._exec(plan, ["/bin/sh", "-eu", "-c", STOP], timeout=12)
        return self.launch(plan, workspace)

    def _wait_for_listener(self, plan: BuildPlan, deadline: float) -> tuple[int, str]:
        project_ip = self._network_ip(self.name)
        prefer_until = time.monotonic() + PREFERRED_PORT_WAIT
        alternate = None
        stable_since = 0.0
        listeners = {}
        while time.monotonic() < deadline:
            output = self._exec(plan, ["sh", "-c", LISTENING_ADDRESSES], timeout=5)
            if output == "exited":
                raise self._serve_failure(plan, plan.port, START_COMMAND_EXITED)
            if output == "unavailable":
                return plan.port, ""
            listeners = _project_listeners(output, project_ip)
            if plan.port in listeners:
                return plan.port, listeners[plan.port]
            now = time.monotonic()
            candidate = next(iter(listeners.items())) if plan.auto_port and len(listeners) == 1 else None
            if candidate != alternate:
                alternate, stable_since = candidate, now
            if alternate and now >= prefer_until and now - stable_since >= LISTENER_STABILITY:
                return alternate
            time.sleep(0.5)
        observed = ", ".join(str(port) for port in sorted(listeners)[:8])
        hint = f"The project opened TCP ports {observed}." if observed else ""
        raise self._serve_failure(plan, plan.port, hint)

    def _serve_failure(self, plan: BuildPlan, port: int, hint: str = "") -> BuildError:
        try:
            detail = (self.docker("logs", "--tail", "20", self.name)[-2000:] if plan.container else
                      self._exec(plan, ["tail", "-c", "2000", "/tmp/autoyou-serve.log"]))
        except BuildError:
            detail = ""
        for secret in self.container_secrets:
            detail = detail.replace(secret, "[redacted]")
        return BuildError(f"The project did not serve a healthy HTTP response on port {port}. {hint} {detail}".strip())

    def launch(self, plan: BuildPlan, workspace: Path, *, relay_image: str = IMAGES["python"]) -> AppEndpoint:
        if plan.container:
            if not self._workload_running():
                raise self._serve_failure(plan, plan.port, START_COMMAND_EXITED)
        else:
            self._link_data_dirs(plan)
            if plan.mode == "cli":
                self.invoke(plan, ["--help"])
                return AppEndpoint(None, view="cli")
            command = plan.run
            options = ["-d"]
            if plan.mode == "static":
                static = ["python", "-c", PYTHON_STATIC] if plan.stack == "python" else ["node", "-e", NODE_STATIC]
                command = ["sh", "-c", 'cd "$1" && shift && exec "$@"', "serve-static", plan.directory, *static]
            elif (plan.stack == "dotnet" and len(command) > 1 and command[0] == "dotnet"
                  and PurePosixPath(command[1]).parent == PurePosixPath(DOTNET_PUBLISH_DIR)):
                # ASP.NET resolves published static assets relative to its content root.
                options.extend(("--env", f"ASPNETCORE_CONTENTROOT={DOTNET_PUBLISH_DIR}"))
            self._exec(plan, ["/usr/bin/setsid", "/bin/sh", "-c", SERVE, "serve-project", *command], *options)
        deadline = time.monotonic() + STARTUP_TIMEOUT
        project_port, address = (self._wait_for_listener(plan, deadline)
                                 if plan.mode == "web" and not plan.container else (plan.port, ""))
        relay_port = self._bridge_loopback(project_port, address, relay_image) if address else project_port
        target = self.name
        frontend_health = ()
        if plan.frontend and plan.frontend.api_prefix:
            self._start_frontend(plan.frontend, workspace, relay_port)
            target, relay_port = self.frontend_name, RELAY_PORT
            paths = (plan.health_path,)
            if plan.health_path == "/":
                paths += ("/health", "/healthz", "/readyz", plan.openapi_path or "/openapi.json")
            frontend_health = tuple(dict.fromkeys(plan.frontend.preview_path(path) for path in paths))
        elif plan.frontend:
            frontend_health = (plan.health_path,)
        host = self.relay if self.preview_network else LOOPBACK
        certificate_path = workspace / "relay.pem"
        certificate, private_key, fingerprint = _relay_certificate(certificate_path, host)
        self._relay(plan, building=False, tls=(certificate, private_key), image=relay_image,
                    project_port=relay_port, project_container=target)
        port = self._preview_port(certificate_path)
        end = max(deadline, time.monotonic() + 5)
        while time.monotonic() < end:
            if frontend_health:
                if probe_http(port, "/", certificate_path, host) == "text/html":
                    for health_path in frontend_health:
                        if probe_http(port, health_path, certificate_path, host):
                            return AppEndpoint(port, fingerprint, host=host, health_path=health_path)
            else:
                health_type = probe_http(port, plan.health_path, certificate_path, host)
                root_type = health_type if plan.health_path == "/" else probe_http(port, "/", certificate_path, host)
                healthy = bool(health_type) or plan.health_path == "/"
                if root_type == "text/html" and healthy:
                    return AppEndpoint(port, fingerprint, host=host)
                if plan.mode == "web" and healthy:
                    paths = ("/openapi.json", "/swagger.json")
                    if plan.stack == "dotnet":
                        paths = (*paths, "/openapi/v1.json", "/swagger/v1/swagger.json")
                    elif plan.stack == "java":
                        paths = (*paths, "/v3/api-docs")
                    if plan.openapi_path and plan.openapi_path not in paths:
                        paths = (plan.openapi_path, *paths)
                    schema_path = _published_openapi(port, paths, certificate_path, host)
                    if schema_path:
                        entry = "/" if root_type else plan.health_path if health_type else schema_path
                        return AppEndpoint(port, fingerprint, path=entry, view="api", host=host, openapi_path=schema_path)
                if root_type and healthy:
                    return AppEndpoint(port, fingerprint, view="api", host=host)
                if health_type and plan.health_path != "/":
                    return AppEndpoint(port, fingerprint, path=plan.health_path,
                                       view="web" if health_type == "text/html" else "api", host=host)
            exited = (not self._workload_running() if plan.container else
                      self._exec(plan, ["sh", "-c", "test ! -f /tmp/autoyou-serve.exit || cat /tmp/autoyou-serve.exit"], timeout=5))
            if exited:
                raise self._serve_failure(plan, project_port, START_COMMAND_EXITED)
            time.sleep(0.7)
        hint = f"The frontend and the API health check at {frontend_health[0]} must both respond." if frontend_health else ""
        raise self._serve_failure(plan, project_port, hint)

    def invoke(self, plan: BuildPlan, arguments: list[str]) -> str:
        return self._exec(plan, [*plan.run, *arguments], timeout=30)


def _docker_env_options(values: dict[str, str]) -> list[str]:
    # Docker reads the value from its process environment. Credentials stay
    # out of the command line and out of unrelated Docker subprocesses.
    return [part for name in values for part in ("--env", name)]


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


def _published_openapi(port: int, paths: tuple[str, ...], certificate: Path, host: str) -> str:
    with requests.Session() as session:
        session.trust_env = False
        session.verify = str(certificate)
        for path in paths:
            deadline = time.monotonic() + 4
            try:
                with session.get(f"https://{host}:{port}{path}", timeout=(2, 2), stream=True,
                                 allow_redirects=False, headers={"Accept": "application/json"}) as response:
                    media_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                    if response.status_code != 200 or not (media_type == "application/json" or media_type.endswith("+json")):
                        continue
                    body = bytearray()
                    for chunk in response.iter_content(chunk_size=16 * 1024):
                        if len(body) + len(chunk) > MAX_OPENAPI_BYTES or time.monotonic() >= deadline:
                            break
                        body.extend(chunk)
                    else:
                        schema = json.loads(body)
                        if isinstance(schema, dict) and isinstance(schema.get("paths"), dict) and schema["paths"]:
                            version = schema.get("openapi")
                            if (isinstance(version, str) and version.startswith("3.")) or schema.get("swagger") == "2.0":
                                return path
            except (requests.RequestException, ValueError, RecursionError):
                continue
    return ""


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
