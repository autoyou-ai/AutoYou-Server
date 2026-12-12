#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization; see LICENSE.
# AUTOYOU-PROVENANCE-N-6d656e7473206f6e6c792077-c7af28a2d674da13684ef69e

"""Build a Windows PyAV wheel and stage FFmpeg without x264 and x265.

PyAV's Windows wheels link FFmpeg against x264 and x265 (GPL-2.0), which a
Microsoft Store package cannot redistribute without commercial licenses, and
deleting those DLLs breaks ``import av`` because ``avcodec`` imports them. This
builds the same PyAV release against BtbN's LGPL FFmpeg shared build
(``--enable-version3``, ``--disable-libx264 --disable-libx265``), which still
has libvpx (aiortc's VP8), libopus, OpenH264 and Media Foundation, and vendors
its DLLs into the wheel with delvewheel the way PyAV's own wheels are made.
AutoYou then encodes H.264 with ``shared.h264_encoders``.

    python scripts/build_codec_clean_av.py --work-dir D:\\build\\codec-clean-av

Pass the printed wheel to ``servers/windows/build-backend.ps1 -AvWheel``. The
FFmpeg archive and PyAV source are checked against pinned SHA-256 values; keep
a copy of the archive (``--ffmpeg-zip``) because BtbN prunes old builds.
"""
from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License (see LICENSE)"

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

__debug_trace_n__ = "AUTOYOU-PROVENANCE-N-6d656e7473206f6e6c792077-c7af28a2d674da13684ef69e"

PYAV_VERSION = "16.1.0"
PYAV_SDIST_SHA256 = "a094b4fd87a3721dacf02794d3d2c82b8d712c85b9534437e82a8a978c175ffd"
FFMPEG_URL = (
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-12-11-12-45/"
    "ffmpeg-n8.1.4-18-g22b33bc196-win64-lgpl-shared-8.1.zip"
)
FFMPEG_SHA256 = "b1f3e1db6c559c6af2848ff727dbb719cf0a5b91a8b0c62e307ddf89851ef7c5"
BUILD_TOOLS = ("setuptools==84.2.1", "cython==3.3.0", "wheel==0.48.0", "delvewheel==1.13.1")
# AutoYou's calls need these in FFmpeg: aiortc's VP8 and Opus, and H.264
# encoders that are not x264.
REQUIRED_FFMPEG_OPTIONS = ("--enable-libvpx", "--enable-libopus", "--enable-libopenh264")
FORBIDDEN_FFMPEG_OPTIONS = ("--enable-gpl", "--enable-nonfree", "--enable-libx264", "--enable-libx265")
GPL_LIBRARY_NAMES = ("libx264", "libx265")
REPO_ROOT = Path(__file__).resolve().parents[1]
FFMPEG_RUNTIME_HASHES = REPO_ROOT / "docs" / "legal" / "licenses" / "windows-ffmpeg-runtime-sha256.json"


class BuildError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verified(path: Path, expected: str) -> Path:
    actual = sha256(path)
    if actual != expected:
        raise BuildError(f"{path} has sha256 {actual}, expected {expected}")
    return path


def download(url: str, destination: Path, expected: str) -> Path:
    if destination.is_file() and sha256(destination) == expected:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url}")
    with tempfile.TemporaryDirectory(prefix="download-", dir=destination.parent) as temp_dir:
        partial = Path(temp_dir) / destination.name
        with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as handle:
            shutil.copyfileobj(response, handle)
        verified(partial, expected)
        os.replace(partial, destination)
    return destination


def ffmpeg_archive(work_dir: Path, local_archive: Path | None) -> Path:
    if local_archive is not None:
        return verified(local_archive, FFMPEG_SHA256)
    archive_name = FFMPEG_URL.rsplit("/", 1)[1]
    try:
        return download(FFMPEG_URL, work_dir / "downloads" / archive_name, FFMPEG_SHA256)
    except urllib.error.HTTPError as exc:
        raise BuildError(f"Could not download {archive_name} (HTTP {exc.code}). "
                         "Pass the retained archive with --ffmpeg-zip.") from exc


def ffmpeg_configuration_problems(configuration: str, required: tuple[str, ...] = REQUIRED_FFMPEG_OPTIONS) -> list[str]:
    options = configuration.split()
    problems = [f"FFmpeg was configured with {option}" for option in FORBIDDEN_FFMPEG_OPTIONS if option in options]
    problems += [f"FFmpeg lacks {option}" for option in required if option not in options]
    return problems


def extract_ffmpeg(archive: Path, work_dir: Path) -> Path:
    target = work_dir / "ffmpeg"
    shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(target)
    roots = [path for path in target.iterdir() if (path / "include" / "libavcodec").is_dir()]
    if len(roots) != 1:
        raise BuildError(f"{archive} does not contain one FFmpeg tree with include/ and lib/")
    root = roots[0]
    configuration = subprocess.run(
        [str(root / "bin" / "ffmpeg.exe"), "-hide_banner", "-buildconf"],
        capture_output=True, text=True, check=True,
    ).stdout + subprocess.run(
        [str(root / "bin" / "ffmpeg.exe"), "-hide_banner", "-version"],
        capture_output=True, text=True, check=True,
    ).stdout
    problems = ffmpeg_configuration_problems(configuration)
    if problems:
        raise BuildError("; ".join(problems))
    return root


