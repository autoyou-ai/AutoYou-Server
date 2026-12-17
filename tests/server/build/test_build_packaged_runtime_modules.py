# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Barrier

import pytest

import scripts.build_packaged_runtime_modules as runtime_builder


def _write_text(path: Path, content: str = "pass\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("platform_name, jobs, worker_count", [("darwin", 4, 2), ("win32", 32, 8), ("linux", 16, 8)])
def test_desktop_builds_independent_runtime_modules_concurrently(tmp_path, monkeypatch, platform_name, jobs, worker_count):
    paths = tuple(Path(f"pkg/module_{index}.py") for index in range(worker_count))
    plan = runtime_builder.RuntimeModulePlan(
        tuple(map(runtime_builder.ModuleBuildSpec, paths)), (), (), ()
    )
    barrier = Barrier(worker_count, timeout=5)
    roots = []

    def fake_compile(*, build_root, output_root, spec, job_count, **_kwargs):
        assert job_count == jobs // worker_count
        roots.append(build_root)
        barrier.wait()
        _write_text(output_root / spec.source_relative_path.with_suffix(".so"))

    monkeypatch.setattr(runtime_builder.sys, "platform", platform_name)
    monkeypatch.setattr(runtime_builder, "build_runtime_module_plan", lambda *_a, **_kw: plan)
    monkeypatch.setattr(runtime_builder, "_run_nuitka_module_build", fake_compile)
    manifest = runtime_builder.build_packaged_runtime_modules(
        repo_root=tmp_path, bundle_root=tmp_path / "bundle", build_root=tmp_path / "work",
        job_count=jobs, extra_nuitka_args=(),
    )
    assert len(set(roots)) == worker_count
    # The manifest uses forward slashes on every platform; str(Path) would use backslashes on Windows.
    assert set(manifest["files"]) == {f"runtime_modules/{path.with_suffix('.so').as_posix()}" for path in paths}


def _populate_required_runtime_sources(repo_root: Path) -> None:
    for relative_path in runtime_builder.TOP_LEVEL_RUNTIME_MODULES:
        _write_text(repo_root / relative_path, "VALUE = 1\n")
    # build_runtime_module_plan() raises FileNotFoundError unless every package
    # root exists. Seed them from the production tuple rather than by name, so
    # adding a root cannot silently break this fixture again - core_server/ and
    # routers/ were added by the route/runtime refactor (326f0c7d) and left
    # these tests failing.
    for package_root in runtime_builder.PACKAGE_RUNTIME_ROOTS:
        _write_text(repo_root / package_root / "_fixture_runtime_module.py", "VALUE = 1\n")
    for relative_path in runtime_builder.STATIC_RUNTIME_FILES:
        contents = "console.log('runtime launcher');\n" if relative_path.name == "tunnelmole_node_launcher.mjs" else "runtime sidecar\n"
        _write_text(repo_root / relative_path, contents)
    _write_text(repo_root / "shared" / "log_redaction.py", "VALUE = 1\n")
    # STATIC_RUNTIME_DIRECTORIES entries must exist with at least one file each;
    # mirror the real repo's vendored libsodium platform payloads.
    for relative_directory in runtime_builder.STATIC_RUNTIME_DIRECTORIES:
        if relative_directory == Path("shared") / "native" / "libsodium":
            _write_text(repo_root / relative_directory / "darwin-arm64" / "libsodium.dylib", "sidecar\n")
            _write_text(repo_root / relative_directory / "windows-x86_64" / "libsodium.dll", "sidecar\n")
        else:
            _write_text(repo_root / relative_directory / "sidecar.bin", "sidecar\n")


def _populate_emotivoice_runtime_sources(repo_root: Path) -> None:
    for relative_path in runtime_builder.EMOTIVOICE_RUNTIME_MODULES:
        _write_text(repo_root / relative_path, "VALUE = 1\n")
    for relative_path in runtime_builder.EMOTIVOICE_RUNTIME_FILES:
        _write_text(repo_root / relative_path, "vendor runtime data\n")


def test_desktop_runtime_packager_includes_templates_but_excludes_user_assets(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    agent_root = tmp_path / "autoyou_agents" / "codex_desktop_agent"
    assets_root = agent_root / "desktop_assets"
    template = assets_root / "manifest.template.json"
    prompt = assets_root / "setup_prompt.md"
    _write_text(template, '{"schema_version": 2, "agent_name": "codex_desktop_agent", "asset_packs": []}\n')
    _write_text(prompt, "local setup prompt\n")
    _write_text(assets_root / "manifest.json", '{"asset_packs": [{"targets": []}]}\n')
    _write_text(assets_root / "captures" / "full_screen.png", "synthetic capture\n")
    _write_text(assets_root / "windows" / "1.0" / "sprites" / "button.png", "synthetic sprite\n")
    capture_tool = assets_root / "tools" / "capture_sprites.py"
    _write_text(capture_tool, "VALUE = 'local tool'\n")
    _write_text(agent_root / "agent.py", "from shared_tools.desktop_app_control import send_prompt_to_desktop_app\n")

    included = runtime_builder._desktop_asset_sources(agent_root)
    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    runtime_assets = {path.as_posix() for path in plan.asset_files}
    compiled = {spec.source_relative_path for spec in plan.compile_specs}

    assert included == {template.resolve(), prompt.resolve()}
    assert capture_tool.relative_to(tmp_path) not in compiled
    assert all(path.name not in {"manifest.json", "full_screen.png", "button.png"} for path in included)
    assert "autoyou_agents/codex_desktop_agent/desktop_assets/manifest.template.json" in runtime_assets
    assert "autoyou_agents/codex_desktop_agent/desktop_assets/setup_prompt.md" in runtime_assets
    assert not any("/desktop_assets/manifest.json" in path or path.endswith(("full_screen.png", "button.png")) for path in runtime_assets)


def test_desktop_agent_build_requires_generic_manifest_template(tmp_path):
    agent_source = Path("autoyou_agents/codex_desktop_agent/agent.py")
    compile_spec = runtime_builder.ModuleBuildSpec(agent_source)
    _write_text(tmp_path / agent_source, "from shared_tools.desktop_app_control import send_prompt_to_desktop_app\n")
    _write_text(
        tmp_path / "autoyou_agents/codex_desktop_agent/desktop_assets/manifest.template.json",
        '{"schema_version": 2, "asset_packs": []}\n',
    )

    runtime_builder._validate_desktop_agent_manifests(tmp_path, [compile_spec], {})

    (tmp_path / "autoyou_agents/codex_desktop_agent/desktop_assets/manifest.template.json").unlink()
    with pytest.raises(FileNotFoundError, match="manifest.template.json"):
        runtime_builder._validate_desktop_agent_manifests(tmp_path, [compile_spec], {})


def test_runtime_module_plan_excludes_autoyou_lite_from_main_bundle(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "openclaw" / "autoyou_lite" / "server.py")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}

    assert "shared/platform_runtime.py" in compiled_paths
    assert "autoyou_agents/agent.py" in compiled_paths
    assert "autoyou_lite/server.py" not in compiled_paths


def test_runtime_module_plan_excludes_local_media_engine_checkout_and_output(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "autoyou_agents" / "media_generation_agent" / "engine_install.py")
    runtime_root = tmp_path / "autoyou_agents" / "media_generation_agent" / "media_generation_agent"
    _write_text(runtime_root / "wan2gp" / "engine.py")
    _write_text(runtime_root / "wan2gp" / "website" / "index.html", "local engine UI\n")
    _write_text(runtime_root / "output" / "generated.png", "local generated output\n")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/media_generation_agent/engine_install.py" in compiled_paths
    assert not any("autoyou_agents/media_generation_agent/media_generation_agent/" in path for path in compiled_paths)
    assert not any("autoyou_agents/media_generation_agent/media_generation_agent/" in path for path in asset_paths)


def test_runtime_module_plan_omits_model_picker_and_llmfit_only_on_macos(tmp_path, monkeypatch):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "autoyou_agents" / "model_picker_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "model_picker_agent" / "website" / "index.html")
    _write_text(tmp_path / "shared" / "llmfit_integration.py")

    monkeypatch.setattr(runtime_builder.sys, "platform", "darwin")
    mac_plan = runtime_builder.build_runtime_module_plan(tmp_path)
    mac_compiled = {spec.source_relative_path.as_posix() for spec in mac_plan.compile_specs}
    mac_assets = {path.as_posix() for path in mac_plan.asset_files}
    assert not any("model_picker_agent" in path for path in mac_compiled | mac_assets)
    assert "shared/llmfit_integration.py" not in mac_compiled

    monkeypatch.setattr(runtime_builder.sys, "platform", "linux")
    other_plan = runtime_builder.build_runtime_module_plan(tmp_path)
    other_compiled = {spec.source_relative_path.as_posix() for spec in other_plan.compile_specs}
    other_assets = {path.as_posix() for path in other_plan.asset_files}
    assert "autoyou_agents/model_picker_agent/agent.py" in other_compiled
    assert "autoyou_agents/model_picker_agent/website/index.html" in other_assets
    assert "shared/llmfit_integration.py" in other_compiled


def _manifest(tmp_path, **fields):
    import json

    path = tmp_path / "extra-sources.json"
    path.write_text(json.dumps({"version": 1, **fields}), encoding="utf-8")
    return runtime_builder.load_extra_sources(path)


def test_runtime_module_plan_never_reads_a_checkout_beside_it(tmp_path):
    server_root = tmp_path / "server"
    _populate_required_runtime_sources(server_root)
    neighbour_agents = tmp_path / "autoyou_agents"
    _write_text(neighbour_agents / "__init__.py", "")
    _write_text(neighbour_agents / "agent.py")
    _write_text(neighbour_agents / "notes_agent" / "neighbour_only.py")
    _write_text(server_root / "autoyou_agents" / "notes_agent" / "server_only.py")

    plan = runtime_builder.build_runtime_module_plan(server_root)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}

    assert "autoyou_agents/notes_agent/server_only.py" in compiled_paths
    assert "autoyou_agents/notes_agent/neighbour_only.py" not in compiled_paths
    assert plan.source_overrides == {}
    assert not plan.agent_overlay


