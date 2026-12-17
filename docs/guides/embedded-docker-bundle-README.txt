AutoYou embedded Docker bundle

This bundle contains the multi-architecture AutoYou application image and
Windows/macOS/Linux install scripts. It uses Docker Compose to start AutoYou,
Signal, and an embedded Ollama service. On first start, Compose downloads model
weights into persistent Docker volumes. The model weights are not stored in the
OCI image archive.

Requirements:
- Current Docker Desktop on Windows or macOS, or Docker Engine with Compose v2
  on Linux.
- Internet access during setup.
- At least 50 GB of free Docker storage for the default Qwen, speech, image, and
  video model set, in addition to the extracted bundle and container images.

Windows:
1. Extract the complete ZIP file.
2. Open PowerShell in the extracted folder.
3. Run: .\install.ps1
4. To select NVIDIA acceleration, run: .\install.ps1 -GpuProfile nvidia

macOS or Linux:
1. Extract the complete ZIP file.
2. Open Terminal in the extracted folder.
3. Run: chmod +x ./install.sh && ./install.sh
4. To select a supported GPU overlay, set AUTOYOU_DOCKER_GPU_PROFILE before
   running the script. Supported values are cpu, nvidia, amd, vulkan, and host.
   AMD ROCm and Vulkan overlays require native Linux Docker Engine. The host
   profile requires a separately installed Ollama service.

The installer prompts for the AutoYou server password and stores it in the
local .env.docker file with user-only file permissions where supported. Do not
share that file. The installer leaves the containers running in the background
and waits for the local service to answer.

Open http://127.0.0.1:28001/login. Review the current Terms and unlock AutoYou
yourself. The installer does not accept legal terms on your behalf.

The included application image supports Linux AMD64 and ARM64. GPU acceleration
depends on the host operating system, runtime, drivers, and selected overlay.
Windows Docker Desktop exposes NVIDIA GPUs to Linux containers, not AMD GPUs.
macOS Linux containers cannot access Apple Metal. The portable image/video
engine uses CPU on hosts without supported Linux Vulkan access. See
DEPLOYMENT-GUIDE.mdx for the full platform notes.
