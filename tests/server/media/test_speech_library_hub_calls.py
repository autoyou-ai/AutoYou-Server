"""The speech library's Hugging Face downloads must match the installed hub's API.

huggingface_hub 1.x dropped `resume_download` (downloads resume on their own), and
a flag it no longer accepts fails every STT model download with a TypeError.
"""

from __future__ import annotations

import inspect

import pytest

from tests.support.paths import ensure_repo_on_path

ensure_repo_on_path()

huggingface_hub = pytest.importorskip("huggingface_hub")

from shared import admin_speech_library  # noqa: E402


def test_stt_download_passes_only_arguments_the_installed_hub_accepts(monkeypatch, tmp_path):
    real = inspect.signature(huggingface_hub.snapshot_download)
    calls = []

    def strict_snapshot_download(*args, **kwargs):
        real.bind(*args, **kwargs)  # TypeError on an argument the installed hub rejects
        calls.append(kwargs)
        return str(tmp_path / "snapshot")

    monkeypatch.setattr(admin_speech_library, "snapshot_download", strict_snapshot_download)
    service = admin_speech_library.SpeechModelLibraryService()
    monkeypatch.setattr(service, "uses_faster_whisper", lambda: True)
    monkeypatch.setattr(service, "cache_dir", lambda: str(tmp_path / "hub"))
    job = admin_speech_library.SpeechDownloadJob(
        job_id="synthetic-job", model_name="small", repo_id="synthetic/whisper-small", title="small"
    )
    service._jobs[job.job_id] = job

    service._download_worker(job_id=job.job_id)

    assert len(calls) == 1
    finished = service.get_job(job.job_id)
    assert finished["status"] == "completed", finished["error"]
    assert finished["local_path"] == str(tmp_path / "snapshot")
