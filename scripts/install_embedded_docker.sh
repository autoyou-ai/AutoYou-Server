#!/usr/bin/env bash
# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

set -euo pipefail

bundle_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$bundle_root"
archive_path="$bundle_root/autoyou-server.oci.tar"
env_path="$bundle_root/.env.docker"

if [[ ! -f "$archive_path" || ! -f "$bundle_root/docker.env.example" ]]; then
    echo "The OCI archive or docker.env.example is missing beside this installer." >&2
    exit 1
fi
if ! command -v docker >/dev/null 2>&1; then
    echo "Install Docker Desktop or Docker Engine with the Compose plugin, then retry." >&2
    exit 1
fi
if ! docker info >/dev/null 2>&1; then
    echo "The Docker engine is not ready. Start Docker, then retry." >&2
    exit 1
fi

machine="$(uname -m)"
case "$machine" in
    x86_64|amd64) platform="linux/amd64" ;;
    aarch64|arm64) platform="linux/arm64" ;;
    *) echo "Unsupported CPU architecture: $machine" >&2; exit 1 ;;
esac

gpu_profile="${AUTOYOU_DOCKER_GPU_PROFILE:-cpu}"
case "$gpu_profile" in
    cpu|nvidia|amd|vulkan|host) ;;
    *) echo "AUTOYOU_DOCKER_GPU_PROFILE must be cpu, nvidia, amd, vulkan, or host." >&2; exit 1 ;;
esac
if [[ "$(uname -s)" != "Linux" && "$gpu_profile" == "amd" ]]; then
    echo "The AMD ROCm overlay requires native Linux Docker Engine." >&2
    exit 1
fi
if [[ "$(uname -s)" != "Linux" && "$gpu_profile" == "vulkan" ]]; then
    echo "The Vulkan device overlay requires native Linux Docker Engine." >&2
    exit 1
fi
if [[ "$(uname -s)" == "Darwin" && "$gpu_profile" == "nvidia" ]]; then
    echo "The NVIDIA overlay is unavailable in Docker Desktop for macOS." >&2
    exit 1
fi

if [[ ! -f "$env_path" ]]; then
    read -r -s -p "Set the AutoYou server password (12-128 safe ASCII characters): " password
    printf '\n'
    if [[ ! "$password" =~ ^[A-Za-z0-9._~-]{12,128}$ ]]; then
        echo "Use 12 to 128 ASCII letters, digits, periods, underscores, tildes, or hyphens." >&2
        exit 1
    fi
    sed "s/^AUTOYOU_SERVER_PASSWORD=.*/AUTOYOU_SERVER_PASSWORD=$password/" docker.env.example > "$env_path"
    chmod 600 "$env_path"
    unset password
elif grep -q '^AUTOYOU_SERVER_PASSWORD=replace-with-a-long-unique-password$' "$env_path"; then
    echo "Replace the password placeholder in .env.docker before continuing." >&2
    exit 1
fi

compose_files=(-f docker-compose.yml)
if [[ "$gpu_profile" == "host" ]]; then
    compose_files+=(-f docker-compose.embedded-host.yml)
else
    compose_files+=(-f docker-compose.embedded.yml)
    case "$gpu_profile" in
        nvidia) compose_files+=(-f docker-compose.embedded-nvidia.yml) ;;
        amd) compose_files+=(-f docker-compose.embedded-amd.yml) ;;
        vulkan) compose_files+=(-f docker-compose.embedded-vulkan.yml) ;;
    esac
fi
compose_files+=(-f docker-compose.embedded-local.yml)

docker image load --input "$archive_path" --platform "$platform"
docker compose --project-name autoyou-server --env-file "$env_path" "${compose_files[@]}" up --no-build -d

echo "Waiting for AutoYou and first-run model setup at http://127.0.0.1:28001/ ..."
deadline=$((SECONDS + 21600))
until curl --fail --silent --show-error --location --max-time 5 http://127.0.0.1:28001/ >/dev/null 2>&1; do
    if (( SECONDS >= deadline )); then
        echo "AutoYou did not answer within six hours. Check 'docker compose logs'." >&2
        exit 1
    fi
    sleep 5
done
echo "AutoYou is running at http://127.0.0.1:28001/login"
echo "Review the displayed Terms and unlock the server in your browser."