def test_named_agent_roots_add_agents_and_safe_assets(tmp_path, monkeypatch):
    server_root = tmp_path / "server"
    _populate_required_runtime_sources(server_root)
    _write_text(server_root / "autoyou_agents" / "notes_agent" / "agent.py")
    extra_root = tmp_path / "extra"
    agents = extra_root / "agents"
    _write_text(agents / "notes_agent" / "agent.py", "SERVER_SOURCE_MUST_WIN = False\n")
    _write_text(agents / "notes_agent" / "desktop_assets" / "icon.svg", "<svg/>\n")
    _write_text(agents / "extra_agent" / "agent.py")
    _write_text(agents / "extra_agent" / "website" / "manifest.json", "{}\n")
    _write_text(agents / "extra_agent" / "website" / "backend" / "ui_preferences.json", "{}\n")
    _write_text(agents / "extra_agent" / "extra_agent" / "extra_agent.db", "live state\n")
    partner = extra_root / "partner_agents"
    _write_text(partner / "partner_agent" / "agent.py")
    _write_text(partner / "partner_agent" / "prompt.py")
    _write_text(partner / "partner_agent" / "AGENT.md", "agent context\n")
    _write_text(partner / "partner_agent" / "partner_agent" / "configuration.json", "live config\n")
    _write_text(partner / "partner_agent" / "worker" / "index.mjs", "export default {};\n")
    _write_text(partner / "partner_agent" / "worker" / "index.test.mjs", "test code\n")
    _write_text(partner / "partner_agent" / "worker" / ".env", "synthetic-secret\n")
    _write_text(partner / "partner_agent" / "worker" / "node_modules" / "pkg" / "index.js", "package\n")
    extra = _manifest(tmp_path, root=str(extra_root), agent_roots=[
        {"path": "agents"}, {"path": str(partner), "exclusive": True},
    ])

    plan = runtime_builder.build_runtime_module_plan(server_root, extra_sources=extra)
    compiled = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    assets = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/notes_agent/agent.py" in compiled
    assert Path("autoyou_agents/notes_agent/agent.py") not in plan.source_overrides
    assert "autoyou_agents/extra_agent/agent.py" in compiled
    assert "autoyou_agents/partner_agent/agent.py" in compiled
    assert "autoyou_agents/partner_agent/prompt.py" in compiled
    assert "autoyou_agents/notes_agent/desktop_assets/icon.svg" in assets
    assert "autoyou_agents/extra_agent/website/manifest.json" in assets
    assert "autoyou_agents/extra_agent/website/backend/ui_preferences.json" not in assets
    assert "autoyou_agents/partner_agent/AGENT.md" in assets
    assert "autoyou_agents/partner_agent/worker/index.mjs" in assets
    assert "autoyou_agents/partner_agent/worker/index.test.mjs" not in assets
    assert "autoyou_agents/partner_agent/worker/.env" not in assets
    assert "autoyou_agents/partner_agent/worker/node_modules/pkg/index.js" not in assets
    assert "autoyou_agents/extra_agent/extra_agent/extra_agent.db" not in assets
    assert "autoyou_agents/partner_agent/partner_agent/configuration.json" not in assets
    assert plan.sibling_agent_names == ("extra_agent", "partner_agent")
    assert plan.agent_overlay

    def fake_run_nuitka_module_build(*, output_root, spec, source_override=None, **_kwargs):
        if spec.source_relative_path == Path("autoyou_agents/partner_agent/agent.py"):
            assert source_override == partner / "partner_agent" / "agent.py"
        destination = output_root / spec.destination_relative_dir / f"{spec.source_stem}.cp313-linux_x86_64.so"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"compiled-module")
        return destination

    monkeypatch.setattr(runtime_builder, "_run_nuitka_module_build", fake_run_nuitka_module_build)
    bundle_root = tmp_path / "bundle"
    manifest = runtime_builder.build_packaged_runtime_modules(
        repo_root=server_root,
        bundle_root=bundle_root,
        build_root=tmp_path / "build",
        job_count=1,
        extra_nuitka_args=(),
        extra_sources=extra,
    )
    marker = bundle_root / "runtime_modules/autoyou_agents/packaged_sibling_agents.json"
    assert marker.read_text(encoding="utf-8").strip().startswith('[\n  "extra_agent"')
    assert "runtime_modules/autoyou_agents/packaged_sibling_agents.json" in manifest["files"]
    assert not (bundle_root / "runtime_modules/autoyou_agents/partner_agent/partner_agent/configuration.json").exists()


