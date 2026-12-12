"""Read a documented public container deployment without running its shell commands."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .dockerfile_plan import _compose_port
from .services import compose_manifest
from .source import BuildError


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
        user = value.get("user", "")
        return cls(reference, mounts, environment, runtime_user(user) if user != "" else "", command)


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


def _compose_plan(source: Path) -> tuple[ContainerPlan, int] | None:
    document = compose_manifest(source)
    if document.keys() - {"version", "name", "services", "volumes"}:
        return None
    services = document.get("services")
    if not isinstance(services, dict) or not all(isinstance(item, dict) for item in services.values()):
        return None
    active = [item for item in services.values() if not item.get("profiles")]
    if len(active) != 1:
        return None
    service = active[0]
    if service.keys() - {"image", "ports", "expose", "volumes", "environment", "command", "user", "restart",
                         "container_name", "init", "read_only", "healthcheck"}:
        return None
    volumes = document.get("volumes", {})
    mounts = service.get("volumes", [])
    if not isinstance(volumes, dict) or not isinstance(mounts, list):
        return None
    port = _compose_port(service, minimum=1)
    if not port:
        return None
    return ContainerPlan.parse({
        "reference": service.get("image"), "mounts": [_volume(item, source, volumes) for item in mounts],
        "environment": _environment(service.get("environment", {})), "command": service.get("command", []),
        "user": str(service.get("user", "")),
    }), port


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


def container_deployment(source: Path, readme: str) -> tuple[ContainerPlan, int] | None:
    try:
        if composed := _compose_plan(source):
            return composed
    except ValueError:
        pass
    plans = []
    for command in DOCKER_RUN.findall(re.sub(r"\\[ \t]*\r?\n[ \t]*", " ", readme)):
        try:
            if (plan := _readme_plan(source, command)) and plan not in plans:
                plans.append(plan)
        except (ValueError, StopIteration):
            continue
    return plans[0] if len(plans) == 1 else None
