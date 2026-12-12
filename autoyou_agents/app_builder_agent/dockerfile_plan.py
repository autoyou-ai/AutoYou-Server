"""Translate Docker deployment data into a plan for the isolated app runner."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from .services import compose_manifest, discover_services
from .source import BuildError, MAX_METADATA_BYTES, relative_parts


BASE_IMAGE = re.compile(
    r"(?:docker\.io/library/)?(?:(?P<python>python):(?P<py_version>3\.\d+)(?P<py_variant>-slim(?:-bookworm)?|-bookworm)?"
    r"|(?P<node>node):(?P<node_version>\d+)(?P<node_variant>-slim|-bookworm(?:-slim)?)?)"
    r"(?:\s+[Aa][Ss]\s+(?P<alias>[A-Za-z0-9_-]+))?"
)
NGINX_IMAGE = re.compile(
    r"(?:docker\.io/library/)?nginx(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@sha256:[0-9a-f]{64})?(?:\s+[Aa][Ss]\s+[A-Za-z0-9_-]+)?"
)
RUNNER_ENV = {"HOST": "0.0.0.0", "PYTHONUNBUFFERED": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "BROWSER": "none"}
RECIPE_ENVIRONMENT = {"NODE_ENV": ("production", "development", "test"), "PYTHONDONTWRITEBYTECODE": ("1",)}
APP_SERVICE_FIELDS = {
    "build", "image", "ports", "expose", "command", "entrypoint", "depends_on",
    "environment", "working_dir", "restart", "init", "container_name",
}
PYTHON_SERVERS = {"flask", "gunicorn", "hypercorn", "uvicorn"}
NGINX_SERVICE_FIELDS = {"build", "image", "ports", "expose", "restart", "init", "container_name"}
# These dependencies are available in the full official Bookworm images.
NATIVE_BUILD_PACKAGES = {
    "autoconf", "automake", "build-essential", "bzip2", "ca-certificates", "curl", "default-libmysqlclient-dev",
    "dpkg-dev", "g++", "gcc", "git", "libbz2-dev", "libc6-dev", "libevent-dev", "libffi-dev", "libgdbm-dev",
    "libglib2.0-dev", "libjpeg-dev", "liblzma-dev", "libpng-dev", "libpq-dev", "libpq5", "libsqlite3-dev", "libssl-dev",
    "libtool", "libwebp-dev", "libxml2-dev", "libxslt1-dev", "libyaml-dev", "make", "patch", "pkg-config", "python3",
    "unzip", "xz-utils", "zlib1g-dev",
}
APT_INSTALL_FLAGS = {"-y", "--yes", "-q", "-qq", "--no-install-recommends"}


@dataclass
class Recipe:
    stack: str
    runtime_version: str
    alias: str = ""
    workdir: PurePosixPath = PurePosixPath("/")
    install: list[str] = field(default_factory=list)
    build: list[str] = field(default_factory=list)
    entrypoint: list[str] = field(default_factory=list)
    command: list[str] = field(default_factory=list)
    ports: set[int] = field(default_factory=set)
    environment: dict[str, str] = field(default_factory=dict)
    native_toolchain: bool = False


def _relative(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Docker recipe path must be a string")
    if value in {".", "./"}:
        return "."
    return "/".join(relative_parts(value.removeprefix("./").removesuffix("/")))


def _arguments(value: object) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            value = json.loads(text)
        else:
            if re.search(r"[;&|<>\x60$]", text):
                raise ValueError("Shell operations are not Docker recipe arguments")
            value = shlex.split(text)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item or "\x00" in item for item in value):
        raise ValueError("Expected concrete command arguments")
    return value


def _instructions(path: Path) -> list[tuple[str, str]]:
    with path.open("rb") as stream:
        data = stream.read(MAX_METADATA_BYTES + 1)
    if len(data) > MAX_METADATA_BYTES:
        raise ValueError("Docker recipe exceeds the metadata limit")
    lines = [line for line in data.decode("utf-8").splitlines() if not line.lstrip().startswith("#")]
    text = re.sub(r"\\[ \t]*\n", " ", "\n".join(lines))
    instructions = []
    for line in text.splitlines():
        if line.strip():
            kind, value = line.strip().split(maxsplit=1)
            instructions.append((kind.upper(), value))
    return instructions


def _copy_preserves_layout(context: Path, workdir: PurePosixPath, arguments: list[str]) -> bool:
    if len(arguments) < 2:
        return False
    destination = (workdir / arguments[-1]).relative_to(workdir).as_posix()
    directory_target = arguments[-1].endswith("/") or destination == "."
    destination = _relative(destination)
    for name in arguments[:-1]:
        if name in {".", "./"}:
            if destination != ".":
                return False
            continue
        name = name.removeprefix("./").removesuffix("/")
        if re.fullmatch(r"[A-Za-z0-9_.-]+\*[A-Za-z0-9_.-]+", name):
            if destination != "." or not any(path.is_file() for path in context.glob(name)):
                return False
            continue
        local = _relative(name)
        source = context / local
        if not source.exists():
            return False
        if destination == local:
            if directory_target and not source.is_dir():
                return False
            continue
        if not directory_target or destination != PurePosixPath(local).parent.as_posix() or not source.is_file():
            return False
    return True


def _runtime_environment(values: object) -> dict[str, str]:
    if isinstance(values, list):
        if any(not isinstance(item, str) or "=" not in item for item in values):
            raise ValueError("Docker recipe environment must contain literal values")
        values = dict(item.split("=", 1) for item in values)
    if not isinstance(values, dict) or any(not isinstance(value, str) for value in values.values()):
        raise ValueError("Docker recipe requires an unsupported environment setting")
    for name, value in values.items():
        if name == "PORT":
            _tcp_port(value)
        elif RUNNER_ENV.get(name) != value and value not in RECIPE_ENVIRONMENT.get(name, ()):
            raise ValueError("Docker recipe requires an unsupported environment setting")
    return values


def _set_environment(recipe: Recipe, values: dict[str, str]) -> None:
    if (recipe.install or recipe.build) and any(recipe.environment.get(name) != value for name, value in values.items()):
        raise ValueError("Docker recipe changes the environment after build commands")
    recipe.environment.update(values)


def _tcp_port(value: object, *, minimum: int = 1024) -> int:
    port, separator, protocol = str(value).partition("/")
    if (separator and protocol.lower() != "tcp") or not re.fullmatch(r"[0-9]{1,5}", port):
        raise ValueError("Docker recipe needs one TCP port")
    number = int(port)
    if not minimum <= number <= 65535:
        raise ValueError("Docker recipe port is outside the supported listener range")
    return number


def _compose_port(service: dict, *, minimum: int = 1024) -> int | None:
    mappings = service.get("ports") or service.get("expose") or []
    if not isinstance(mappings, list):
        raise ValueError("Docker Compose ports must be a list")
    ports = set()
    for mapping in mappings:
        if isinstance(mapping, dict):
            if mapping.get("protocol", "tcp") != "tcp":
                raise ValueError("Docker Compose needs one TCP port")
            ports.add(_tcp_port(mapping.get("target"), minimum=minimum))
        else:
            ports.add(_tcp_port(str(mapping).rsplit(":", 1)[-1], minimum=minimum))
    if len(ports) > 1:
        raise ValueError("Docker Compose declares multiple app ports")
    return next(iter(ports), None)


def _build_command(recipe: Recipe, command: list[str]) -> None:
    if recipe.stack == "python" and command[:2] in (["pip", "install"], ["pip3", "install"]):
        command = ["python", "-m", "pip", *command[1:]]
    installer = (
        command[:4] == ["python", "-m", "pip", "install"] if recipe.stack == "python"
        else command[:2] in (["npm", "ci"], ["npm", "install"])
    )
    if installer and not recipe.install and not recipe.build:
        recipe.install = command
    elif recipe.stack == "node" and command[:3] == ["npm", "run", "build"] and not recipe.build:
        recipe.build = command
    else:
        raise ValueError("Docker recipe requires an unsupported build step")


def _native_packages(recipe: Recipe, value: str) -> bool:
    if not re.match(r"(?:DEBIAN_FRONTEND=noninteractive\s+)?apt-get\s", value):
        return False
    for part in value.split("&&"):
        command = shlex.split(part)
        if command[:1] == ["DEBIAN_FRONTEND=noninteractive"]:
            command = command[1:]
        if command == ["apt-get", "clean"] or command == ["rm", "-rf", "/var/lib/apt/lists/*"]:
            continue
        if command[:2] == ["apt-get", "update"] and set(command[2:]) <= {"-q", "-qq"}:
            continue
        packages = set(command[2:]) - APT_INSTALL_FLAGS
        if command[:2] != ["apt-get", "install"] or not packages or not packages <= NATIVE_BUILD_PACKAGES:
            raise ValueError("Docker recipe requires unsupported system packages or installation options")
        recipe.native_toolchain = True
    return True


def _read_recipe(instructions: list[tuple[str, str]], context: Path, versions: dict[str, set[str]]) -> Recipe:
    if not instructions or instructions[0][0] != "FROM":
        raise ValueError("Docker recipe needs one supported base image")
    image = BASE_IMAGE.fullmatch(instructions[0][1])
    if not image:
        raise ValueError("Docker recipe base image is unsupported")
    stack = "python" if image["python"] else "node"
    version = image["py_version"] or image["node_version"]
    if version not in versions[stack]:
        raise ValueError("Docker recipe runtime version is unsupported")
    variant = image["py_variant"] or image["node_variant"]
    recipe = Recipe(stack, version, alias=image["alias"] or "", native_toolchain=variant in {None, "-bookworm"})
    work_started = False
    for instruction, value in instructions[1:]:
        if instruction == "WORKDIR" and not work_started:
            workdir = _arguments(value)
            if len(workdir) != 1:
                raise ValueError("Docker recipe needs one working directory")
            local = _relative(workdir[0].removeprefix("/") or ".")
            recipe.workdir = PurePosixPath("/") / local
            work_started = True
        elif instruction == "COPY" and _copy_preserves_layout(context, recipe.workdir, _arguments(value)):
            work_started = True
        elif instruction == "RUN":
            if not _native_packages(recipe, value):
                work_started = True
                _build_command(recipe, _arguments(value))
        elif instruction == "EXPOSE":
            recipe.ports.update(_tcp_port(port) for port in value.split())
        elif instruction == "ENV":
            _set_environment(recipe, _runtime_environment(_arguments(value)))
        elif instruction == "CMD" and value.startswith("["):
            recipe.command = _arguments(value)
        elif instruction == "ENTRYPOINT" and value.startswith("["):
            recipe.entrypoint = _arguments(value)
        elif instruction == "USER" and (value in {"1000", "1000:1000"} or (stack == "node" and value == "node")):
            continue
        elif instruction in {"LABEL", "MAINTAINER"}:
            continue
        else:
            raise ValueError("Docker recipe contains an unsupported instruction")
    return recipe


def _nginx_document_root(recipe: Recipe, instructions: list[tuple[str, str]]) -> str:
    if recipe.stack != "node" or not recipe.build or not NGINX_IMAGE.fullmatch(instructions[0][1]):
        raise ValueError("Static Docker recipes need a Node build stage followed by Nginx")
    directory = ""
    for instruction, value in instructions[1:]:
        if instruction in {"LABEL", "MAINTAINER"} or (instruction == "EXPOSE" and value in {"80", "80/tcp"}):
            continue
        if instruction == "CMD" and value.startswith("[") and _arguments(value) == ["nginx", "-g", "daemon off;"]:
            continue
        if instruction != "COPY" or directory:
            raise ValueError("The Nginx stage requires a custom runtime")
        selector, assets = value.split(maxsplit=1)
        valid_stages = {"0", recipe.alias.lower()} - {""}
        if not selector.startswith("--from=") or selector.removeprefix("--from=").lower() not in valid_stages:
            raise ValueError("The Nginx stage must copy from the Node build stage")
        source, destination = _arguments(assets)
        if destination.rstrip("/") != "/usr/share/nginx/html":
            raise ValueError("The Nginx stage must use its default document root")
        directory = _relative(PurePosixPath(source).relative_to(recipe.workdir).as_posix())
        if directory == ".":
            raise ValueError("The Nginx stage must publish a dedicated build output directory")
    if not directory:
        raise ValueError("The Nginx stage does not publish a build output")
    return directory


def dockerfile_plan(source: Path, versions: dict[str, set[str]]) -> dict | None:
    """Read a single service and recipe that map to the existing app workload."""
    try:
        compose = compose_manifest(source)
        entries = compose.get("services")
        apps = ([entry for entry in entries.values() if isinstance(entry, dict) and "build" in entry]
                if isinstance(entries, dict) else [])
        if len(apps) > 1 or (apps and "include" in compose):
            return None
        service = apps[0] if apps else {}
        if service.keys() - APP_SERVICE_FIELDS:
            return None
        build = service.get("build", ".")
        if isinstance(build, str):
            build = {"context": build}
        if not isinstance(build, dict) or build.keys() - {"context", "dockerfile"}:
            return None
        base = _relative(build.get("context", "."))
        context = (source / base).resolve(strict=True)
        if not context.is_dir() or not context.is_relative_to(source.resolve()):
            return None
        filename = _relative(build.get("dockerfile", "Dockerfile"))
        if "dockerfile" not in build and not (context / filename).is_file() and (context / "Containerfile").is_file():
            filename = "Containerfile"
        path = (context / filename).resolve(strict=True)
        if not path.is_file() or not path.is_relative_to(context):
            return None
        instructions = _instructions(path)
        stages = [index for index, (kind, _) in enumerate(instructions) if kind == "FROM"]
        if len(stages) == 2:
            if service.keys() - NGINX_SERVICE_FIELDS or _compose_port(service, minimum=1) not in {None, 80}:
                return None
            runtime_stage = stages[-1]
            recipe = _read_recipe(instructions[:runtime_stage], context, versions)
            directory = _nginx_document_root(recipe, instructions[runtime_stage:])
            return {"stack": recipe.stack, "mode": "static", "workdir": base, "directory": directory,
                    "runtime_version": recipe.runtime_version, "install": recipe.install, "build": recipe.build,
                    "native_toolchain": recipe.native_toolchain,
                    "port": _tcp_port(recipe.environment.get("PORT", "8000")),
                    "environment": {key: value for key, value in recipe.environment.items() if key in RECIPE_ENVIRONMENT}}
        recipe = _read_recipe(instructions, context, versions)
        if "working_dir" in service and PurePosixPath(service["working_dir"]) != recipe.workdir:
            return None
        _set_environment(recipe, _runtime_environment(service.get("environment", {})))
        port = _compose_port(service)
        declared_port = recipe.environment.get("PORT")
        if port is None and len(recipe.ports) == 1:
            port = next(iter(recipe.ports))
        if port is None and not recipe.ports and declared_port is not None:
            port = _tcp_port(declared_port)
        if port is None or (declared_port is not None and _tcp_port(declared_port) != port):
            return None
        entrypoint = _arguments(service["entrypoint"]) if "entrypoint" in service else recipe.entrypoint
        command = _arguments(service["command"]) if "command" in service else ([] if "entrypoint" in service else recipe.command)
        run = [*entrypoint, *command]
        if recipe.stack == "python" and run and run[0] in PYTHON_SERVERS:
            run = ["python", "-m", *run]

        plan = {"stack": recipe.stack, "mode": "web", "workdir": base, "runtime_version": recipe.runtime_version,
                "install": recipe.install, "build": recipe.build, "run": run, "port": port,
                "native_toolchain": recipe.native_toolchain,
                "environment": {key: value for key, value in recipe.environment.items() if key in RECIPE_ENVIRONMENT}}
        if apps:
            dependencies = service.get("depends_on", [])
            if not isinstance(dependencies, (list, dict)) or any(not isinstance(name, str) for name in dependencies):
                return None
            companions = [item for item in discover_services(source) if item.name in dependencies]
            if {item.name for item in companions} != set(dependencies):
                return None
            plan["services"] = [asdict(item) for item in companions]
        return plan
    except (OSError, ValueError, TypeError, RecursionError):
        return None