def test_an_exclusive_agent_root_cannot_reuse_a_server_package_name(tmp_path):
    server_root = tmp_path / "server"
    _populate_required_runtime_sources(server_root)
    _write_text(server_root / "autoyou_agents" / "notes_agent" / "agent.py")
    _write_text(tmp_path / "extra" / "notes_agent" / "agent.py")
    extra = _manifest(tmp_path, root=str(tmp_path / "extra"), agent_roots=[{"path": ".", "exclusive": True}])

    with pytest.raises(ValueError, match="collides with Server source"):
        runtime_builder.build_runtime_module_plan(server_root, extra_sources=extra)


def test_extra_sources_compile_named_modules_and_package_markers(tmp_path, monkeypatch):
    server_root = tmp_path / "server"
    _populate_required_runtime_sources(server_root)
    extra_root = tmp_path / "app"
    _write_text(extra_root / "client" / "bridge.py")
    _write_text(extra_root / "client" / "unlisted.py")
    _write_text(extra_root / "engine" / "__init__.py", "ENGINE_PACKAGE = True\n")
    _write_text(extra_root / "engine" / "worker.py")
    extra = _manifest(tmp_path, root=str(extra_root), modules=["client/bridge.py"],
                      packages=["engine"], package_markers=["client/__init__.py"])

    plan = runtime_builder.build_runtime_module_plan(server_root, extra_sources=extra)
    compiled = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}

    assert {"client/bridge.py", "engine/worker.py"} <= compiled
    assert "client/unlisted.py" not in compiled
    assert {Path("engine/__init__.py"), Path("client/__init__.py")} <= set(plan.bridge_stubs)
    assert plan.source_overrides[Path("engine/worker.py")] == extra_root / "engine" / "worker.py"
    assert not plan.agent_overlay

    written = runtime_builder._write_bridge_stubs(
        output_root=tmp_path / "out", build_root=tmp_path / "build", plan=plan, repo_root=server_root,
    )
    assert (tmp_path / "out" / "engine" / "__init__.pyc") in written


