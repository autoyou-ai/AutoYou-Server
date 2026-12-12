"""Make bounded source repairs in the build copy of an imported project."""

from __future__ import annotations

import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .source import BuildError, is_runtime_entry, relative_parts


MAX_EDITS = 3
MAX_EDIT_FRAGMENT = 768
MAX_EDIT_FILE_BYTES = 256 * 1024
EDITABLE_SUFFIXES = {
    ".cjs", ".cs", ".csproj", ".css", ".go", ".html", ".java", ".js", ".json", ".jsx",
    ".mjs", ".php", ".py", ".rs", ".svelte", ".toml", ".ts", ".tsx", ".vue", ".xml", ".yaml", ".yml",
}
EDITS_FORMAT = {
    "type": "array", "maxItems": MAX_EDITS,
    "items": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "minLength": 1, "maxLength": 512},
            "before": {"type": "string", "minLength": 1, "maxLength": MAX_EDIT_FRAGMENT},
            "after": {"type": "string", "maxLength": MAX_EDIT_FRAGMENT},
        },
        "required": ["path", "before", "after"], "additionalProperties": False,
    },
}
TRACE_SOURCE = re.compile(
    r'File "(?P<python>/work/[^"\r\n]+)", line (?P<python_line>[1-9]\d{0,6})'
    r"|(?<![\w./\\-])(?P<path>(?:file://)?(?:/work/|\./)?[A-Za-z0-9_][A-Za-z0-9_./-]*)"
    r"[:(](?P<line>[1-9]\d{0,6})(?=[:),\s]|$)"
)


@dataclass(frozen=True)
class ProjectEdit:
    path: str
    before: str
    after: str


def _edit_path(path: str) -> tuple[str, ...]:
    try:
        parts = relative_parts(path)
    except UnicodeError as exc:
        raise BuildError("Use a UTF-8 project path for a source edit.") from exc
    filename = parts[-1].casefold()
    if (any(part.startswith(".") or not is_runtime_entry(part) for part in parts)
            or (PurePosixPath(filename).suffix not in EDITABLE_SUFFIXES
                and not re.fullmatch(r"go\.mod|requirements(?:[-_.][a-z0-9_-]+)?\.txt", filename))):
        raise BuildError("Source edits need an existing project source file or build manifest.")
    return parts


def parse_edits(value: object) -> list[ProjectEdit]:
    if not isinstance(value, list) or len(value) > MAX_EDITS:
        raise BuildError(f"Use up to {MAX_EDITS} source edits.")
    edits = []
    for edit in value:
        if (not isinstance(edit, dict) or set(edit) != {"path", "before", "after"}
                or any(not isinstance(part, str) or "\x00" in part for part in edit.values())
                or not edit["before"] or edit["before"] == edit["after"]):
            raise BuildError("Each source edit needs a path and distinct before and after text.")
        _edit_path(edit["path"])
        try:
            if any(len(edit[field].encode("utf-8")) > MAX_EDIT_FRAGMENT for field in ("before", "after")):
                raise BuildError("Keep the before and after text in each source edit short.")
        except UnicodeError as exc:
            raise BuildError("Source edits must contain valid UTF-8 text.") from exc
        edits.append(ProjectEdit(**edit))
    return edits


def _project_text(source: Path, relative: str) -> str:
    path = source
    try:
        for part in _edit_path(relative):
            path /= part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise BuildError("Source edits cannot follow links or junctions.")
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_EDIT_FILE_BYTES:
            raise BuildError("Source edits need a regular file within the size limit.")
        root, resolved = source.resolve(), path.resolve()
        if not resolved.is_relative_to(root) or resolved.relative_to(root).as_posix() != relative:
            raise BuildError("Source edits must match the project's file path exactly.")
        with path.open("rb") as stream:
            contents = stream.read(MAX_EDIT_FILE_BYTES + 1)
        if len(contents) > MAX_EDIT_FILE_BYTES or b"\x00" in contents:
            raise BuildError("Source edits need a UTF-8 text file within the size limit.")
        return contents.decode("utf-8")
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise BuildError(f"Could not read the editable project file {relative}.") from exc


