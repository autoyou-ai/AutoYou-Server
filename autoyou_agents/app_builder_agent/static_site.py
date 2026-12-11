"""Resolve read-only web files inside an imported project snapshot."""

import stat
from pathlib import Path, PurePosixPath

from .source import BuildError, is_runtime_entry, relative_parts


MAX_PREVIEW_BYTES = 24 * 1024 * 1024


def static_directory(workspace: Path, relative: str) -> Path:
    parts = () if relative == "." else relative_parts(relative)
    try:
        source = (workspace / "source").resolve(strict=True)
        published = source.joinpath(*parts).resolve(strict=True)
        if (source != workspace.resolve(strict=True) / "source"
                or not published.is_relative_to(source) or not published.is_dir()):
            raise BuildError("The static site directory is outside its saved project.")
        if not all(is_runtime_entry(name) for name in (*parts, *published.relative_to(source).parts)):
            raise BuildError("The static site directory is unavailable.")
    except (OSError, RuntimeError) as exc:
        raise BuildError("The static site directory is unavailable.") from exc
    return published


def served_file(root: Path, path: str, *, allow_index_fallback: bool = False) -> tuple[Path, bool] | None:
    """Return the file and whether a directory URL needs its trailing slash."""
    name = path.removesuffix("/")
    parts = relative_parts(name) if name else ()
    if not all(is_runtime_entry(part) for part in parts):
        return None
    requested = root.joinpath(*parts)
    try:
        selected = requested.resolve(strict=True)
    except FileNotFoundError:
        if not allow_index_fallback or not parts or PurePosixPath(name).suffix:
            return None
        selected = root / "index.html"
    if not selected.is_relative_to(root):
        return None
    redirect = False
    try:
        if selected.is_dir():
            redirect = bool(path and not path.endswith("/"))
            selected = selected / "index.html"
        resolved = selected.resolve(strict=True)
        if (resolved.is_relative_to(root) and all(is_runtime_entry(part) for part in resolved.relative_to(root).parts)
                and stat.S_ISREG(resolved.stat().st_mode)):
            return resolved, redirect
    except FileNotFoundError:
        pass
    return None


def verify_static_site(directory: Path, health_path: str) -> bool:
    entry = served_file(directory, "")
    if entry is None or not 0 < entry[0].stat().st_size <= MAX_PREVIEW_BYTES:
        return False
    with entry[0].open("rb") as document:
        if not document.read(1):
            return False
    if health_path == "/":
        return True
    health = served_file(directory, health_path.removeprefix("/"))
    if health is None:
        return False
    with health[0].open("rb"):
        return True