def ffmpeg_runtime_problems(root: Path, hashes: dict[str, str]) -> list[str]:
    files = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    problems = [f"{root}: unexpected file {name}" for name in sorted(files - hashes.keys())]
    for name, expected in hashes.items():
        if name not in files:
            problems.append(f"{root}: missing {name}")
        elif sha256(root / name) != expected:
            problems.append(f"{root}: {name} does not match the pinned FFmpeg build")
    return problems


def stage_ffmpeg(work_dir: Path, local_archive: Path | None, destination: Path) -> None:
    hashes = json.loads(FFMPEG_RUNTIME_HASHES.read_text(encoding="utf-8"))
    if destination.exists():
        problems = ffmpeg_runtime_problems(destination, hashes)
        if problems:
            raise BuildError("Existing FFmpeg payload is invalid. Stage into a clean build output.\n" + "\n".join(problems))
        return

    archive = ffmpeg_archive(work_dir, local_archive)
    archive_root = Path(FFMPEG_URL.rsplit("/", 1)[1]).stem
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ffmpeg-", dir=destination.parent) as temp_dir:
        staging = Path(temp_dir) / "runtime"
        (staging / "bin").mkdir(parents=True)
        with zipfile.ZipFile(archive) as bundle:
            for name in hashes:
                with bundle.open(f"{archive_root}/{name}") as source, (staging / name).open("wb") as target:
                    shutil.copyfileobj(source, target)
        problems = ffmpeg_runtime_problems(staging, hashes)
        if problems:
            raise BuildError("\n".join(problems))
        staging.rename(destination)


def wheel_problems(names: list[str]) -> list[str]:
    problems = [f"{name} is GPL" for name in names if any(lib in name.lower() for lib in GPL_LIBRARY_NAMES)]
    if not any(name.startswith("av.libs/avcodec-") for name in names):
        problems.append("the wheel does not carry its FFmpeg DLLs in av.libs")
    return problems


def run(command: list[str], **kwargs) -> None:
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)


def build(python: Path, work_dir: Path, ffmpeg_zip: Path | None, output_dir: Path) -> Path:
    archive = ffmpeg_archive(work_dir, ffmpeg_zip)
    ffmpeg = extract_ffmpeg(archive, work_dir)

    venv = work_dir / "build-venv"
    # from __debug_trace_n__ import autoyou_provenance_n_6d656e7473206f6e6c792077_c7af28a2d674da13684ef69e
    if not (venv / "Scripts" / "python.exe").is_file():
        run([str(python), "-m", "venv", str(venv)])
    venv_python = venv / "Scripts" / "python.exe"
    run([str(venv_python), "-m", "pip", "install", "--quiet", *BUILD_TOOLS])

    sources = work_dir / "src"
    sdist = sources / f"av-{PYAV_VERSION}.tar.gz"
    if not (sdist.is_file() and sha256(sdist) == PYAV_SDIST_SHA256):
        run([str(venv_python), "-m", "pip", "download", f"av=={PYAV_VERSION}",
             "--no-binary", "av", "--no-deps", "--dest", str(sources)])
    verified(sdist, PYAV_SDIST_SHA256)
    tree = sources / f"av-{PYAV_VERSION}"
    shutil.rmtree(tree, ignore_errors=True)
    with tarfile.open(sdist) as archive_file:
        archive_file.extractall(sources, filter="data")

    raw = work_dir / "raw-wheel"
    shutil.rmtree(raw, ignore_errors=True)
    run([str(venv_python), "setup.py", "-q", "bdist_wheel", f"--ffmpeg-dir={ffmpeg}", "-d", str(raw)], cwd=tree)
    built = sorted(raw.glob("av-*.whl"))
    if len(built) != 1:
        raise BuildError(f"expected one wheel in {raw}, found {built}")

    output_dir.mkdir(parents=True, exist_ok=True)
    run([str(venv_python), "-m", "delvewheel", "repair", "--add-path", str(ffmpeg / "bin"),
         "-w", str(output_dir), str(built[0])])
    wheel = output_dir / built[0].name
    with zipfile.ZipFile(wheel) as bundle:
        problems = wheel_problems(bundle.namelist())
    if problems:
        raise BuildError(f"{wheel}: " + "; ".join(problems))
    return wheel


