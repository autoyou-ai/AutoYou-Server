"""Read a documented public container deployment without running its shell commands."""

from __future__ import annotations

import re
import secrets
import shlex
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import dotenv_values
from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .dockerfile_plan import _compose_port
from .services import CompanionService, OFFICIAL_SERVICE_IMAGE, _compose_services, compose_manifest
from .source import MAX_METADATA_BYTES, BuildError


REGISTRIES = {"docker.io", "ghcr.io", "quay.io", "registry.gitlab.com", "public.ecr.aws"}
COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
REFERENCE = re.compile(
    rf"(?P<name>{COMPONENT}(?:/{COMPONENT})*)(?::(?P<tag>[a-zA-Z0-9_][a-zA-Z0-9_.-]{{0,127}}))?"
    r"(?:@(?P<digest>sha256:[a-f0-9]{64}))?"
)
VARIABLE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,127}")
DIRECTORY = re.compile(r"(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63})+")
VOLUME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
MAX_MOUNTS = 8
SECRET_NAMES = {"APP_SECRET", "ENCRYPTION_KEY", "JWT_SECRET", "SECRET_KEY", "SESSION_SECRET", "TWO_FACTOR_ENCRYPTION_KEY"}
SECRET_PLACEHOLDERS = {"change-me", "changeme", "replace-me", "replace-me-with-a-random-string",
                       "replace-me-with-a-64-character-hex-string"}
COMPOSE_VARIABLE = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([-?])([^{}\r\n]*))?\}")
HEX_SECRET = re.compile(r"[a-f0-9]{64}")
LOCAL_HEALTH_URL = re.compile(r"http://(?:localhost|127\.0\.0\.1)(?::([0-9]+))?(/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]*)")
MANAGED_PORTS = {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "redis": 6379}
SQL_SCHEMES = {"postgres": {"postgres", "postgresql"}, "mysql": {"mysql"}, "mariadb": {"mysql", "mariadb"}}
CONNECTION_OVERRIDES = {"host", "hostaddr", "port", "user", "username", "password", "dbname", "database",
                        "service", "servicefile", "passfile", "socket", "sslkey", "sslcert", "sslrootcert"}
DOCKER_RUN = re.compile(r"^[ \t]*(?:\$[ \t]+)?docker[ \t]+run[ \t]+([^\n]+)$", re.M)
RUN_OPTIONS = {"--name": "name", "--restart": "restart", "-p": "port", "--publish": "port",
               "-e": "environment", "--env": "environment", "-v": "volume", "--volume": "volume",
               "-u": "user", "--user": "user"}
CONTAINER_FORMAT = {
    "type": "object",
    "properties": {
        "reference": {"type": "string", "maxLength": 255},
        "mounts": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_MOUNTS},
        "environment": {"type": "object", "additionalProperties": {"type": "string"}},
        "user": {"type": "string"},
        "command": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
        "generate_secrets": {"type": "array", "items": {"type": "string", "enum": sorted(SECRET_NAMES)},
                             "maxItems": len(SECRET_NAMES), "uniqueItems": True},
    },
    "required": ["reference"],
    "additionalProperties": False,
}


def public_image(reference: object) -> str:
    match = REFERENCE.fullmatch(reference) if isinstance(reference, str) and len(reference) <= 255 else None
    if not match:
        raise BuildError("Use a public container image reference with a tag or SHA-256 digest.")
    name = match["name"]
    first, _, remainder = name.partition("/")
    if remainder and "." in first:
        if first not in REGISTRIES:
            raise BuildError("Use a supported public container registry.")
        registry, name = first, remainder
    else:
        registry = "docker.io"
    if registry == "docker.io" and "/" not in name:
        name = "library/" + name
    suffix = ("@" + match["digest"]) if match["digest"] else ":" + (match["tag"] or "latest")
    return f"{registry}/{name}{suffix}"


def image_repository(reference: str) -> str:
    return public_image(reference).split("@", 1)[0].split(":", 1)[0]


def data_mounts(paths: object) -> list[str]:
    if not isinstance(paths, list) or len(paths) > MAX_MOUNTS:
        raise BuildError("A published app can use up to eight private data directories.")
    reserved = ("/proc", "/sys", "/dev", "/etc", "/run", "/tmp", "/var/run")
    for path in paths:
        if (not isinstance(path, str) or len(path) > 240 or not DIRECTORY.fullmatch(path)
                or any(path == base or path.startswith(base + "/") for base in reserved)):
            raise BuildError("A published app needs ordinary absolute data directories.")
    if len(set(paths)) != len(paths) or any(
        right.startswith(left + "/") for left in paths for right in paths
    ):
        raise BuildError("The published app's private data directories must be distinct and non-overlapping.")
    return paths