def test_extra_sources_must_exist_and_stay_inside_their_root(tmp_path):
    server_root = tmp_path / "server"
    _populate_required_runtime_sources(server_root)
    (tmp_path / "app").mkdir()
    missing = _manifest(tmp_path, root=str(tmp_path / "app"), modules=["client/missing.py"])
    with pytest.raises(FileNotFoundError, match="client/missing.py"):
        runtime_builder.build_runtime_module_plan(server_root, extra_sources=missing)
    for fields in ({"root": "relative/root"}, {"root": str(tmp_path / "app"), "modules": ["../server/server.py"]},
                   {"root": str(tmp_path / "app"), "modules": [str(tmp_path / "abs.py")]}):
        with pytest.raises(ValueError):
            _manifest(tmp_path, **fields)
    clash = _manifest(tmp_path, root=str(server_root), modules=["server.py"])
    with pytest.raises(ValueError, match="collide"):
        runtime_builder.build_runtime_module_plan(server_root, extra_sources=clash)


def test_cli_reads_the_manifest_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv(runtime_builder.EXTRA_SOURCES_ENV, str(tmp_path / "from-env.json"))
    args = runtime_builder.parse_args(["--repo-root", ".", "--bundle-root", "b", "--build-root", "c"])
    assert args.extra_sources == str(tmp_path / "from-env.json")
    monkeypatch.delenv(runtime_builder.EXTRA_SOURCES_ENV)
    assert runtime_builder.parse_args(["--repo-root", ".", "--bundle-root", "b", "--build-root", "c"]).extra_sources == ""


def test_runtime_module_plan_includes_agent_directory_shared_logic(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "shared_tools" / "agent_directory.py")
    _write_text(tmp_path / "autoyou_agents" / "shared_tools" / "agent_install_registry.py")
    _write_text(tmp_path / "autoyou_agents" / "shared_tools" / "frontend_registry.py")
    _write_text(tmp_path / "autoyou_agents" / "shared_tools" / "desktop_app_registry.py")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}

    assert "autoyou_agents/shared_tools/agent_directory.py" in compiled_paths
    assert "autoyou_agents/shared_tools/agent_install_registry.py" in compiled_paths
    assert "autoyou_agents/shared_tools/frontend_registry.py" in compiled_paths
    assert "autoyou_agents/shared_tools/desktop_app_registry.py" in compiled_paths


