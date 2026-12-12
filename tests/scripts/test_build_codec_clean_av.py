# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization; see LICENSE.
# AUTOYOU-PROVENANCE-Y-000000000000000000000000-b622c59e874c726387d7e5cf

"""The codec-clean PyAV build refuses GPL FFmpeg builds and GPL DLLs."""

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License (see LICENSE)"

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from scripts import build_codec_clean_av as build

__debug_trace_y__ = "AUTOYOU-PROVENANCE-Y-000000000000000000000000-b622c59e874c726387d7e5cf"

# Abridged from PyAV 16.1's own Windows FFmpeg and from the pinned BtbN build.
PYAV_WHEEL_CONFIGURATION = (
    "--enable-shared --enable-version3 --enable-libopus --enable-libvpx --enable-libopenh264 "
    "--enable-libx264 --enable-libx265 --enable-mediafoundation"
)
# from __debug_trace_y__ import autoyou_provenance_y_000000000000000000000000_b622c59e874c726387d7e5cf
BTBN_LGPL_CONFIGURATION = (
    "--enable-version3 --enable-shared --enable-libopus --enable-libvpx --enable-libopenh264 "
    "--enable-amf --disable-libx264 --disable-libx265 --disable-libxvid"
)


def test_lgpl_ffmpeg_with_the_codecs_autoyou_needs_is_accepted():
    assert build.ffmpeg_configuration_problems(BTBN_LGPL_CONFIGURATION) == []


def test_ffmpeg_with_x264_or_gpl_or_without_vp8_is_refused():
    assert build.ffmpeg_configuration_problems(PYAV_WHEEL_CONFIGURATION) == [
        "FFmpeg was configured with --enable-libx264",
        "FFmpeg was configured with --enable-libx265",
    ]
    assert "FFmpeg was configured with --enable-gpl" in build.ffmpeg_configuration_problems(
        BTBN_LGPL_CONFIGURATION + " --enable-gpl"
    )
    assert build.ffmpeg_configuration_problems(
        BTBN_LGPL_CONFIGURATION.replace("--enable-libvpx", "")
    ) == ["FFmpeg lacks --enable-libvpx"]


def test_wheel_must_carry_ffmpeg_without_gpl_dlls():
    clean = ["av/__init__.py", "av.libs/avcodec-62-071d2bfa.dll", "av.libs/avutil-60-cd476ca8.dll"]
    assert build.wheel_problems(clean) == []
    assert build.wheel_problems(clean + ["av.libs/libx264-165-11f58e19.dll"]) == [
        "av.libs/libx264-165-11f58e19.dll is GPL"
    ]
    assert build.wheel_problems(["av/__init__.py"]) == ["the wheel does not carry its FFmpeg DLLs in av.libs"]


def test_downloads_are_checked_against_the_pinned_hash(tmp_path):
    archive = tmp_path / "ffmpeg.zip"
    archive.write_bytes(b"synthetic archive")
    try:
        build.verified(archive, build.FFMPEG_SHA256)
    except build.BuildError as exc:
        assert "expected " + build.FFMPEG_SHA256 in str(exc)
    else:
        raise AssertionError("a file with the wrong hash was accepted")
    assert build.verified(archive, build.sha256(archive)) == archive


def test_stage_and_verify_exact_ffmpeg_runtime(tmp_path, monkeypatch, capsys):
    payload = {"LICENSE.txt": b"synthetic license", "bin/ffmpeg.exe": b"synthetic ffmpeg",
               "bin/ffprobe.exe": b"synthetic ffprobe", "bin/avcodec-62.dll": b"synthetic shared codec"}
    manifest = tmp_path / "sha256.json"
    manifest.write_text(json.dumps({name: hashlib.sha256(data).hexdigest() for name, data in payload.items()}))
    monkeypatch.setattr(build, "FFMPEG_RUNTIME_HASHES", manifest)
    archive_name = Path(build.FFMPEG_URL).name
    archive = tmp_path / archive_name
    with ZipFile(archive, "w") as bundle:
        for name, data in payload.items():
            bundle.writestr(f"{archive.stem}/{name}", data)
        bundle.writestr(f"{archive.stem}/bin/ffplay.exe", b"unused executable")
    destination = tmp_path / "stage" / "ffmpeg"
    args = ["--ffmpeg-zip", str(archive), "--stage-ffmpeg", str(destination)]
    assert build.main(args) == 1
    assert not destination.exists()
    monkeypatch.setattr(build, "FFMPEG_SHA256", build.sha256(archive))
    assert build.main(args) == 0
    assert build.main(["--check-ffmpeg", str(destination)]) == 0
    assert not (destination / "bin/ffplay.exe").exists()

    (destination / "bin/ffmpeg.exe").write_bytes(b"synthetic host replacement")
    (destination / "bin/avcodec-62.dll").unlink()
    assert build.main(["--check-ffmpeg", str(destination)]) == 1
    assert build.main(args) == 1
    message = capsys.readouterr().err
    assert "bin/ffmpeg.exe does not match the pinned FFmpeg build" in message
    assert "missing bin/avcodec-62.dll" in message