def runtime_user(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,4}(?::[1-9][0-9]{0,4})?", value):
        raise BuildError("A published app must run as a non-root numeric user and group.")
    user, _, group = value.partition(":")
    group = group or user
    if max(int(user), int(group)) > 65535:
        raise BuildError("The app container user or group is outside the supported range.")
    return f"{user}:{group}"


@dataclass
class ContainerPlan:
    reference: str
    mounts: list[str] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    user: str = ""
    command: list[str] = field(default_factory=list)
    generate_secrets: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, value: object) -> ContainerPlan:
        if not isinstance(value, dict) or value.keys() - CONTAINER_FORMAT["properties"].keys():
            raise BuildError("Use the supported fields for a published container app.")
        reference = public_image(value.get("reference"))
        mounts = data_mounts(value.get("mounts", []))
        environment = value.get("environment", {})
        if (not isinstance(environment, dict) or len(environment) > 40 or any(
            not isinstance(name, str) or not VARIABLE.fullmatch(name) or not isinstance(setting, str)
            or len(setting) > 1024 or re.search(r"[\x00\r\n]|\$\{", setting)
            for name, setting in environment.items()
        )):
            raise BuildError("Container environment settings must use literal values.")
        command = value.get("command", [])
        if (not isinstance(command, list) or len(command) > 32 or any(
            not isinstance(argument, str) or not argument or len(argument) > 300
            or re.search(r"[\x00\r\n]|\$\{", argument) for argument in command
        )):
            raise BuildError("Use a bounded argument array for the container's command.")
        generated = value.get("generate_secrets", [])
        if (not isinstance(generated, list)
                or any(not isinstance(name, str) or name not in SECRET_NAMES or name in environment for name in generated)
                or len(set(generated)) != len(generated)):
            raise BuildError("Use distinct supported secret variables without literal overrides.")
        user = value.get("user", "")
        return cls(reference, mounts, environment, runtime_user(user) if user != "" else "", command, generated)


@dataclass
class PublishedDeployment:
    container: ContainerPlan
    port: int
    services: list[CompanionService] = field(default_factory=list)
    health_path: str = "/"


def published_app_secrets(workspace: Path, names: list[str], *, restoring: bool) -> dict[str, str]:
    if not names:
        return {}
    path = workspace / "published-app-secrets.json"
    try:
        saved = load_secure_json(path)
        if saved is None and not path.exists():
            saved = {}
        if not isinstance(saved, dict) or any(
            name not in SECRET_NAMES or not isinstance(value, str) or not HEX_SECRET.fullmatch(value)
            for name, value in saved.items()
        ):
            raise BuildError("The published app's saved secrets are invalid.")
        missing = set(names) - saved.keys()
        if missing:
            if restoring:
                raise BuildError("The published app needs its original secrets to restart.")
            saved.update((name, secrets.token_hex(32)) for name in missing)
            save_secure_json(path, saved)
        return {name: saved[name] for name in names}
    except (OSError, SecureStorageError) as exc:
        raise BuildError("App Builder could not open the published app's secrets.") from exc


def _volume(value: object, source: Path, declared: dict | None = None) -> str:
    if not isinstance(value, str):
        raise BuildError("Use named volumes or fresh data folders for a published app.")
    parts = value.split(":")
    if len(parts) not in {2, 3} or (len(parts) == 3 and parts[2] != "rw"):
        raise BuildError("Published apps need writable private data volumes.")
    name, target = parts[:2]
    if VOLUME.fullmatch(name) and (declared is None or name in declared and declared[name] in ({}, "", None)):
        return target
    # These documented destinations describe fresh app data. AutoYou allocates
    # that data in its own volume and never binds a repo or host path.
    if name.startswith("../") or not name.startswith(("~/", "./")):
        raise BuildError("A published app cannot mount files from the server.")
    relative = name[2:]
    if not relative or not all(VOLUME.fullmatch(part) or re.fullmatch(r"\.[a-zA-Z0-9_-]{1,60}", part)
                               for part in relative.split("/")):
        raise BuildError("Use a simple fresh data folder for the published app.")
    if name.startswith("./") and (source / relative).exists():
        raise BuildError("A published app cannot bind repository files.")
    return target