def test_emotivoice_modules_are_profile_gated_in_runtime_plan(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _populate_emotivoice_runtime_sources(tmp_path)

    default_plan = runtime_builder.build_runtime_module_plan(tmp_path)
    voice_plan = runtime_builder.build_runtime_module_plan(tmp_path, include_emotivoice=True)
    default_compiled = {spec.source_relative_path.as_posix() for spec in default_plan.compile_specs}
    voice_compiled = {spec.source_relative_path.as_posix() for spec in voice_plan.compile_specs}
    voice_static = {path.as_posix() for path in voice_plan.static_files}

    assert not any(path.startswith("vendor/emotivoice/") for path in default_compiled)
    assert set(path.as_posix() for path in runtime_builder.EMOTIVOICE_RUNTIME_MODULES) <= voice_compiled
    assert set(path.as_posix() for path in runtime_builder.EMOTIVOICE_RUNTIME_FILES) <= voice_static
    assert "vendor/emotivoice/models/prompt_tts_modified/jets.py" not in default_compiled


def test_packaged_runtime_compiles_emotivoice_modules_and_copies_data(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    bundle_root = tmp_path / "bundle"
    _populate_required_runtime_sources(repo_root)
    _populate_emotivoice_runtime_sources(repo_root)

    def fake_run_nuitka_module_build(*, output_root, spec, **_kwargs):
        destination = output_root / spec.destination_relative_dir / f"{spec.source_stem}.cp313-linux_x86_64.so"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"compiled-module")
        return destination

    monkeypatch.setattr(runtime_builder, "_run_nuitka_module_build", fake_run_nuitka_module_build)
    manifest = runtime_builder.build_packaged_runtime_modules(
        repo_root=repo_root,
        bundle_root=bundle_root,
        build_root=tmp_path / "build",
        job_count=1,
        extra_nuitka_args=(),
        include_emotivoice=True,
    )

    module_path = bundle_root / "runtime_modules/vendor/emotivoice/models/prompt_tts_modified/jets.cp313-linux_x86_64.so"
    token_path = bundle_root / "runtime_modules/vendor/emotivoice/data/youdao/text/tokenlist"
    assert module_path.read_bytes() == b"compiled-module"
    assert token_path.read_text(encoding="utf-8") == "vendor runtime data\n"
    assert "runtime_modules/vendor/emotivoice/models/prompt_tts_modified/jets.cp313-linux_x86_64.so" in manifest["files"]
    assert "runtime_modules/vendor/emotivoice/LICENSE" in manifest["files"]


def test_build_packaged_runtime_modules_copies_static_runtime_sidecars(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    bundle_root = tmp_path / "bundle"
    build_root = tmp_path / "build"

    _populate_required_runtime_sources(repo_root)
    _write_text(repo_root / "shared" / "platform_runtime.py")
    _write_text(repo_root / "autoyou_agents" / "agent.py")

    def fake_run_nuitka_module_build(*, output_root, spec, **_kwargs):
        destination = output_root / spec.destination_relative_dir / f"{spec.source_stem}.cp313-linux_x86_64.so"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"compiled-module")
        return destination

    monkeypatch.setattr(runtime_builder, "_run_nuitka_module_build", fake_run_nuitka_module_build)

    manifest = runtime_builder.build_packaged_runtime_modules(
        repo_root=repo_root,
        bundle_root=bundle_root,
        build_root=build_root,
        job_count=1,
        extra_nuitka_args=(),
    )

    sidecar_path = bundle_root / runtime_builder.RUNTIME_MODULES_DIRNAME / "shared" / "tunnelmole_node_launcher.mjs"
    assert sidecar_path.read_text(encoding="utf-8") == "console.log('runtime launcher');\n"
    assert "runtime_modules/shared/tunnelmole_node_launcher.mjs" in manifest["files"]

    log_redaction_path = (
        bundle_root
        / runtime_builder.RUNTIME_MODULES_DIRNAME
        / "shared"
        / "log_redaction.cp313-linux_x86_64.so"
    )
    assert log_redaction_path.read_bytes() == b"compiled-module"
    assert "runtime_modules/shared/log_redaction.cp313-linux_x86_64.so" in manifest["files"]
    assert "runtime_modules/shared/log_redaction.py" not in manifest["allowed_python_files"]

    libsodium_path = (
        bundle_root
        / runtime_builder.RUNTIME_MODULES_DIRNAME
        / "shared" / "native" / "libsodium" / "darwin-arm64" / "libsodium.dylib"
    )
    assert libsodium_path.is_file()
    assert "runtime_modules/shared/native/libsodium/darwin-arm64/libsodium.dylib" in manifest["files"]
    assert "runtime_modules/shared/native/libsodium/windows-x86_64/libsodium.dll" in manifest["files"]


def test_runtime_module_plan_keeps_agent_ui_assets_only(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "website" / "manifest.json", "{}\n")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "website" / "frontend" / "index.html", "<html></html>\n")
    _write_text(
        tmp_path / "autoyou_agents" / "shared_tools" / "scheduler_mission_control_frontend" / "assets" / "app.js",
        "console.log('mission-control');\n",
    )
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "media" / "attachment.jpg", "ignored\n")
    _write_text(tmp_path / "autoyou_agents" / "internet_agent" / "chrome_profile" / "Default" / "Preferences", "ignored\n")
    _write_text(tmp_path / "autoyou_agents" / "page_agent" / "website" / "backend" / "ui_preferences.json", "{}\n")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/notes_agent/website/manifest.json" in asset_paths
    assert "autoyou_agents/notes_agent/website/frontend/index.html" in asset_paths
    assert (
        "autoyou_agents/shared_tools/scheduler_mission_control_frontend/assets/app.js"
        in asset_paths
    )
    assert "autoyou_agents/notes_agent/media/attachment.jpg" not in asset_paths
    assert "autoyou_agents/internet_agent/chrome_profile/Default/Preferences" not in asset_paths
    assert "autoyou_agents/page_agent/website/backend/ui_preferences.json" not in asset_paths


def test_runtime_module_plan_keeps_explicit_package_initializers(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "website" / "backend" / "app.py")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    bridge_paths = {path.as_posix() for path in plan.bridge_stubs}

    assert bridge_paths == {"autoyou_agents/__init__.py", "shared/agent_web_kit/__init__.py"}