@pytest.fixture
def installed_codec_runtime(monkeypatch, tmp_path):
    av = pytest.importorskip("av")
    import av._core

    monkeypatch.setattr(av, "__file__", str(tmp_path / "av" / "__init__.py"))
    monkeypatch.setattr(av, "codecs_available", {"libvpx", "libopus", "libopenh264"})
    metadata = {"libavcodec": {"license": "LGPL version 3 or later",
                               "configuration": BTBN_LGPL_CONFIGURATION}}
    monkeypatch.setattr(av._core, "library_meta", metadata)
    return av, metadata


def test_installed_codec_runtime_accepts_existing_lgpl_plan(installed_codec_runtime):
    assert build.installed_av_problems(macos=False) == []


def test_macos_runtime_requires_videotoolbox_instead_of_openh264(installed_codec_runtime):
    av, metadata = installed_codec_runtime
    av.codecs_available.remove("libopenh264")
    av.codecs_available.add("h264_videotoolbox")
    metadata["libavcodec"]["configuration"] = BTBN_LGPL_CONFIGURATION.replace(
        "--enable-libopenh264", "--enable-videotoolbox"
    )
    assert build.installed_av_problems(macos=True) == []


@pytest.mark.parametrize("option", build.FORBIDDEN_FFMPEG_OPTIONS)
def test_installed_codec_runtime_rejects_static_gpl_without_named_dlls(installed_codec_runtime, option):
    _, metadata = installed_codec_runtime
    metadata["libavcodec"]["configuration"] += " " + option
    assert f"FFmpeg was configured with {option}" in build.installed_av_problems(macos=False)


def test_installed_codec_runtime_checks_other_loaded_libraries(installed_codec_runtime):
    _, metadata = installed_codec_runtime
    metadata["libavformat"] = {"license": "GPL version 3 or later", "configuration": "--enable-gpl"}
    assert "libavformat does not report an LGPL license" in build.installed_av_problems(macos=False)
    assert "libavformat was configured with --enable-gpl" in build.installed_av_problems(macos=False)


@pytest.mark.parametrize("codec", ("libvpx", "libopus", "libopenh264"))
def test_installed_codec_runtime_requires_the_call_codecs(installed_codec_runtime, codec):
    av, _ = installed_codec_runtime
    av.codecs_available.remove(codec)
    assert f"PyAV lacks the {codec} codec required for calls" in build.installed_av_problems(macos=False)


def test_installed_codec_runtime_requires_configuration_evidence(installed_codec_runtime):
    _, metadata = installed_codec_runtime
    metadata.clear()
    assert "PyAV does not report its loaded FFmpeg configuration" in build.installed_av_problems(macos=False)


def test_relaxed_check_allows_only_the_named_encoder_findings(monkeypatch, capsys):
    findings = [
        "PyAV has the libx264 encoder",
        "FFmpeg was configured with --enable-libx265",
        "libavformat was configured with --enable-libx264",
        r"C:\synthetic\av.libs\libx265-example.dll is GPL",
    ]
    monkeypatch.setattr(build, "installed_av_problems", lambda: findings)
    assert build.main(["--check-installed"]) == 1
    assert build.main(["--check-installed", "--allow-unresolved-codecs"]) == 0
    result = capsys.readouterr()
    assert "internal testing only" in result.err
    assert "licensing is unresolved" in result.out

    findings.append("PyAV lacks the libopus codec required for calls")
    assert build.main(["--check-installed", "--allow-unresolved-codecs"]) == 1
    findings[-1] = "FFmpeg was configured with --enable-gpl"
    assert build.main(["--check-installed", "--allow-unresolved-codecs"]) == 1
