#!/usr/bin/env python3
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

"""Package a multi-architecture AutoYou OCI image with cross-platform installers."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import zipfile


BUNDLE_FILES = (
    ("docs/guides/embedded-docker-bundle-README.txt", "README.txt"),
    ("docs/guides/production-deployment.mdx", "DEPLOYMENT-GUIDE.mdx"),
    ("docker-compose.yml", "docker-compose.yml"),
    ("docker-compose.embedded.yml", "docker-compose.embedded.yml"),
    ("docker-compose.embedded-local.yml", "docker-compose.embedded-local.yml"),
    ("docker-compose.embedded-host.yml", "docker-compose.embedded-host.yml"),
    ("docker-compose.embedded-nvidia.yml", "docker-compose.embedded-nvidia.yml"),
    ("docker-compose.embedded-amd.yml", "docker-compose.embedded-amd.yml"),
    ("docker-compose.embedded-vulkan.yml", "docker-compose.embedded-vulkan.yml"),
    ("docker.env.example", "docker.env.example"),
    ("scripts/install_embedded_docker.ps1", "install.ps1"),
    ("scripts/install_embedded_docker.sh", "install.sh"),
    ("LICENSE", "LICENSE"),
    ("THIRD-PARTY-NOTICES.md", "THIRD-PARTY-NOTICES.md"),
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def build_bundle(repo_root: Path, image_archive: Path, output_path: Path) -> str:
    """Create a stored ZIP64 bundle and return the OCI archive's SHA256."""
    repo_root = Path(repo_root).resolve()
    image_archive = Path(image_archive).resolve(strict=True)
    output_path = Path(output_path).resolve()
    partial_path = output_path.with_name(output_path.name + ".partial")

    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite bundle: {output_path}")
    if partial_path.exists():
        raise FileExistsError(f"Remove or rename incomplete bundle first: {partial_path}")
    missing = [str(repo_root / source) for source, _ in BUNDLE_FILES if not (repo_root / source).is_file()]
    if missing:
        raise FileNotFoundError("Bundle source files are missing: " + ", ".join(missing))

    image_hash = sha256_file(image_archive)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(partial_path, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
        for source, target in BUNDLE_FILES:
            bundle.write(repo_root / source, target, compress_type=zipfile.ZIP_STORED)
        bundle.writestr(
            "SHA256SUMS.txt",
            f"{image_hash}  autoyou-server.oci.tar\n",
            compress_type=zipfile.ZIP_STORED,
        )
        bundle.write(image_archive, "autoyou-server.oci.tar", compress_type=zipfile.ZIP_STORED)
    partial_path.replace(output_path)
    return image_hash


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-archive", required=True, type=Path, help="Multi-architecture OCI tar archive")
    parser.add_argument("--output", required=True, type=Path, help="Output ZIP bundle path")
    args = parser.parse_args()

    digest = build_bundle(Path(__file__).resolve().parents[1], args.image_archive, args.output)
    print(f"Bundle created: {args.output.resolve()}")
    print(f"OCI archive SHA256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