def test_build_packaged_runtime_modules_emits_bytecode_package_bridge(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    bundle_root = tmp_path / "bundle"
    build_root = tmp_path / "build"

    _populate_required_runtime_sources(repo_root)
    _write_text(repo_root / "shared" / "platform_runtime.py")
    _write_text(repo_root / "autoyou_agents" / "agent.py")
    _write_text(repo_root / "autoyou_agents" / "notes_agent" / "agent.py")
    _write_text(repo_root / "autoyou_agents" / "notes_agent" / "website" / "backend" / "app.py")

    def fake_run_nuitka_module_build(*, output_root, spec, **_kwargs):
        destination = output_root / spec.destination_relative_dir / f"{spec.source_stem}.cp313-linux_x86_64.so"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"compiled-module")
        return destination

    monkeypatch.setattr(runtime_builder, "_run_nuitka_module_build", fake_run_nuitka_module_build)

    manifest = runtime_builder.build_packaged_runtime_modules(
        repo_root=repo_root,
        bundle_root=bundle_root,
        build_root=build_root,
        job_count=1,
        extra_nuitka_args=(),
    )

    bridge_path = (
        bundle_root
        / runtime_builder.RUNTIME_MODULES_DIRNAME
        / "autoyou_agents"
        / "__init__.pyc"
    )
    assert bridge_path.is_file()
    assert "runtime_modules/autoyou_agents/__init__.pyc" in manifest["files"]
    assert "runtime_modules/autoyou_agents/__init__.py" not in manifest["allowed_python_files"]
    assert not bridge_path.with_suffix(".py").exists()


