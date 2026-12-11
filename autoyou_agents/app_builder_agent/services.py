"""Recognize and configure database services on an app's isolated network."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .source import BuildError, read_yaml_mapping

SERVICE_VERSIONS = {"postgres": ("14", "15", "16", "17", "18"), "redis": ("7", "8")}
DEFAULT_SERVICE_VERSION = {"postgres": "16", "redis": "7"}
POSTGRES_ADMIN = "autoyou_admin"
SERVICE_NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}"
ACCOUNT_NAME = r"[A-Za-z_][A-Za-z0-9_-]{0,62}"
SERVICE_SECRET = re.compile(r"autoyou-db-[a-f0-9]{48}")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
RENDER_FILES = ("render.yaml", "render.yml")
OFFICIAL_SERVICE_IMAGE = re.compile(
    r"(?:(?:docker\.io|index\.docker\.io|registry-1\.docker\.io)/)?(?:library/)?"
    r"(postgres|redis)(?::(?:(\d+)(?:\.\d+)*(?:-[\w.-]+)?|latest|alpine|bookworm))?"
    r"(?:@sha256:[a-f0-9]{64})?"
)
SERVICES_FORMAT = {
    "type": "array", "maxItems": len(SERVICE_VERSIONS),
    "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(SERVICE_VERSIONS)},
            "name": {"type": "string", "pattern": f"^{SERVICE_NAME}$"},
            "version": {"type": "string"},
            "database": {"type": "string", "pattern": f"^{ACCOUNT_NAME}$"},
            "user": {"type": "string", "pattern": f"^{ACCOUNT_NAME}$"},
        },
        "required": ["kind"],
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class CompanionService:
    kind: str
    name: str = ""
    version: str = ""
    database: str = "autoyou"
    user: str = "autoyou"

    @classmethod
    def parse(cls, value: object) -> CompanionService:
        if not isinstance(value, dict):
            raise BuildError("Each app service must specify its kind.")
        try:
            service = cls(**value)
        except TypeError as exc:
            raise BuildError("Use supported fields for the app service.") from exc
        if not isinstance(service.kind, str) or service.kind not in SERVICE_VERSIONS:
            raise BuildError("App Builder can manage PostgreSQL and Redis services.")
        version = service.version if service.version != "" else DEFAULT_SERVICE_VERSION[service.kind]
        if version not in SERVICE_VERSIONS[service.kind]:
            raise BuildError(f"The app service requests an unsupported {service.kind} major version.")
        name = service.name if service.name != "" else service.kind
        if (not isinstance(name, str) or not re.fullmatch(SERVICE_NAME, name)
                or name.lower() in {"localhost", *(set(SERVICE_VERSIONS) - {service.kind})}):
            raise BuildError("Give each app service a distinct local network name.")
        if any(not isinstance(item, str) or not re.fullmatch(ACCOUNT_NAME, item)
               for item in (service.database, service.user)):
            raise BuildError("Use simple database and user names for app services.")
        if service.kind == "postgres" and (service.user.lower().startswith("pg_") or service.user.lower() == POSTGRES_ADMIN
                                            or service.database.lower() in {"template0", "template1"}):
            raise BuildError("Use a PostgreSQL application database and account.")
        if service.kind == "redis" and (service.database != "autoyou" or service.user != "autoyou"):
            raise BuildError("The managed Redis service uses its default database and account.")
        return cls(service.kind, name.lower(), version, service.database, service.user)

    @property
    def image(self) -> str:
        return f"postgres:{self.version}-bookworm" if self.kind == "postgres" else f"redis:{self.version}-alpine"

    @property
    def owner(self) -> str:
        return "999:999" if self.kind == "postgres" else "999:1000"

    @property
    def data_path(self) -> str:
        if self.kind == "redis":
            return "/data"
        return "/var/lib/postgresql" if int(self.version) >= 18 else "/var/lib/postgresql/data"

    def app_environment(self, password: str) -> dict[str, str]:
        if self.kind == "redis":
            return {"REDIS_URL": f"redis://:{password}@{self.name}:6379/0", "REDIS_HOST": self.name,
                    "REDIS_PORT": "6379", "REDIS_PASSWORD": password}
        return {"DATABASE_URL": f"postgresql://{self.user}:{password}@{self.name}:5432/{self.database}?sslmode=disable",
                "PGHOST": self.name, "PGPORT": "5432", "PGUSER": self.user, "PGPASSWORD": password,
                "PGDATABASE": self.database, "PGSSLMODE": "disable", "POSTGRES_HOST": self.name, "POSTGRES_PORT": "5432",
                "POSTGRES_USER": self.user, "POSTGRES_PASSWORD": password, "POSTGRES_DB": self.database,
                "DB_HOST": self.name, "DB_PORT": "5432", "DB_USER": self.user, "DB_PASSWORD": password, "DB_NAME": self.database}

    def service_environment(self, password: str) -> dict[str, str]:
        if self.kind == "redis":
            return {"REDIS_PASSWORD": password}
        data_dir = f"{self.data_path}/{self.version}/docker" if int(self.version) >= 18 else f"{self.data_path}/autoyou"
        return {"POSTGRES_USER": POSTGRES_ADMIN, "POSTGRES_DB": "postgres",
                "POSTGRES_PASSWORD": "autoyou-db-" + secrets.token_hex(24),
                "PGDATA": data_dir,
                "POSTGRES_INITDB_ARGS": "--auth-local=trust --auth-host=scram-sha-256",
                "AUTOYOU_POSTGRES_USER": self.user, "AUTOYOU_POSTGRES_DATABASE": self.database,
                "AUTOYOU_POSTGRES_PASSWORD": password}


def parse_services(value: object) -> list[CompanionService]:
    if not isinstance(value, list) or len(value) > len(SERVICE_VERSIONS):
        raise BuildError("An app can use one PostgreSQL service and one Redis service.")
    services = [CompanionService.parse(item) for item in value]
    if len({service.kind for service in services}) != len(services) or len({service.name for service in services}) != len(services):
        raise BuildError("App services must have distinct kinds and network names.")
    return services


def _compose_environment(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return dict(item.split("=", 1) for item in value if isinstance(item, str) and "=" in item)
    return {}


def _compose_account(environment: dict, key: str) -> str:
    value = environment.get(key, "")
    if not isinstance(value, str):
        return "autoyou"
    fallback = re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]+)\}", value)
    if fallback:
        value = fallback[1]
    return value if re.fullmatch(ACCOUNT_NAME, value) else "autoyou"


def _read_deployment_file(source: Path, names: tuple[str, ...]) -> dict:
    path = next((source / name for name in names if (source / name).is_file()), None)
    return read_yaml_mapping(path) if path is not None else {}


def _compose_services(document: dict) -> list[CompanionService]:
    entries = document.get("services")
    if not isinstance(entries, dict):
        return []
    supported = {}
    referenced = set()
    for name, entry in entries.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        image = entry.get("image")
        match = OFFICIAL_SERVICE_IMAGE.fullmatch(image) if isinstance(image, str) else None
        if match:
            supported[name] = (match, entry)
        else:
            dependencies = entry.get("depends_on")
            if isinstance(dependencies, (list, dict)):
                referenced.update(item for item in dependencies if isinstance(item, str))
    chosen = [name for name in supported if name in referenced]
    if not chosen and supported and set(entries) == set(supported):
        chosen = [name for name, (_, entry) in supported.items() if not entry.get("profiles")]
    plans = []
    for name in chosen:
        match, entry = supported[name]
        kind, version = match.groups()
        plan = {"kind": kind, "name": name, "version": version or ""}
        if kind == "postgres":
            environment = _compose_environment(entry.get("environment"))
            plan.update(database=_compose_account(environment, "POSTGRES_DB"), user=_compose_account(environment, "POSTGRES_USER"))
        plans.append(plan)
    return parse_services(plans)


def _render_services(document: dict) -> list[CompanionService]:
    databases, services = document.get("databases"), document.get("services")
    if not isinstance(databases, list) or not isinstance(services, list):
        return []
    referenced = set()
    for service in services:
        env_vars = service.get("envVars") if isinstance(service, dict) else None
        if not isinstance(env_vars, list):
            continue
        for item in env_vars:
            if not isinstance(item, dict) or item.get("key") != "DATABASE_URL":
                continue
            reference = item.get("fromDatabase")
            if (isinstance(reference, dict) and reference.get("property") == "connectionString"
                    and isinstance(reference.get("name"), str)):
                referenced.add(reference["name"])
    return parse_services([
        {"kind": "postgres", "name": entry["name"], "version": entry.get("postgresMajorVersion", ""),
         "database": entry.get("databaseName", "autoyou"), "user": entry.get("user", "autoyou")}
        for entry in databases if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"] in referenced
    ])


def render_blueprint(source: Path) -> dict:
    return _read_deployment_file(source, RENDER_FILES)


def compose_manifest(source: Path) -> dict:
    return _read_deployment_file(source, COMPOSE_FILES)


def discover_services(source: Path) -> list[CompanionService]:
    return _compose_services(compose_manifest(source)) or _render_services(render_blueprint(source))


def service_password(service: CompanionService, workspace: Path, *, existing_data: bool) -> str:
    path = workspace / f"{service.kind}-credentials.json"
    identity = {"version": service.version, "database": service.database, "user": service.user}
    try:
        saved = load_secure_json(path)
        if saved is None and not path.exists() and not existing_data:
            password = "autoyou-db-" + secrets.token_hex(24)
            save_secure_json(path, {**identity, "password": password})
            return password
    except (OSError, SecureStorageError) as exc:
        raise BuildError(f"App Builder could not open the saved {service.kind} credentials.") from exc
    if not isinstance(saved, dict) or not isinstance(saved.get("password"), str) or not SERVICE_SECRET.fullmatch(saved["password"]):
        raise BuildError(f"App Builder needs the original {service.kind} credentials to reopen its saved data.")
    if any(saved.get(key) != value for key, value in identity.items()):
        raise BuildError(f"The saved {service.kind} data uses a different major version or account. Use its original settings.")
    return saved["password"]
