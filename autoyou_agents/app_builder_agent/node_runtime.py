"""Select stable Node releases for npm engine constraints."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable, Set
from typing import NamedTuple

import aiohttp

from .public_https import DownloadError, open_public_https


NodeVersion = tuple[int, int, int]
_NUMBER = r"(?:0|[1-9][0-9]{0,5})"
_PART = rf"(?:{_NUMBER}|[xX*])"
_IDENTIFIERS = r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*"
_COMPARATOR = re.compile(
    rf"(<=|>=|~>|[=<>^~])?v?({_PART}(?:\.{_PART}){{0,2}})"
    rf"(?:-({_IDENTIFIERS}))?(?:\+({_IDENTIFIERS}))?"
)
_RELEASE = re.compile(rf"v?({_NUMBER})\.({_NUMBER})\.({_NUMBER})")
NODE_IMAGE_PIN = re.compile(rf"{_NUMBER}(?:\.{_NUMBER}){{1,2}}")
_RELEASE_INDEX = "https://nodejs.org/dist/index.json"
_MAX_INDEX_BYTES = 1024 * 1024
_NPM_ENGINE_ERROR = re.compile(r"^npm[ \t]+(?:error|ERR!)[ \t]+code[ \t]+EBADENGINE[ \t]*\r?$", re.I | re.M)
_NPM_ENGINE_FIELDS = re.compile(
    r"^npm[ \t]+(?:error|ERR!)(?:[ \t]+notsup)?[ \t]+(Required|Actual):[ \t]*(\{[^\r\n]{0,512}\})[ \t]*\r?$",
    re.I | re.M,
)


class NodeRange(NamedTuple):
    start: NodeVersion
    stop: NodeVersion | None = None

    def contains(self, version: NodeVersion) -> bool:
        return self.start <= version and (self.stop is None or version < self.stop)


_ALL = NodeRange((0, 0, 0))
_EMPTY = NodeRange(_ALL.start, _ALL.start)


def _bump(version: NodeVersion, index: int) -> NodeVersion:
    major, minor, patch = version
    if index == 0:
        return major + 1, 0, 0
    if index == 1:
        return major, minor + 1, 0
    return major, minor, patch + 1


def _intersection(left: NodeRange, right: NodeRange) -> NodeRange:
    stop = left.stop
    if stop is None or (right.stop is not None and right.stop < stop):
        stop = right.stop
    return NodeRange(max(left.start, right.start), stop)


def _comparator_range(token: str) -> NodeRange | None:
    match = _COMPARATOR.fullmatch(token)
    if not match:
        return None
    operator, value, prerelease, metadata = match.groups()
    parts = value.split(".")
    precision = next((index for index, part in enumerate(parts) if part in {"x", "X", "*"}), len(parts))
    if any(part not in {"x", "X", "*"} for part in parts[precision:]) or (
        precision != 3 and (prerelease or metadata)
    ):
        return None
    if not precision:
        return _EMPTY if operator in {"<", ">"} else _ALL
    numbers = [int(part) for part in parts[:precision]]
    major, minor, patch = (numbers + [0, 0])[:3]
    version = (major, minor, patch)
    upper = _bump(version, precision - 1)
    if operator in ("~", "~>"):
        return NodeRange(version, _bump(version, min(precision - 1, 1)))
    if operator == "^":
        index = next((index for index, number in enumerate(numbers) if number), precision - 1)
        return NodeRange(version, _bump(version, index))
    if operator in ("<", "<="):
        return NodeRange(_ALL.start, version if operator == "<" or prerelease else upper)
    if operator in (">", ">="):
        return NodeRange(upper if operator == ">" and not prerelease else version)
    return _EMPTY if prerelease else NodeRange(version, upper)


def _parse_ranges(requirement: str) -> tuple[NodeRange, ...] | None:
    if len(requirement) > 300:
        return None
    ranges = []
    for alternative in requirement.split("||"):
        tokens = re.sub(r"(<=|>=|~>|[=<>^~])\s+(?=[v0-9xX*])", r"\1", alternative).split()
        if len(tokens) == 3 and tokens[1] == "-":
            tokens = [">=" + tokens[0], "<=" + tokens[2]]
        interval = _ALL
        for token in tokens:
            comparator = _comparator_range(token)
            if comparator is None:
                return None
            interval = _intersection(interval, comparator)
        if interval.contains(interval.start):
            ranges.append(interval)
    return tuple(ranges)


def node_ranges(
    requirements: Iterable[str], *, within: tuple[NodeRange, ...] | None = None,
) -> tuple[NodeRange, ...] | None:
    """Intersect declared npm ranges and any previously resolved constraints."""
    ranges = within
    for requirement in requirements:
        allowed = _parse_ranges(requirement)
        if allowed is None:
            continue
        if ranges is None:
            ranges = allowed
        else:
            ranges = tuple(overlap for left in ranges for right in allowed
                           if (overlap := _intersection(left, right)).contains(overlap.start))
    return ranges


def npm_node_mismatch(output: str) -> tuple[str, NodeVersion] | None:
    """Read the Node requirement and installed release from a fatal npm engine error."""
    error = _NPM_ENGINE_ERROR.search(output)
    if not error:
        return None
    fields = _NPM_ENGINE_FIELDS.findall(output, error.end(), error.end() + 4096)
    if len(fields) != 2:
        return None
    try:
        report = {label.lower(): json.loads(value) for label, value in fields}
    except (ValueError, RecursionError):
        return None
    required, actual = report.get("required"), report.get("actual")
    if not isinstance(required, dict) or not isinstance(actual, dict):
        return None
    requirement, installed = required.get("node"), actual.get("node")
    ranges = _parse_ranges(requirement) if isinstance(requirement, str) else None
    release = _RELEASE.fullmatch(installed) if isinstance(installed, str) else None
    if not ranges or not release:
        return None
    major, minor, patch = map(int, release.groups())
    version = (major, minor, patch)
    return None if any(window.contains(version) for window in ranges) else (requirement, version)


def allows_node_pin(pin: str, ranges: tuple[NodeRange, ...] | None) -> bool:
    if ranges is None:
        return True
    return any((overlap := _intersection(window, version)).contains(overlap.start)
               for window in ranges for version in _parse_ranges(pin) or ())


def planned_node_version(ranges: tuple[NodeRange, ...], supported: Set[str]) -> str:
    for major in sorted(supported, key=int):
        number = int(major)
        series = NodeRange((number, 0, 0), (number + 1, 0, 0))
        matches = {overlap for window in ranges if (overlap := _intersection(window, series)).contains(overlap.start)}
        if len(matches) == 1:
            match, = matches
            if match.stop == _bump(match.start, 2):
                return ".".join(map(str, match.start))
        if matches:
            return major
    return ""


def allows_floating_major(major: str, ranges: tuple[NodeRange, ...]) -> bool:
    next_major = (int(major) + 1, 0, 0)
    return any(window.start < next_major and (window.stop is None or window.stop >= next_major) for window in ranges)


async def published_node_version(ranges: tuple[NodeRange, ...], supported: Set[str]) -> str:
    """Look up a release for a range whose ceiling excludes a floating major tag."""
    payload = bytearray()
    try:
        async with asyncio.timeout(10), open_public_https(max_bytes=_MAX_INDEX_BYTES, seconds=10) as get:
            async with get(_RELEASE_INDEX) as response:
                if response.status != 200 or (response.content_length or 0) > _MAX_INDEX_BYTES:
                    return ""
                async for chunk in response.chunks(32 * 1024):
                    if len(payload) + len(chunk) > _MAX_INDEX_BYTES:
                        return ""
                    payload.extend(chunk)
        releases = json.loads(payload)
    except (DownloadError, aiohttp.ClientError, TimeoutError, ValueError, RecursionError):
        return ""
    if not isinstance(releases, list):
        return ""
    candidates = {}
    for release in releases:
        raw = release.get("version") if isinstance(release, dict) else None
        match = _RELEASE.fullmatch(raw) if isinstance(raw, str) else None
        if match and match[1] in supported:
            major, minor, patch = map(int, match.groups())
            version = (major, minor, patch)
            if any(window.contains(version) for window in ranges):
                candidates[major] = max(candidates.get(major, version), version)
    if not candidates:
        return ""
    return ".".join(map(str, candidates[min(candidates)]))