def test_runtime_module_plan_excludes_workspace_only_custom_agents(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "notes_agent" / "website" / "manifest.json", "{}\n")
    _write_text(tmp_path / "autoyou_agents" / "simple_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "simple_agent" / "prompt.py")
    _write_text(tmp_path / "autoyou_agents" / "simple_agent" / "website" / "manifest.json", "{}\n")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/notes_agent/agent.py" in compiled_paths
    assert "autoyou_agents/notes_agent/website/manifest.json" in asset_paths
    assert "autoyou_agents/simple_agent/agent.py" not in compiled_paths
    assert "autoyou_agents/simple_agent/prompt.py" not in compiled_paths
    assert "autoyou_agents/simple_agent/website/manifest.json" not in asset_paths


def test_runtime_module_plan_includes_mac_security_agent(tmp_path):
    """mac_security_agent is a built-in, so it must ship.

    The shipped-agent allowlist is derived from BUILTIN_AGENT_PACKAGE_NAMES,
    which is exactly DEFAULT_AGENT_INSTALL_STATES. A declared agent that is
    installable at runtime must also have its sources and assets in the
    packaged build -- otherwise
    the runtime would advertise an agent whose files were never compiled in.
    """
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "mac_security_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "mac_security_agent" / "website" / "manifest.json", "{}\n")
    _write_text(tmp_path / "autoyou_agents" / "mac_security_agent" / "website" / "frontend" / "index.html", "<html></html>\n")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/mac_security_agent/agent.py" in compiled_paths
    assert "autoyou_agents/mac_security_agent/website/manifest.json" in asset_paths
    assert "autoyou_agents/mac_security_agent/website/frontend/index.html" in asset_paths


def test_runtime_module_plan_includes_claude_cli_agent(tmp_path):
    """Regression: claude_cli_agent was absent from DEFAULT_AGENT_INSTALL_STATES,
    so it fell out of BUILTIN_AGENT_PACKAGE_NAMES and its sources were pruned
    from the packaged build -- while autoyou_agents/agent.py still imported it
    statically. Declaring it fixes both halves."""
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "claude_cli_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "claude_cli_agent" / "prompt.py")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}

    assert "autoyou_agents/claude_cli_agent/agent.py" in compiled_paths
    assert "autoyou_agents/claude_cli_agent/prompt.py" in compiled_paths


def test_runtime_module_plan_ships_app_builder_code_and_website():
    plan = runtime_builder.build_runtime_module_plan(Path(__file__).resolve().parents[3])
    compiled = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    assets = {path.as_posix() for path in plan.asset_files}
    assert {
        "autoyou_agents/agent_builder_agent/imported_app.py",
        "autoyou_agents/app_builder_agent/container_plan.py",
        "autoyou_agents/app_builder_agent/dockerfile_plan.py",
        "autoyou_agents/app_builder_agent/github_snapshot.py",
        "autoyou_agents/app_builder_agent/runner.py",
        "autoyou_agents/app_builder_agent/static_site.py",
        "autoyou_agents/app_builder_agent/website/backend/app.py",
        "autoyou_agents/website_agent/imported_app.py",
    } <= compiled
    assert {
        "autoyou_agents/app_builder_agent/website/manifest.json",
        "autoyou_agents/app_builder_agent/website/frontend/index.html",
        "autoyou_agents/app_builder_agent/website/frontend/assets/app-builder/SKILL.md",
        "autoyou_agents/app_builder_agent/website/frontend/assets/app-builder/UPLOAD.md",
    } <= assets


def test_bundled_web_kit_loads_its_stylesheet_and_script(tmp_path):
    repo_root = Path(__file__).resolve().parents[3]
    plan = runtime_builder.build_runtime_module_plan(repo_root)
    runtime_root = tmp_path / runtime_builder.RUNTIME_MODULES_DIRNAME
    runtime_builder._copy_static_runtime_files(repo_root=repo_root, output_root=runtime_root, plan=plan)
    runtime_builder._write_bridge_stubs(
        repo_root=repo_root, output_root=runtime_root, build_root=tmp_path / "build", plan=plan,
    )
    kit_path = runtime_root / "shared" / "agent_web_kit" / "__init__.pyc"
    spec = spec_from_file_location("packaged_agent_web_kit", kit_path)
    kit = module_from_spec(spec)
    spec.loader.exec_module(kit)

    for extension, media_type in (("css", "text/css"), ("js", "text/javascript")):
        path = kit.asset_path("/agent/app_builder_agent", extension).removeprefix("/agent/app_builder_agent/")
        body, headers = kit.asset(path)
        assert body == (repo_root / "shared" / "agent_web_kit" / f"kit.{extension}").read_bytes()
        assert headers["Content-Type"].startswith(media_type)


def test_runtime_module_plan_includes_voice_training_agent_runtime(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "shared" / "custom_voice_tts.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "voice_training_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "voice_training_agent" / "train_model.py")
    _write_text(tmp_path / "autoyou_agents" / "voice_training_agent" / "website" / "backend" / "app.py")
    _write_text(tmp_path / "autoyou_agents" / "voice_training_agent" / "website" / "index.html", "<html></html>\n")
    _write_text(tmp_path / "autoyou_agents" / "voice_training_agent" / "website" / "manifest.json", "{}\n")

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "shared/custom_voice_tts.py" in compiled_paths
    assert "autoyou_agents/voice_training_agent/agent.py" in compiled_paths
    assert "autoyou_agents/voice_training_agent/train_model.py" in compiled_paths
    assert "autoyou_agents/voice_training_agent/website/backend/app.py" in compiled_paths
    assert "autoyou_agents/voice_training_agent/website/index.html" in asset_paths
    assert "autoyou_agents/voice_training_agent/website/manifest.json" in asset_paths
    static_paths = {path.as_posix() for path in plan.static_files}
    assert "shared/voice_clone_worker.py" in static_paths
    assert "shared/voice_clone_worker.py" not in compiled_paths


def test_runtime_module_plan_includes_fine_tuning_agent_runtime_and_dump_worker(tmp_path):
    _populate_required_runtime_sources(tmp_path)
    _write_text(tmp_path / "shared" / "platform_runtime.py")
    _write_text(tmp_path / "autoyou_agents" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "agent.py")
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "fine_tuning_tool.py")
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "training_data.py")
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "training_runner.py")
    _write_text(
        tmp_path / "autoyou_agents" / "fine_tuning_agent" / "whatsapp_history_dump.mjs",
        "console.log('synthetic dump worker');\n",
    )
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "website" / "backend" / "app.py")
    _write_text(tmp_path / "autoyou_agents" / "fine_tuning_agent" / "website" / "manifest.json", "{}\n")
    _write_text(
        tmp_path / "autoyou_agents" / "fine_tuning_agent" / "website" / "frontend" / "index.html",
        "<html></html>\n",
    )
    _write_text(
        tmp_path / "autoyou_agents" / "fine_tuning_agent" / "workspace" / "runtime.log",
        "ignored\n",
    )
    _write_text(
        tmp_path / "autoyou_agents" / "fine_tuning_agent" / "workspace" / "tools" / "convert_lora_to_gguf.py",
        "raise RuntimeError('generated runtime tool must not be compiled')\n",
    )

    plan = runtime_builder.build_runtime_module_plan(tmp_path)
    compiled_paths = {spec.source_relative_path.as_posix() for spec in plan.compile_specs}
    asset_paths = {path.as_posix() for path in plan.asset_files}

    assert "autoyou_agents/fine_tuning_agent/agent.py" in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/fine_tuning_tool.py" in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/training_data.py" in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/training_runner.py" in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/website/backend/app.py" in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/whatsapp_history_dump.mjs" in asset_paths
    assert "autoyou_agents/fine_tuning_agent/website/manifest.json" in asset_paths
    assert "autoyou_agents/fine_tuning_agent/website/frontend/index.html" in asset_paths
    assert "autoyou_agents/fine_tuning_agent/workspace/tools/convert_lora_to_gguf.py" not in compiled_paths
    assert "autoyou_agents/fine_tuning_agent/workspace/runtime.log" not in asset_paths