def _environment(values: object) -> dict[str, str]:
    if isinstance(values, dict):
        return {key: str(value).lower() if isinstance(value, bool) else str(value) if isinstance(value, (int, float))
                else value for key, value in values.items()}
    if isinstance(values, list) and all(isinstance(item, str) and "=" in item for item in values):
        return dict(item.split("=", 1) for item in values)
    raise BuildError("The published app needs literal environment values.")


def _project_variables(source: Path) -> dict[str, str | None]:
    path = source / ".env"
    if not path.is_file() or path.is_symlink():
        return {}
    with path.open("rb") as stream:
        body = stream.read(MAX_METADATA_BYTES + 1)
    if len(body) > MAX_METADATA_BYTES:
        raise BuildError("The Compose environment file is too large.")
    return dotenv_values(stream=StringIO(body.decode("utf-8-sig")), interpolate=False)


def _resolved_environment(values: object, variables: dict[str, str | None]) -> dict[str, str]:
    def substitute(match: re.Match) -> str:
        value = variables.get(match[1])
        if value is not None and (value or match[2] is None):
            return value
        return match[3] if match[2] == "-" else match[0]

    return {name: COMPOSE_VARIABLE.sub(substitute, value) if isinstance(value, str) else value
            for name, value in _environment(values).items()}


def _compose_secrets(environment: dict[str, str]) -> list[str]:
    generated = []
    for name, value in list(environment.items()):
        variable = COMPOSE_VARIABLE.fullmatch(value) if isinstance(value, str) else None
        placeholder = isinstance(value, str) and value in SECRET_PLACEHOLDERS
        required = variable and variable[1] == name and variable[2] in {"?", None}
        if name in SECRET_NAMES and (placeholder or required):
            generated.append(name)
            del environment[name]
    return generated


def _service_connections(services: list[CompanionService]) -> dict[str, CompanionService]:
    return {"REDIS_URL" if service.kind == "redis" else "DATABASE_URL": service for service in services}


def _compose_connections(environment: dict[str, str], services: list[CompanionService]) -> None:
    """Keep connection options while leaving credentials to the managed service."""
    for key, service in _service_connections(services).items():
        if key not in environment:
            continue
        value = environment[key]
        if not isinstance(value, str):
            raise BuildError("Use a connection URL for the managed app service.")
        url = urlsplit(value)
        schemes = {"redis"} if service.kind == "redis" else SQL_SCHEMES[service.kind]
        path = url.path or ("/0" if service.kind == "redis" else f"/{service.database}")
        if (url.scheme not in schemes or url.hostname != service.name or url.fragment
                or url.port not in {None, MANAGED_PORTS[service.kind]}
                or any(name.lower() in CONNECTION_OVERRIDES for name, _ in parse_qsl(url.query))
                or (path != f"/{service.database}" if service.kind != "redis" else not re.fullmatch(r"/(?:[0-9]|1[0-5])", path))):
            raise BuildError("Compose must connect to its declared database or Redis service.")
        environment[key] = urlunsplit((url.scheme, f"{service.name}:{MANAGED_PORTS[service.kind]}", path, url.query, ""))


def published_app_environment(settings: dict[str, str], managed: dict[str, str]) -> dict[str, str]:
    result = {**settings, **managed}
    for key in (settings.keys() & managed.keys()) & {"DATABASE_URL", "REDIS_URL"}:
        try:
            template, actual = urlsplit(settings[key]), urlsplit(managed[key])
        except ValueError:
            continue
        schemes = {"redis"} if key == "REDIS_URL" else (
            {"postgres", "postgresql"} if actual.scheme == "postgresql" else {"mysql", "mariadb"}
        )
        if template.hostname != actual.hostname or template.scheme not in schemes:
            continue
        # Runtime options such as PostgreSQL schema and Redis database index
        # can follow the recipe. The managed network and credentials stay local.
        query = {name: value for name, value in parse_qsl(template.query, keep_blank_values=True)
                 if name.lower() not in CONNECTION_OVERRIDES}
        query.update(parse_qsl(actual.query))
        path = (template.path or actual.path) if key == "REDIS_URL" else actual.path
        result[key] = urlunsplit((template.scheme, actual.netloc, path, urlencode(query), ""))
    return result


def _compose_health_path(service: dict, port: int) -> str:
    health = service.get("healthcheck")
    test = health.get("test") if isinstance(health, dict) else None
    if isinstance(test, list) and test[:1] == ["CMD"] and all(isinstance(item, str) for item in test):
        command = test[1:]
    elif isinstance(test, str) or isinstance(test, list) and len(test) == 2 and test[0] == "CMD-SHELL" and isinstance(test[1], str):
        command = shlex.split(test if isinstance(test, str) else test[1])
    else:
        return "/"
    if command and command[0] in {"curl", "wget"}:
        urls = [match for arg in command if (match := LOCAL_HEALTH_URL.fullmatch(arg))]
        if len(urls) == 1 and int(urls[0][1] or 80) == port:
            return urls[0][2]
    return "/"