def _validate_python_imports(relative: str, before: str, after: str) -> None:
    import builtins
    from symtable import symtable

    try:
        original = symtable(before.removeprefix("\ufeff"), relative, "exec")
        revised = symtable(after.removeprefix("\ufeff"), relative, "exec")
    except (SyntaxError, RecursionError):
        return
    removed = {symbol.get_name() for symbol in original.get_symbols() if symbol.is_imported()}
    removed.difference_update(symbol.get_name() for symbol in revised.get_symbols()
                              if symbol.is_imported() or symbol.is_assigned())
    removed.difference_update(vars(builtins))
    scopes = [revised]
    while scopes and removed:
        scope = scopes.pop()
        for symbol in scope.get_symbols():
            if symbol.get_name() in removed and symbol.is_global() and symbol.is_referenced():
                raise BuildError(f"The edited file {relative} still uses {symbol.get_name()}. "
                                 "Keep a compatible import or definition for it.")
        scopes.extend(scope.get_children())


def edited_files(source: Path, edits: list[ProjectEdit] | None) -> dict[str, bytes]:
    originals: dict[str, str] = {}
    modified: dict[str, str] = {}
    for edit in edits or ():
        if edit.path not in originals:
            originals[edit.path] = _project_text(source, edit.path)
        text = modified.get(edit.path, originals[edit.path])
        before, after = edit.before, edit.after
        # Accept LF anchors for a snapshot using CRLF and preserve those endings.
        if "\r\n" in text and "\n" not in text.replace("\r\n", ""):
            before = before.replace("\r\n", "\n").replace("\n", "\r\n")
            after = after.replace("\r\n", "\n").replace("\n", "\r\n")
        position = text.find(before)
        if position < 0 or text.find(before, position + 1) >= 0:
            raise BuildError(f"Source edit text must occur exactly once in {edit.path}.")
        updated = text[:position] + after + text[position + len(before):]
        if len(updated.encode("utf-8")) > MAX_EDIT_FILE_BYTES:
            raise BuildError("The repaired source file would exceed the size limit.")
        modified[edit.path] = updated
    for relative, text in modified.items():
        if relative.lower().endswith(".py"):
            _validate_python_imports(relative, originals[relative], text)
    return {name: contents.encode("utf-8") for name, contents in modified.items()}


def repair_context(source: Path, error: str, edits: list[ProjectEdit] | None,
                   workdirs: tuple[str, ...]) -> list[dict[str, str | int]]:
    """Read small excerpts of project files named by the build error."""
    effective = edited_files(source, edits)
    excerpts = {}
    for match in reversed(list(TRACE_SOURCE.finditer(error[-2400:]))[-8:]):
        name = (match["python"] or match["path"]).removeprefix("file://")
        line = int(match["python_line"] or match["line"])
        if name.startswith("/work/"):
            candidates = [name[len("/work/"):]]
        else:
            name = name.removeprefix("./")
            candidates = list(dict.fromkeys(f"{folder}/{name}" if folder != "." else name
                                             for folder in (".", *workdirs)))
        files = {}
        for relative in candidates:
            try:
                files[relative] = (effective[relative].decode("utf-8") if relative in effective
                                   else _project_text(source, relative))
            except BuildError:
                continue
        if len(files) != 1:
            continue
        relative, contents = next(iter(files.items()))
        lines = contents.splitlines(keepends=True)
        if relative in excerpts or line > len(lines):
            continue
        limit = MAX_EDIT_FRAGMENT
        context = contents if len(contents) <= limit else "".join(lines[max(0, line - 3):line + 2])
        excerpts[relative] = {"path": relative, "line": line,
                              "text": context if len(context) <= limit else lines[line - 1][:limit]}
        if len(excerpts) == 2:
            break
    return list(excerpts.values())