def test_matches_compiled_module_filename_supports_platform_extension_suffixes(monkeypatch):
    monkeypatch.setattr(
        runtime_builder.importlib.machinery,
        "EXTENSION_SUFFIXES",
        [".cpython-312-darwin.so", ".cp312-win_amd64.pyd"],
    )

    assert runtime_builder._matches_compiled_module_filename(
        Path("server.cpython-312-darwin.so"),
        "server",
    )
    assert runtime_builder._matches_compiled_module_filename(
        Path("server.cp312-win_amd64.pyd"),
        "server",
    )
    assert runtime_builder._matches_compiled_module_filename(
        Path("shared/platform_runtime.cpython-312-darwin.so"),
        "platform_runtime",
    )
    assert not runtime_builder._matches_compiled_module_filename(
        Path("server.py"),
        "server",
    )


def test_looks_like_nuitka_memory_failure_matches_memoryerror_output():
    assert runtime_builder._looks_like_nuitka_memory_failure("Traceback...\nMemoryError\n")
    assert runtime_builder._looks_like_nuitka_memory_failure("clang-cl: error: out of memory")
    assert not runtime_builder._looks_like_nuitka_memory_failure("normal failure")


def test_run_nuitka_module_build_retries_with_lower_job_count_after_memory_error(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    build_root = tmp_path / "build"
    output_root = tmp_path / "output"
    spec = runtime_builder.ModuleBuildSpec(Path("autoyou_agents/notes_agent/agent.py"))
    _write_text(repo_root / spec.source_relative_path, "VALUE = 1\n")

    commands = []

    class _CompletedProcess:
        def __init__(self, returncode, stdout="", stderr=""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(command, cwd=None, capture_output=False, text=False, errors=None):
        commands.append(
            {
                "command": command,
                "cwd": cwd,
                "capture_output": capture_output,
                "text": text,
                "errors": errors,
            }
        )
        if len(commands) == 1:
            return _CompletedProcess(1, stderr="Traceback...\nMemoryError\n")
        per_module_build_root = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output-dir=")))
        compiled_path = per_module_build_root / "agent.cp312-win_amd64.pyd"
        compiled_path.parent.mkdir(parents=True, exist_ok=True)
        compiled_path.write_bytes(b"compiled-module")
        return _CompletedProcess(0)

    monkeypatch.setattr(runtime_builder.subprocess, "run", fake_run)
    monkeypatch.setattr(
        runtime_builder,
        "_matches_compiled_module_filename",
        lambda candidate, stem: candidate.name.endswith(".pyd") and candidate.stem.startswith(stem),
    )

    built_path = runtime_builder._run_nuitka_module_build(
        repo_root=repo_root,
        build_root=build_root,
        output_root=output_root,
        spec=spec,
        job_count=8,
        extra_nuitka_args=("--clang",),
    )

    assert [arg for entry in commands for arg in entry["command"] if str(arg).startswith("--jobs=")] == [
        "--jobs=8",
        "--jobs=4",
    ]
    assert all(entry["capture_output"] is True for entry in commands)
    assert all(entry["text"] is True for entry in commands)
    assert built_path == output_root / spec.destination_relative_dir / "agent.cp312-win_amd64.pyd"
    assert built_path.read_bytes() == b"compiled-module"


def test_windows_module_build_paths_are_short_and_keep_installed_package_layout(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    repo = tmp_path / "repo"
    build = tmp_path / "build"
    output = tmp_path / "output"
    paths = [
        Path("autoyou_agents/assistant_agent/device_link/appearance_renderer.py"),
        Path("autoyou_agents/other_agent/device_link/appearance_renderer.py"),
    ]
    dirs = []
    extension = runtime_builder.importlib.machinery.EXTENSION_SUFFIXES[0]

    def compile_module(command, **_kwargs):
        destination = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output-dir=")))
        assert destination.parent == build and len(destination.name) <= 12
        dirs.append(destination)
        (destination / (Path(command[-1]).stem + extension)).write_bytes(b"compiled fixture")
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(runtime_builder.sys, "platform", "win32")
    monkeypatch.setattr(runtime_builder.subprocess, "run", compile_module)
    for path in paths:
        _write_text(repo / path)
        installed = runtime_builder._run_nuitka_module_build(
            repo_root=repo, build_root=build, output_root=output,
            spec=runtime_builder.ModuleBuildSpec(path), job_count=2, extra_nuitka_args=(),
        )
        assert installed == output / path.parent / (path.stem + extension)
    assert len(set(dirs)) == 2


def test_parse_args_accepts_split_nuitka_arg_tokens():
    args = runtime_builder.parse_args(
        [
            "--repo-root",
            "repo",
            "--bundle-root",
            "bundle",
            "--build-root",
            "build",
            "--nuitka-arg",
            "--clang",
            "--nuitka-arg",
            "--lto=no",
        ]
    )

    assert args.repo_root == "repo"
    assert args.bundle_root == "bundle"
    assert args.build_root == "build"
    assert args.nuitka_arg == ["--clang", "--lto=no"]


def test_parse_args_accepts_equals_style_nuitka_arg_tokens():
    args = runtime_builder.parse_args(
        [
            "--repo-root=repo",
            "--bundle-root=bundle",
            "--build-root=build",
            "--nuitka-arg=--clang",
            "--nuitka-arg=--show-progress",
        ]
    )

    assert args.nuitka_arg == ["--clang", "--show-progress"]
