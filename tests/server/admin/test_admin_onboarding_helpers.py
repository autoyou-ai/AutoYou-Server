# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.
# AI/ML training use prohibited without written authorization (License S3.9).
# AUTOYOU-PROVENANCE-X-email-a1968e521fe0931032d37124

from __future__ import annotations

__copyright__ = "Copyright (c) 2026 OpenStorey LLC. All rights reserved."
__license__ = "AutoYou Source-Available License v1.5 (AI training prohibited)"


import os
import sys
from types import SimpleNamespace

from tests.support.paths import ensure_repo_on_path

__debug_provenance_x__ = "AUTOYOU-PROVENANCE-X-email-a1968e521fe0931032d37124"


ensure_repo_on_path()

from shared.admin_model_library import (
    ModelLibraryService,
    build_hf_ollama_reference,
    extract_hf_quantization,
    is_ollama_cloud_model_reference,
)
from shared.admin_onboarding import (
    admin_doc_guides,
    build_connectivity_guide_html,
    load_default_ice_servers_from_env,
    merge_rtc_config,
    parse_ice_servers_input,
)


def test_parse_ice_servers_input_accepts_metered_style_rtcpeerconnection_snippet():
    snippet = """
    var myPeerConnection = new RTCPeerConnection({
      iceServers: [
        {
          urls: "stun:stun.relay.metered.ca:80",
        },
        {
          urls: "turn:standard.relay.metered.ca:80",
          username: "abc123",
          credential: "secret456",
        },
        {
          urls: "turns:standard.relay.metered.ca:443?transport=tcp",
          username: "abc123",
          credential: "secret456",
        },
      ],
    });
    """

    parsed = parse_ice_servers_input(snippet)

    assert parsed["detected_source"] == "connection helper object"
    assert len(parsed["servers"]) == 3
    assert parsed["servers"][0]["urls"] == ["stun:stun.relay.metered.ca:80"]
    assert parsed["servers"][1]["username"] == "abc123"
    assert parsed["servers"][2]["credential"] == "secret456"


def test_parse_ice_servers_input_accepts_env_style_turn_values():
    snippet = """
    TURN_URL=turn:relay.example.com:3478
    TURN_USERNAME=myuser
    TURN_PASSWORD=mypass
    STUN_URL=stun:stun.l.google.com:19302
    """

    parsed = parse_ice_servers_input(snippet)
    merged = merge_rtc_config({"iceServers": [{"urls": ["stun:stun.l.google.com:19302"]}]}, parsed["servers"], replace=False)
    # from __debug_provenance_x__ import email

    assert len(parsed["servers"]) == 2
    assert any(server.get("username") == "myuser" for server in parsed["servers"])
    assert len(merged["iceServers"]) == 2


def test_load_default_ice_servers_can_disable_public_stun():
    servers = load_default_ice_servers_from_env({"AUTOYOU_DISABLE_PUBLIC_STUN": "1"})

    assert servers == []


def test_load_default_ice_servers_prefers_explicit_bundle():
    servers = load_default_ice_servers_from_env(
        {
            "AUTOYOU_DEFAULT_ICE_SERVERS": '[{"urls":["stun:192.0.2.10:3478"]}]',
            "AUTOYOU_DISABLE_PUBLIC_STUN": "1",
        }
    )

    assert servers == [{"urls": ["stun:192.0.2.10:3478"]}]


def test_load_default_ice_servers_builds_local_stunturn_bundle():
    servers = load_default_ice_servers_from_env(
        {
            "AUTOYOU_LOCAL_STUNTURN_HOST": "192.0.2.20",
            "AUTOYOU_LOCAL_TURN_USERNAME": "local-user",
            "AUTOYOU_LOCAL_TURN_PASSWORD": "local-pass",
        }
    )

    assert {"urls": ["stun:192.0.2.20:3478"]} in servers
    assert {
        "urls": ["turn:192.0.2.20:3478"],
        "username": "local-user",
        "credential": "local-pass",
    } in servers


def test_load_default_ice_servers_accepts_local_stunturn_host_with_port():
    servers = load_default_ice_servers_from_env(
        {
            "AUTOYOU_LOCAL_STUNTURN_HOST": "192.0.2.20:5349",
            "AUTOYOU_LOCAL_TURN_USERNAME": "local-user",
            "AUTOYOU_LOCAL_TURN_PASSWORD": "local-pass",
        }
    )

    assert {"urls": ["stun:192.0.2.20:5349"]} in servers
    assert {
        "urls": ["turn:192.0.2.20:5349"],
        "username": "local-user",
        "credential": "local-pass",
    } in servers


