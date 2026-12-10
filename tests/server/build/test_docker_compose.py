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
