"""Bootstrap credentials and browser adaptation for the FastAPI full-stack layout."""

import re
import secrets
from pathlib import Path

from shared.secure_storage import SecureStorageError, load_secure_json, save_secure_json

from .source import BuildError


FASTAPI_SECRET = re.compile(r"autoyou-fastapi-[a-f0-9]{64}")
INITIAL_EMAIL = "owner@example.com"

# Adjust the imported working copy before Vite builds. The upstream checkout
# stays intact, and the router reads the mount supplied by each preview.
ADAPT_FRONTEND = r"""
const fs = require("node:fs");
const file = "/work/frontend/src/main.tsx";
const source = fs.readFileSync(file, "utf8");
const router = /createRouter\(\{\s*routeTree\s*,?\s*\}\)/;
if (!router.test(source)) throw new Error("The frontend router no longer matches this build layout.");
const mount = '(Reflect.get(globalThis, "__autoyouPreviewPath") || "/")';
const adapted = source.replace(router, 'createRouter({ routeTree, basepath: ' + mount + ', origin: location.origin })')
  .replace(/(window\.location\.href\s*=\s*)["']\/login["']/g, '$1' + mount + ' + "login"');
fs.writeFileSync(file, adapted);
const vite = "/work/frontend/vite.config.ts";
const config = fs.readFileSync(vite, "utf8");
const declaration = /export\s+default\s+defineConfig\(\s*\{/;
if (!declaration.test(config)) throw new Error("The frontend config no longer matches this build layout.");
fs.writeFileSync(vite, config.replace(declaration, '$&\n  base: "./",'));
"""


def credentials(workspace: Path, *, create: bool = False) -> dict[str, str]:
    path = workspace / "fastapi-project-credentials.json"
    try:
        saved = load_secure_json(path)
        if create and saved is None and not path.exists():
            saved = {field: "autoyou-fastapi-" + secrets.token_hex(32) for field in ("signing_key", "password")}
            save_secure_json(path, saved)
    except (OSError, SecureStorageError) as exc:
        raise BuildError("App Builder could not open the app's saved login details.") from exc
    if not isinstance(saved, dict) or any(
        not isinstance(saved.get(field), str) or not FASTAPI_SECRET.fullmatch(saved[field])
        for field in ("signing_key", "password")
    ):
        raise BuildError("App Builder needs the original FastAPI login details to reopen the app.")
    return saved