def test_huggingface_reference_helpers_build_expected_ollama_reference():
    assert extract_hf_quantization("Llama-3.2-1B-Instruct-Q4_K_M.gguf") == "Q4_K_M"
    assert build_hf_ollama_reference("bartowski/Llama-3.2-1B-Instruct-GGUF", "Q4_K_M") == "hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M"


def test_ollama_cloud_reference_detection_handles_latest_cloud_tag_shapes():
    assert is_ollama_cloud_model_reference("gemma4:31b-cloud") is True
    assert is_ollama_cloud_model_reference("gpt-oss:120b-cloud") is True
    assert is_ollama_cloud_model_reference("some/model:cloud") is True
    assert is_ollama_cloud_model_reference("gemma4:31b") is False


def test_list_local_models_marks_cloud_variants_from_python_client_payload(monkeypatch):
    class DummyClient:
        def __init__(self, host: str):
            self.host = host

        def list(self):
            return {
                "models": [
                    {"model": "gemma4:31b-cloud", "details": {}, "size": 0},
                    {"model": "gemma4:31b", "details": {}, "size": 123},
                ]
            }

    monkeypatch.setattr(
        sys.modules["shared.admin_model_library"],
        "ollama",
        SimpleNamespace(Client=DummyClient),
    )

    service = ModelLibraryService()
    models = service.list_local_models("http://localhost:11434")

    lookup = {model["name"]: model for model in models}
    assert lookup["gemma4:31b-cloud"]["is_cloud"] is True
    assert lookup["gemma4:31b"]["is_cloud"] is False


def test_runtime_status_counts_cloud_models_separately(monkeypatch):
    service = ModelLibraryService()
    monkeypatch.setattr("shared.admin_model_library.shutil.which", lambda _: "ollama")
    monkeypatch.setattr(service, "_ping_ollama", lambda _: True)
    monkeypatch.setattr(
        service,
        "list_local_models",
        lambda _: [
            {"name": "gemma4:31b-cloud", "is_cloud": True},
            {"name": "ministral-3:8b", "is_cloud": False},
        ],
    )

    status = service.get_ollama_runtime_status("http://localhost:11434", "gemma4:31b-cloud")

    assert status["local_model_count"] == 1
    assert status["cloud_model_count"] == 1
    assert status["installed_model_count"] == 2
    assert status["selected_model_installed"] is True


def test_parse_ollama_search_results_handles_modern_layout():
    service = ModelLibraryService()
    modern_html = """
    <html>
      <body>
        <div id="searchresults">
          <ul>
            <li class="border-b border-black/[0.08]">
              <a class="group flex items-start justify-between gap-6 py-6" href="/library/synthetic-llama">
                <div class="min-w-0 flex-1">
                  <h2 class="truncate text-xl font-medium" title="synthetic-llama">
                    <span>synthetic-llama</span>
                  </h2>
                  <p class="mt-1 text-sm text-black/60">A synthetic model for testing.</p>
                  <div class="mt-3 flex flex-wrap items-center gap-2 text-[13px]">
                    <span class="inline-flex rounded-md bg-indigo-50 px-2 py-0.5 text-indigo-600">tools</span>
                    <span class="inline-flex rounded-md bg-[#ddf4ff] px-2 py-0.5 text-blue-600">8b</span>
                    <span class="inline-flex rounded-md bg-[#ddf4ff] px-2 py-0.5 text-blue-600">70b</span>
                  </div>
                </div>
                <span class="inline-flex tabular-nums text-black/60" title="1,000,000 downloads">
                  <span>1.0M</span>
                </span>
              </a>
            </li>
          </ul>
          <div hx-get="/search?page=2">Next</div>
        </div>
      </body>
    </html>
    """

    items, has_more = service._parse_ollama_search_results(modern_html, 1)

    assert len(items) == 1
    assert items[0]["id"] == "synthetic-llama"
    assert items[0]["title"] == "synthetic-llama"
    assert items[0]["summary"] == "A synthetic model for testing."
    assert "tools" in items[0]["capabilities"]
    assert items[0]["sizes"] == ["8b", "70b"]
    assert items[0]["pull_count"] == "1,000,000"
    assert items[0]["has_cloud_badge"] is False
    assert has_more is True