def _compose_plan(source: Path) -> PublishedDeployment | None:
    document = compose_manifest(source)
    if document.keys() - {"version", "name", "services", "volumes"}:
        return None
    services = document.get("services")
    if not isinstance(services, dict) or not all(isinstance(name, str) and isinstance(item, dict)
                                                for name, item in services.items()):
        return None
    active = {name: item for name, item in services.items() if not item.get("profiles")}
    companions = {name: item for name, item in active.items()
                  if isinstance(item.get("image"), str) and OFFICIAL_SERVICE_IMAGE.fullmatch(item["image"])}
    apps = [item for name, item in active.items() if name not in companions]
    if len(apps) != 1:
        return None
    service = apps[0]
    if service.keys() - {"image", "ports", "expose", "volumes", "environment", "command", "user", "restart",
                         "container_name", "init", "read_only", "healthcheck", "depends_on"}:
        return None
    dependencies = service.get("depends_on", [])
    if not isinstance(dependencies, (list, dict)) or any(
        not isinstance(name, str) or name not in companions for name in dependencies
    ):
        return None
    volumes = document.get("volumes", {})
    mounts = service.get("volumes", [])
    if not isinstance(volumes, dict) or not isinstance(mounts, list):
        return None
    variables = _project_variables(source)
    managed_services = _compose_services({"services": {
        name: {**entry, "environment": _resolved_environment(entry.get("environment", {}), variables)}
        for name, entry in companions.items()
    }})
    for companion in managed_services:
        spec = next(item for name, item in companions.items() if name.lower() == companion.name)
        if spec.keys() - {"image", "environment", "volumes", "ports", "expose", "init", "restart", "healthcheck", "container_name"}:
            return None
        data = spec.get("volumes", [])
        if not isinstance(data, list) or len(data) > 1 or any(
            _volume(item, source, volumes) != companion.data_path for item in data
        ):
            return None
        service_port = _compose_port(spec, minimum=1)
        if service_port is not None and service_port != MANAGED_PORTS[companion.kind]:
            return None
    port = _compose_port(service, minimum=1)
    if not port:
        return None
    environment = _resolved_environment(service.get("environment", {}), variables)
    generated = _compose_secrets(environment)
    _compose_connections(environment, managed_services)
    container = ContainerPlan.parse({
        "reference": service.get("image"), "mounts": [_volume(item, source, volumes) for item in mounts],
        "environment": environment, "command": service.get("command", []),
        "user": str(service.get("user", "")), "generate_secrets": generated,
    })
    return PublishedDeployment(container, port, managed_services, _compose_health_path(service, port))


def _readme_plan(source: Path, command: str) -> tuple[ContainerPlan, int] | None:
    args = iter(shlex.split(command, comments=True))
    settings: dict[str, list[str]] = {}
    for argument in args:
        if not argument.startswith("-"):
            port = _compose_port({"ports": settings.get("port", [])}, minimum=1)
            if not port:
                return None
            extra = list(args)
            if any(part in {"&&", "||", "|", ";", "&", ">", "<"} for part in extra):
                return None
            return ContainerPlan.parse({
                "reference": argument, "mounts": [_volume(item, source) for item in settings.get("volume", [])],
                "environment": _environment(settings.get("environment", [])),
                "user": settings.get("user", [""])[-1], "command": extra,
            }), port
        option, equals, value = argument.partition("=")
        if option in {"-d", "--detach", "--rm", "--init", "--read-only"} and not equals:
            continue
        field_name = RUN_OPTIONS.get(option)
        if not field_name:
            return None
        settings.setdefault(field_name, []).append(value if equals else next(args))
    return None


def container_deployment(source: Path, readme: str) -> PublishedDeployment | None:
    try:
        if composed := _compose_plan(source):
            return composed
    except (OSError, ValueError):
        pass
    plans = []
    for command in DOCKER_RUN.findall(re.sub(r"\\[ \t]*\r?\n[ \t]*", " ", readme)):
        try:
            if (plan := _readme_plan(source, command)) and plan not in plans:
                plans.append(plan)
        except (ValueError, StopIteration):
            continue
    return PublishedDeployment(*plans[0]) if len(plans) == 1 else None
