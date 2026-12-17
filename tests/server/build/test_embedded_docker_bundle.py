# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

from pathlib import Path
import zipfile

from scripts.package_embedded_docker import build_bundle
from tests.support.paths import REPO_ROOT


def test_embedded_docker_bundle_contains_setup_files_and_hashes_only_synthetic_archive(tmp_path: Path):
    image_archive = tmp_path / "synthetic.oci.tar"
    image_archive.write_bytes(b"synthetic image archive")
    output_path = tmp_path / "autoyou-bundle.zip"

    image_hash = build_bundle(REPO_ROOT, image_archive, output_path)

    assert output_path.is_file()
    with zipfile.ZipFile(output_path) as bundle:
        names = set(bundle.namelist())
        assert "autoyou-server.oci.tar" in names
        assert "install.ps1" in names
        assert "install.sh" in names
        assert "docker-compose.embedded-local.yml" in names
        assert ".env.docker" not in names
        assert b"AUTOYOU_SERVER_PASSWORD=replace-with-a-long-unique-password" in bundle.read("docker.env.example")
        assert "DEPLOYMENT-GUIDE.mdx" in names
        assert bundle.read("autoyou-server.oci.tar") == image_archive.read_bytes()
        assert f"{image_hash}  autoyou-server.oci.tar" in bundle.read("SHA256SUMS.txt").decode("ascii")


def test_embedded_local_compose_override_keeps_published_ports_on_loopback():
    overlay = (REPO_ROOT / "docker-compose.embedded-local.yml").read_text(encoding="utf-8")

    assert "ports: !override" in overlay
    for mapping in (
        "127.0.0.1:28001:8001",
        "127.0.0.1:28067:8067",
        "127.0.0.1:28081:8081",
        "127.0.0.1:28481:8481",
        "127.0.0.1:28082:8080",
    ):
        assert mapping in overlay