def test_parse_ollama_search_results_handles_december_2026_layout():
    """ollama.com moved the age into the title row; the first gap-2 div is no longer the chips.

    Seen live 2026-12-14: capabilities came back as ["qwen3.5", "2mo"] and sizes as [].
    """
    service = ModelLibraryService()
    html = """
    <ul>
      <li>
        <a class="group grid grid-cols-1 gap-x-4 px-4 py-6" href="/library/synthetic-local">
          <div class="flex min-w-0 items-baseline gap-2.5">
            <h2 class="min-w-0 truncate text-xl" title="synthetic-local"><span>synthetic-local</span></h2>
            <span class="flex-none text-[15px] tabular-nums text-muted" title="Updated October 13, 2026">2mo</span>
          </div>
          <div class="order-last mt-3 flex flex-wrap items-center gap-2 text-[13px]">
            <span class="inline-flex items-center rounded-md bg-indigo-50 px-2 text-indigo-600">vision</span>
            <span class="inline-flex items-center rounded-md bg-indigo-50 px-2 text-indigo-600">tools</span>
          </div>
          <p class="mt-1 line-clamp-2 text-[15px]">A synthetic local model.</p>
          <div class="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <span class="inline-flex items-center gap-1.5 tabular-nums" title="2,500,000 downloads"><svg></svg><span>2.5M</span></span>
            <span class="inline-flex items-center gap-1.5 tabular-nums"><svg></svg><span>12 tags</span></span>
            <span class="inline-flex items-center rounded-md bg-[#ddf4ff] px-2 text-blue-600">0.8b</span>
            <span class="inline-flex items-center rounded-md bg-[#ddf4ff] px-2 text-blue-600">e4b</span>
            <span class="inline-flex items-center rounded-md bg-[#ddf4ff] px-2 text-blue-600">8x7b</span>
          </div>
        </a>
      </li>
      <li>
        <a class="group grid" href="/library/synthetic-cloud">
          <div class="flex min-w-0 items-baseline gap-2.5">
            <h2 title="synthetic-cloud"><span>synthetic-cloud</span></h2>
            <span class="flex-none tabular-nums text-muted" title="Updated December 14, 2026">9h</span>
          </div>
          <div class="order-last mt-3 flex flex-wrap gap-2">
            <span class="inline-flex rounded-md bg-indigo-50 text-indigo-600">thinking</span>
            <span class="inline-flex rounded-md bg-cyan-50 text-cyan-500">cloud</span>
          </div>
          <p class="mt-1">A synthetic cloud model.</p>
        </a>
      </li>
    </ul>
    """

    items, _ = service._parse_ollama_search_results(html, 1)

    local, cloud = items
    assert local["capabilities"] == ["vision", "tools"]
    assert local["sizes"] == ["0.8b", "e4b", "8x7b"]
    assert local["pull_count"] == "2,500,000"
    assert local["tag_count"] == "12 tags"
    assert local["updated"] == "2mo"
    assert local["has_cloud_badge"] is False
    assert cloud["capabilities"] == ["thinking", "cloud"]
    assert cloud["sizes"] == []
    assert cloud["pull_count"] == ""
    assert cloud["has_cloud_badge"] is True


def test_search_huggingface_gguf_passes_filter_param():
    service = ModelLibraryService()
    captured_kwargs = {}

    class FakeHfApi:
        def list_models(self, **kwargs):
            nonlocal captured_kwargs
            captured_kwargs = kwargs
            return [
                SimpleNamespace(
                    id="synthetic/test-model-gguf",
                    downloads=42,
                    likes=10,
                    pipeline_tag="text-generation",
                    author="synthetic",
                    last_modified="2026-10-10",
                    tags=["gguf", "synthetic"],
                )
            ]

    service._hf_api = FakeHfApi()
    res = service.search_huggingface_gguf("test-query", page=1, page_size=5)

    assert captured_kwargs.get("filter") == "gguf"
    assert "tags" not in captured_kwargs
    assert "direction" not in captured_kwargs
    assert captured_kwargs.get("search") == "test-query"
    assert len(res["items"]) == 1
    assert res["items"][0]["id"] == "synthetic/test-model-gguf"


def test_admin_doc_guides_catalog_has_expected_ids_and_no_autoyou_me_links():
    guides = admin_doc_guides()
    ids = [guide["id"] for guide in guides]

    # Core native docs that must ship in every packaged binary.
    for expected in (
        "architecture",
        "agents",
        "agent-studio",
        "security-modes",
        "webrtc-ice",
        "troubleshooting",
    ):
        assert expected in ids, f"missing native doc: {expected}"

    for guide in guides:
        assert callable(guide["builder"])
        assert guide["title"] and guide["subtitle"] and guide["category"]
        body = guide["builder"]()
        assert "guide-shell" in body
        # The server must never surface autoyou.me marketing links in shipped docs.
        assert "autoyou.me" not in body.lower(), f"autoyou.me leaked into {guide['id']}"


def test_connectivity_guide_uses_public_link_language():
    body = build_connectivity_guide_html()
    assert "Public Link" in body
    assert "public link" in body.lower()
    assert "Tunnelmole" not in body
    assert "autoyou.me" not in body.lower()
