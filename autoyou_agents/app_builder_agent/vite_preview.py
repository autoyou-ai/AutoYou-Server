"""Attach supported browser-history routers to the private preview in Vite builds."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Sequence
from pathlib import Path

from .source import BuildError, relative_parts


ROUTER_MINIMUMS = {"react-router-dom": 6, "react-router": 7, "vue-router": 4}
VITE_ROUTER_CONFIG = r'''
// @ts-nocheck
import { loadConfigFromFile, mergeConfig } from "vite";

const settings = AUTOYOU_ROUTER_SETTINGS;

function previewRouters() {
  const modules = new Map();
  return {
    name: "autoyou-preview-routers",
    enforce: "pre",
    async resolveId(name, importer, options) {
      if (!settings.routers.includes(name) || options?.ssr || !importer?.startsWith("/work/")
          || /\/(?:node_modules|\.yarn)\//.test(importer)) return null;
      const original = await this.resolve(name, importer, { ...options, skipSelf: true });
      if (!original || original.external) return null;
      const vue = name === "vue-router";
      const react = vue ? null : await this.resolve("react", importer, { skipSelf: true });
      if (!vue && (!react || react.external)) return null;
      const id = "\0autoyou-preview-router:" + JSON.stringify([original.id, react?.id]);
      modules.set(id, { path: original.id, react: react?.id });
      return id;
    },
    load(id) {
      const router = modules.get(id);
      if (!router) return null;
      const upstream = JSON.stringify(router.path);
      const exports = `export * from ${upstream};\n`;
      if (!router.react) {
        return exports + `
          import { createWebHistory as createHistory } from ${upstream};
          export function createWebHistory(base) {
            return createHistory(globalThis.__autoyouPreviewPath || base);
          }
        `;
      }
      return exports + `
        import { BrowserRouter as OriginalRouter, createBrowserRouter as createRouter } from ${upstream};
        import { createElement } from ${JSON.stringify(router.react)};
        function previewOptions(options) {
          const base = globalThis.__autoyouPreviewPath;
          const target = options?.window;
          return base && (!target || target === globalThis) ? { ...options, basename: base } : options;
        }
        export function BrowserRouter(props) {
          return createElement(OriginalRouter, previewOptions(props));
        }
        export function createBrowserRouter(routes, options) {
          return createRouter(routes, previewOptions(options));
        }
      `;
    },
  };
}

export default async (env) => {
  const original = await loadConfigFromFile(
    env, settings.file || undefined, settings.root, undefined, undefined, settings.loader || undefined,
  );
  return mergeConfig(original?.config || {}, { plugins: [previewRouters()] });
};
'''


def vite_build_options(script: object, extra: Sequence[str] = ()) -> tuple[str, dict[str, str]] | None:
    if not isinstance(script, str):
        return None
    # Package managers append arguments to the final command in the script.
    command = re.search(r"(?:^|&&)[ \t]*vite[ \t]+build(?=$|[ \t])([^&|;<>`$#\r\n]*)$", script)
    if not command:
        return None
    try:
        arguments = [*shlex.split(command[1]), *extra]
    except ValueError:
        return None
    if any(arg.partition("=")[0] in {"--", "--ssr", "--watch", "-w"} for arg in arguments):
        return None
    root = arguments[0] if arguments and not arguments[0].startswith("-") else ""
    overrides = {}
    for argument, following in zip(arguments, [*arguments[1:], ""]):
        flag, equals, value = argument.partition("=")
        if flag in {"--config", "-c", "--outDir", "--base", "--configLoader"}:
            overrides["--config" if flag == "-c" else flag] = value if equals else following
    return root, overrides


def _at_least(version: object, minimum: int) -> bool:
    match = re.match(r"^[~^]?v?(\d{1,3})(?:\.|$)", version) if isinstance(version, str) else None
    return bool(match and int(match[1]) >= minimum)


def vite_router_config(project: Path, argv: list[str], manager: str, manifest: bytes | None) -> str | None:
    if argv[:2] != [manager, "run"] or len(argv) < 3:
        return None
    try:
        if manifest is None:
            with (project / "package.json").open("rb") as stream:
                manifest = stream.read(128 * 1024 + 1)
        if len(manifest) > 128 * 1024:
            return None
        package = json.loads(manifest)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(package, dict) or not isinstance(scripts := package.get("scripts"), dict):
        return None
    dependencies = {name: version for field in ("devDependencies", "dependencies")
                    if isinstance(package.get(field), dict) for name, version in package[field].items()}
    routers = [name for name, minimum in ROUTER_MINIMUMS.items() if _at_least(dependencies.get(name), minimum)]
    if not routers or not _at_least(dependencies.get("vite"), 5):
        return None
    start = 4 if manager == "npm" and argv[3:4] == ["--"] else 3
    options = vite_build_options(scripts.get(argv[2]), argv[start:])
    if options is None:
        return None
    root, overrides = options
    file = overrides.get("--config")
    try:
        if root not in ("", ".", "./"):
            relative_parts(root.removeprefix("./").removesuffix("/"))
        if file is not None:
            relative_parts(file.removeprefix("./"))
    except BuildError:
        return None
    settings = {"routers": routers, "root": root or ".", "file": file, "loader": overrides.get("--configLoader")}
    return VITE_ROUTER_CONFIG.replace("AUTOYOU_ROUTER_SETTINGS", json.dumps(settings))