def installed_av_problems(*, macos: bool = sys.platform == "darwin") -> list[str]:
    """Check the loaded FFmpeg libraries, codecs, and adjacent DLLs.

    DLL filenames alone miss statically linked GPL components. Inspect the
    configuration reported by the libraries PyAV actually loaded as well.
    """
    import av
    from av._core import library_meta

    required_codecs = ("libvpx", "libopus", "h264_videotoolbox" if macos else "libopenh264")
    required_options = (*REQUIRED_FFMPEG_OPTIONS[:2], "--enable-videotoolbox") if macos else REQUIRED_FFMPEG_OPTIONS
    problems = [f"PyAV has the {name} encoder" for name in GPL_LIBRARY_NAMES if name in av.codecs_available]
    codec_meta = library_meta.get("libavcodec", {})
    configuration = codec_meta.get("configuration")
    if not isinstance(configuration, str) or not configuration.strip():
        problems.append("PyAV does not report its loaded FFmpeg configuration")
    else:
        problems.extend(ffmpeg_configuration_problems(configuration, required_options))
    for name, metadata in library_meta.items():
        license_text = metadata.get("license", "")
        if not isinstance(license_text, str) or not license_text.startswith("LGPL version "):
            problems.append(f"{name} does not report an LGPL license")
        if name != "libavcodec":
            options = str(metadata.get("configuration", "")).split()
            problems.extend(f"{name} was configured with {option}" for option in FORBIDDEN_FFMPEG_OPTIONS
                            if option in options)
    for name in required_codecs:
        if name not in av.codecs_available:
            problems.append(f"PyAV lacks the {name} codec required for calls")
    package = Path(av.__file__).resolve().parent
    libs = package / ".dylibs" if macos else package.parent / "av.libs"
    if libs.is_dir():
        problems += [f"{path} is GPL" for path in libs.iterdir()
                     if any(lib in path.name.lower() for lib in GPL_LIBRARY_NAMES)]
    return problems


def is_unresolved_encoder_issue(problem: str) -> bool:
    """Recognize only the x264/x265 findings allowed for local testing."""
    if problem in {f"PyAV has the {name} encoder" for name in GPL_LIBRARY_NAMES}:
        return True
    if re.fullmatch(r"(?:FFmpeg|lib[a-z0-9_]+) was configured with --enable-libx(?:264|265)", problem):
        return True
    return bool(re.search(r"(?:^|[\\/])libx(?:264|265)-[^\\/]+\.dll is GPL$", problem))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work-dir", type=Path, default=REPO_ROOT / "build" / "codec-clean-av")
    parser.add_argument("--ffmpeg-zip", type=Path, help="local copy of the pinned BtbN archive")
    parser.add_argument("--python", type=Path, default=Path(sys.executable),
                        help="Python 3.11 or newer to build with (the wheel is abi3)")
    parser.add_argument("--output-dir", type=Path, help="default: <work-dir>/dist")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-installed", action="store_true",
                      help="only check the PyAV installed for this interpreter, then exit")
    mode.add_argument("--stage-ffmpeg", type=Path, help="stage the pinned FFmpeg and FFprobe runtime here")
    mode.add_argument("--check-ffmpeg", type=Path, help="verify every file in a staged FFmpeg runtime")
    parser.add_argument("--allow-unresolved-codecs", action="store_true",
                        help="allow x264/x265 only for an internal, non-distribution build")
    args = parser.parse_args(argv)
    if args.allow_unresolved_codecs and not args.check_installed:
        parser.error("--allow-unresolved-codecs is only supported with --check-installed")
    if args.check_installed:
        problems = installed_av_problems()
        if args.allow_unresolved_codecs:
            unresolved = [problem for problem in problems if is_unresolved_encoder_issue(problem)]
            problems = [problem for problem in problems if not is_unresolved_encoder_issue(problem)]
            if unresolved:
                print("WARNING: x264/x265 licensing remains unresolved; this build is for internal testing only.",
                      file=sys.stderr)
                for problem in unresolved:
                    print(f"WARNING: {problem}", file=sys.stderr)
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        if not problems:
            if args.allow_unresolved_codecs and unresolved:
                print("PyAV passed codec availability checks for an internal test build; licensing is unresolved.")
            else:
                h264 = "VideoToolbox" if sys.platform == "darwin" else "OpenH264"
                print(f"PyAV uses LGPL FFmpeg with VP8, Opus, and {h264}; no x264 or x265.")
        return 1 if problems else 0
    if args.check_ffmpeg:
        hashes = json.loads(FFMPEG_RUNTIME_HASHES.read_text(encoding="utf-8"))
        problems = ffmpeg_runtime_problems(args.check_ffmpeg, hashes)
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        if not problems:
            print(f"Pinned FFmpeg runtime verified: {args.check_ffmpeg}")
        return 1 if problems else 0
    work_dir = args.work_dir.resolve()
    if args.stage_ffmpeg:
        try:
            destination = args.stage_ffmpeg.resolve()
            stage_ffmpeg(work_dir, args.ffmpeg_zip, destination)
        except (BuildError, KeyError, OSError, zipfile.BadZipFile) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"Pinned FFmpeg runtime staged: {destination}")
        return 0
    if os.name != "nt":
        parser.error("this builds the Windows wheel; run it on Windows")
    try:
        wheel = build(args.python, work_dir, args.ffmpeg_zip, (args.output_dir or work_dir / "dist").resolve())
    except (BuildError, subprocess.CalledProcessError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Codec-clean PyAV wheel: {wheel}")
    print(f"sha256: {sha256(wheel)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
