"""Recognize and configure database services on an app's isolated network."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .source import BuildError, read_yaml_mapping

SERVICE_VERSIONS = {
    "postgres": ("14", "15", "16", "17", "18"), "redis": ("7", "8"),
    "mysql": ("8.0", "8.4"), "mariadb": ("10.11", "11.4", "11.8"),
}
DEFAULT_SERVICE_VERSION = {"postgres": "16", "redis": "7", "mysql": "8.4", "mariadb": "11.8"}
SERVICE_VERSION_ALIASES = {"mysql": {"8": "8.4"}, "mariadb": {"10": "10.11", "11": "11.8"}}
MYSQL_SERVICES = {"mysql", "mariadb"}
MANAGED_PORTS = {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "redis": 6379}
URL_SCHEMES = {"postgres": {"postgres", "postgresql"}, "mysql": {"mysql"}, "mariadb": {"mysql", "mariadb"},
               "redis": {"redis"}}
CONNECTION_OVERRIDES = {"host", "hostaddr", "port", "user", "username", "password", "dbname", "database",
                        "service", "servicefile", "passfile", "socket", "sslkey", "sslcert", "sslrootcert",
                        "sslpassword", "sslcrl", "sslcrldir"}
MAX_SERVICES = 2
POSTGRES_ADMIN = "autoyou_admin"
SERVICE_NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}"
ACCOUNT_NAME = r"[A-Za-z_][A-Za-z0-9_-]{0,62}"
SERVICE_SECRET = re.compile(r"autoyou-db-[a-f0-9]{48}")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
RENDER_FILES = ("render.yaml", "render.yml")
OFFICIAL_SERVICE_IMAGE = re.compile(
    r"(?:(?:docker\.io|index\.docker\.io|registry-1\.docker\.io)/)?(?:library/)?"
    r"(postgres|redis|mysql|mariadb)(?::(?:(\d+)(?:\.(\d+))?(?:\.\d+)*(?:-[\w.-]+)?|latest|alpine|bookworm))?"
    r"(?:@sha256:[a-f0-9]{64})?"
)
SERVICES_FORMAT = {
    "type": "array", "maxItems": MAX_SERVICES,
    "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(SERVICE_VERSIONS)},
            "name": {"type": "string", "pattern": f"^{SERVICE_NAME}$"},
            "version": {"type": "string"},
            "database": {"type": "string", "pattern": f"^{ACCOUNT_NAME}$"},
            "user": {"type": "string", "pattern": f"^{ACCOUNT_NAME}$"},
            "connection_url": {"type": "string", "maxLength": 2048},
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
    connection_url: str = ""

    @classmethod
    def parse(cls, value: object) -> CompanionService:
        if not isinstance(value, dict):
            raise BuildError("Each app service must specify its kind.")
        try:
            service = cls(**value)
        except TypeError as exc:
            raise BuildError("Use supported fields for the app service.") from exc
        if not isinstance(service.kind, str) or service.kind not in SERVICE_VERSIONS:
            raise BuildError("App Builder can manage PostgreSQL, MySQL, MariaDB, and Redis services.")
        version = service.version if service.version != "" else DEFAULT_SERVICE_VERSION[service.kind]
        if isinstance(version, str):
            version = SERVICE_VERSION_ALIASES.get(service.kind, {}).get(version, version)
        if version not in SERVICE_VERSIONS[service.kind]:
            raise BuildError(f"The app service requests an unsupported {service.kind} version.")
        name = service.name if service.name != "" else service.kind
        reserved = {"localhost", "postgres" if service.kind == "redis" else "redis"}
        if (not isinstance(name, str) or not re.fullmatch(SERVICE_NAME, name)
                or name.lower() in reserved):
            raise BuildError("Give each app service a distinct local network name.")
        if any(not isinstance(item, str) or not re.fullmatch(ACCOUNT_NAME, item)
               for item in (service.database, service.user)):
            raise BuildError("Use simple database and user names for app services.")
        if service.kind == "postgres" and (service.user.lower().startswith("pg_") or service.user.lower() == POSTGRES_ADMIN
                                            or service.database.lower() in {"template0", "template1"}):
            raise BuildError("Use a PostgreSQL application database and account.")
        if service.kind in MYSQL_SERVICES and (service.user.lower() in {"root", "mysql", "healthcheck"}
                                               or service.database.lower() in {"mysql", "information_schema", "performance_schema", "sys"}
                                               or (service.kind == "mysql" and len(service.user) > 32)):
            raise BuildError("Use a MySQL or MariaDB application database and account.")
        if service.kind == "redis" and (service.database != "autoyou" or service.user != "autoyou"):
            raise BuildError("The managed Redis service uses its default database and account.")
        service = replace(service, name=name.lower(), version=version)
        if service.connection_url != "":
            service = replace(service, connection_url=service.connection_template(service.connection_url))
        return service

    @property
    def image(self) -> str:
        if self.kind in MYSQL_SERVICES:
            return f"{self.kind}:{self.version}"
        return f"postgres:{self.version}-bookworm" if self.kind == "postgres" else f"redis:{self.version}-alpine"

    @property
    def owner(self) -> str:
        return "999:1000" if self.kind == "redis" else "999:999"

    @property
    def data_path(self) -> str:
        if self.kind == "redis":
            return "/data"
        if self.kind in MYSQL_SERVICES:
            return "/var/lib/mysql"
        return "/var/lib/postgresql" if int(self.version) >= 18 else "/var/lib/postgresql/data"

    @property
    def url_variable(self) -> str:
        return "REDIS_URL" if self.kind == "redis" else "DATABASE_URL"

    def connection_template(self, value: str) -> str:
        """Keep the local service address and options without accepting its project credentials."""
        if not isinstance(value, str) or not 0 < len(value) <= 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
            raise BuildError("Use a connection URL for the managed app service.")
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError as exc:
            raise BuildError("Use a connection URL for the managed app service.") from exc
        default_path = "/0" if self.kind == "redis" else f"/{self.database}"
        path = url.path or default_path
        valid_path = bool(re.fullmatch(r"/(?:[0-9]|1[0-5])", path)) if self.kind == "redis" else path == default_path
        if (url.scheme not in URL_SCHEMES[self.kind] or url.hostname not in {self.name, self.kind} or url.fragment
                or port not in {None, MANAGED_PORTS[self.kind]} or not valid_path
                or "$" in url.query or any(name.lower() in CONNECTION_OVERRIDES for name, _ in parse_qsl(url.query))):
            raise BuildError("Connect to the app's declared database or Redis service.")
        return urlunsplit((url.scheme, f"{self.name}:{MANAGED_PORTS[self.kind]}", path, url.query, ""))

    def app_environment(self, password: str) -> dict[str, str]:
        if self.kind == "redis":
            env = {"REDIS_URL": f"redis://:{password}@{self.name}:6379/0", "REDIS_HOST": self.name,
                   "REDIS_PORT": "6379", "REDIS_PASSWORD": password}
        elif self.kind in MYSQL_SERVICES:
            connection = {"HOST": self.name, "PORT": "3306", "USER": self.user,
                          "PASSWORD": password, "DATABASE": self.database}
            prefixes = ("DB", "MYSQL", "MARIADB") if self.kind == "mariadb" else ("DB", "MYSQL")
            env = {"DATABASE_URL": f"mysql://{self.user}:{password}@{self.name}:3306/{self.database}",
                   "DB_NAME": self.database, "DB_USERNAME": self.user,
                   **{f"{prefix}_{key}": value for prefix in prefixes for key, value in connection.items()}}
        else:
            env = {"DATABASE_URL": f"postgresql://{self.user}:{password}@{self.name}:5432/{self.database}?sslmode=disable",
                   "PGHOST": self.name, "PGPORT": "5432", "PGUSER": self.user, "PGPASSWORD": password,
                   "PGDATABASE": self.database, "PGSSLMODE": "disable", "POSTGRES_HOST": self.name, "POSTGRES_PORT": "5432",
                   "POSTGRES_USER": self.user, "POSTGRES_PASSWORD": password, "POSTGRES_DB": self.database,
                   "DB_HOST": self.name, "DB_PORT": "5432", "DB_USER": self.user, "DB_PASSWORD": password, "DB_NAME": self.database}
        if self.connection_url:
            key = self.url_variable
            env[key] = connection_with_options(self.connection_url, env[key])
        return env

    def service_environment(self, password: str) -> dict[str, str]:
        if self.kind == "redis":
            return {"REDIS_PASSWORD": password}
        if self.kind in MYSQL_SERVICES:
            return {"MYSQL_DATABASE": self.database, "MYSQL_USER": self.user, "MYSQL_PASSWORD": password,
                    "MYSQL_ROOT_HOST": "localhost", "MYSQL_ROOT_PASSWORD": "autoyou-db-" + secrets.token_hex(24)}
        data_dir = f"{self.data_path}/{self.version}/docker" if int(self.version) >= 18 else f"{self.data_path}/autoyou"
        return {"POSTGRES_USER": POSTGRES_ADMIN, "POSTGRES_DB": "postgres",
                "POSTGRES_PASSWORD": "autoyou-db-" + secrets.token_hex(24),
                "PGDATA": data_dir,
                "POSTGRES_INITDB_ARGS": "--auth-local=trust --auth-host=scram-sha-256",
                "AUTOYOU_POSTGRES_USER": self.user, "AUTOYOU_POSTGRES_DATABASE": self.database,
                "AUTOYOU_POSTGRES_PASSWORD": password}


def connection_with_options(value: str, managed: str) -> str:
    try:
        template, actual = urlsplit(value), urlsplit(managed)
    except ValueError:
        return managed
    schemes = {"redis"} if actual.scheme == "redis" else (
        {"postgres", "postgresql"} if actual.scheme == "postgresql" else {"mysql", "mariadb"}
    )
    if template.hostname != actual.hostname or template.scheme not in schemes:
        return managed
    query = {name: value for name, value in parse_qsl(template.query, keep_blank_values=True)
             if name.lower() not in CONNECTION_OVERRIDES}
    query.update(parse_qsl(actual.query))
    path = (template.path or actual.path) if actual.scheme == "redis" else actual.path
    return urlunsplit((template.scheme, actual.netloc, path, urlencode(query), ""))


def parse_services(value: object) -> list[CompanionService]:
    if not isinstance(value, list) or len(value) > MAX_SERVICES:
        raise BuildError("An app can use one SQL database and one Redis service.")
    services = [CompanionService.parse(item) for item in value]
    aliases: set[str] = set()
    for service in services:
        names = {service.kind, service.name}
        if aliases & names:
            raise BuildError("App services must have distinct kinds and network names.")
        aliases.update(names)
    if sum(service.kind != "redis" for service in services) > 1:
        raise BuildError("An app can use one SQL database and one Redis service.")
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


def _compose_connection(service: CompanionService, environments: list[dict]) -> str:
    key = service.url_variable
    templates = set()
    for env in environments:
        if key not in env:
            continue
        value = env[key]
        if isinstance(value, str):
            reference = re.fullmatch(rf"\$\{{{key}(?::([-?])([^{{}}]*))?\}}", value)
            if value in {"", f"${key}"} or (reference and reference[1] != "-"):
                continue
            if reference:
                value = reference[2]
        templates.add(service.connection_template(value))
    if len(templates) > 1:
        raise BuildError("The Compose apps use different connection options for the same service.")
    return next(iter(templates), "")


def _compose_services(document: dict) -> list[CompanionService]:
    entries = document.get("services")
    if not isinstance(entries, dict):
        return []
    supported = {}
    referenced = {}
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
                environment = _compose_environment(entry.get("environment"))
                for item in dependencies:
                    if isinstance(item, str):
                        referenced.setdefault(item, []).append(environment)
    chosen = [name for name in supported if name in referenced]
    if not chosen and supported and set(entries) == set(supported):
        chosen = [name for name, (_, entry) in supported.items() if not entry.get("profiles")]
    plans = []
    for name in chosen:
        match, entry = supported[name]
        kind, major, minor = match.groups()
        version = f"{major}.{minor}" if kind in MYSQL_SERVICES and minor is not None else major or ""
        plan = {"kind": kind, "name": name, "version": version}
        if kind != "redis":
            environment = _compose_environment(entry.get("environment"))
            database = "POSTGRES_DB" if kind == "postgres" else "MYSQL_DATABASE"
            user = "POSTGRES_USER" if kind == "postgres" else "MYSQL_USER"
            if kind == "mariadb":
                database = "MARIADB_DATABASE" if "MARIADB_DATABASE" in environment else database
                user = "MARIADB_USER" if "MARIADB_USER" in environment else user
            plan.update(database=_compose_account(environment, database), user=_compose_account(environment, user))
        plans.append(plan)
    return [replace(service, connection_url=_compose_connection(service, referenced.get(name, [])))
            for name, service in zip(chosen, parse_services(plans))]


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
        version_label = "version series" if service.kind in MYSQL_SERVICES else "major version"
        raise BuildError(f"The saved {service.kind} data uses a different {version_label} or account. Use its original settings.")
    return saved["password"]
