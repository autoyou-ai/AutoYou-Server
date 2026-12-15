# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

import yaml

from tests.support.paths import REPO_ROOT


def test_default_compose_keeps_services_on_loopback_and_uses_named_volumes():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    named_volumes = set(compose["volumes"])
    autoyou = compose["services"]["autoyou"]
    assert any(value.startswith("AUTOYOU_SERVER_PASSWORD=${AUTOYOU_SERVER_PASSWORD:?")
               for value in autoyou["environment"])
    assert autoyou["build"]["args"]["AUTOYOU_SKIP_TUNNELMOLE_DOWNLOAD"] == "${AUTOYOU_SKIP_TUNNELMOLE_DOWNLOAD:-0}"
    assert "AUTOYOU_NO_DOWNLOAD_TUNNELMOLE=${AUTOYOU_NO_DOWNLOAD_TUNNELMOLE:-0}" in autoyou["environment"]

    for service in compose["services"].values():
        assert all(isinstance(port, str) and port.startswith("127.0.0.1:") for port in service.get("ports", []))
        assert all(volume.split(":", 1)[0] in named_volumes for volume in service.get("volumes", []))


def test_docker_full_profile_includes_emotivoice_and_persists_its_models():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    assert "COPY requirements.txt ./" in dockerfile
    assert "-r requirements/full.txt" in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "vendor/emotivoice/LICENSE" in dockerfile
    assert "vendor/emotivoice/frontend.py" in dockerfile
    assert "autoyou-data:/home/autoyou/.local/share/AutoYou" in compose["services"]["autoyou"]["volumes"]
    assert "mkdir -p /home/autoyou/.local/share/AutoYou" in dockerfile
    assert "chown -R autoyou:autoyou /home/autoyou /app" in dockerfile


def test_app_builder_overlay_has_a_private_preview_network_and_explicit_engine_socket():
    base = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    overlay = yaml.safe_load((REPO_ROOT / "docker-compose.app-builder.yml").read_text(encoding="utf-8"))
    assert len(overlay["services"]) == 1
    server = overlay["services"]["autoyou"]
    assert "OLLAMA_API_BASE" not in server["environment"]
    assert "group_add" not in base["services"]["autoyou"]
    assert all(isinstance(volume, str) for volume in base["services"]["autoyou"]["volumes"])
    socket = server["volumes"][0]
    assert socket["source"].startswith("${AUTOYOU_APP_BUILDER_ENGINE_SOCKET:?")
    assert socket["target"] == server["environment"]["AUTOYOU_APP_BUILDER_DOCKER_SOCKET"]
    assert socket["bind"]["create_host_path"] is False
    network = overlay["networks"]["app-builder-preview"]
    assert network["internal"] is True
    assert network["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    assert network["name"] == server["environment"]["AUTOYOU_APP_BUILDER_PREVIEW_NETWORK"]
    assert "ports" not in server


def test_dockerignore_excludes_live_operator_runtime_directories():
    lines = {
        line.strip()
        for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    required_exclusions = {
        "app_builder/",
        ".adk/",
        "admin_profile/",
        "assistant_mode/",
        "assistant_devices/",
        "autoyou_notes_agent/",
        "media_agent_data/",
        "voice_clone_runtime/",
        "prompts_agent/",
        "win_security_agent/",
        "telegram/",
        "ollama_context_registry.json",
        "servers/wsl/build/",
        "servers/wsl/artifacts/",
        "autoyou_agents/private/",
    }
    missing = sorted(required_exclusions - lines)
    assert not missing, f".dockerignore is missing live-runtime exclusions: {missing}"


def test_docker_reaches_host_ollama_on_linux_and_desktop_engines():
    """Linux Docker Engine has no host.docker.internal unless Compose maps it to the host gateway."""
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    autoyou = compose["services"]["autoyou"]

    assert "OLLAMA_API_BASE=http://host.docker.internal:11434" in autoyou["environment"]
    assert "host.docker.internal:host-gateway" in autoyou["extra_hosts"]


def test_docker_image_can_build_the_portable_media_engine():
    """Media Generation builds stable-diffusion.cpp from source on Linux; it needs git, cmake and a compiler."""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    apt_block = dockerfile.split("apt-get install -y --no-install-recommends", 1)[1].split("&& rm -rf", 1)[0]

    for package in ("build-essential", "cmake", "git", "ffmpeg"):
        assert f"    {package} \\" in apt_block


def test_docker_image_keeps_every_package_its_shipped_agents_import():
    """Seen 2026-12-15: .dockerignore dropped autoyou_agents/self_improvement, so Media Generation
    could not start in Docker ("No module named 'autoyou_agents.self_improvement'")."""
    import re

    excluded = {
        line.strip().rstrip("/")
        for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith(("#", "!"))
    }
    agents_root = REPO_ROOT / "autoyou_agents"
    shipped = [
        path for path in agents_root.iterdir()
        if path.is_dir() and f"autoyou_agents/{path.name}" not in excluded and not path.name.startswith((".", "__"))
    ]
    pattern = re.compile(r"^\s*(?:from|import)\s+autoyou_agents\.([a-z_][a-z0-9_]*)", re.MULTILINE)
    missing = set()
    for package in shipped:
        for source in package.rglob("*.py"):
            relative = source.relative_to(REPO_ROOT).as_posix()
            if "/tests/" in f"/{relative}" or any(relative.startswith(f"{entry}/") for entry in excluded):
                continue
            for imported in pattern.findall(source.read_text(encoding="utf-8", errors="replace")):
                if f"autoyou_agents/{imported}" in excluded:
                    missing.add((relative, imported))
    assert not missing, sorted(missing)
