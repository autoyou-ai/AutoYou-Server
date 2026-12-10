# App Builder

App Builder inherits the Website Builder install default. On distributions where Website Builder is opt-in, enable App Builder in the agent settings. Open **Website Apps > App Builder** from AutoYou on the host computer or from an owner device paired through AutoYou Cloud with the admin browser role. The server needs a local Docker Engine 28 or newer in Linux container mode. Static projects and recognized stacks can build without a model request. A local Ollama model is needed for an unknown layout or build repair. It receives up to two requests per build. App Builder prioritizes setup and run sections from long READMEs and uses a JSON schema for the plan. Internet Agent search, when enabled, receives a generic setup query without repository names or logs.

Paste a GitHub or GitLab URL for a repository, branch, tag, or commit. Use a link to the whole ref for a branch or tag. You can also paste a public HTTPS ZIP or TAR URL or an absolute project folder on the server. Use the folder or archive upload for a project on another device. App Builder saves the source on the server and publishes the verified result in the private **Website Apps** catalog. The job view has the launch link, build status, restart, and removal controls.

To import private repositories by link, set `AUTOYOU_APP_BUILDER_GITHUB_TOKEN` or `AUTOYOU_APP_BUILDER_GITLAB_TOKEN` in the AutoYou server process environment and restart the server. Use a token scoped to the repositories to import. GitHub requires **Contents: read** and GitLab requires a token with read API access. App Builder first attempts the public download. It sends the token only to the provider's repository archive endpoint and strips authentication from download redirects. A saved private checkout also works through folder or archive import.

The job directory also contains the generated AutoYou agent package under `agent/`. Its launch tool resolves to the protected app on this computer. The generated Python comes from AutoYou's Agent Builder template. Once verified, an app also appears in the chat agent picker on owner devices with admin browser access. Selecting its command opens the app on the requesting paired device without a model call. Website Apps and the chat picker use the same protected launch path in packaged runtimes.

For a harness with access to the same AutoYou origin, import the [portable skill](website/frontend/assets/app-builder/SKILL.md). A running App Builder serves it at `/agent/app_builder_agent/assets/app-builder/SKILL.md`. The skill can request automatic setup on the server or submit a plan prepared by the harness's own model.

## Supported projects

- Static projects with an `index.html`, including Vite projects with a `build` script and `dist` output.
- Node 22 HTTP apps with an npm `start` script. App Builder passes `HOST=0.0.0.0` and `PORT=8000` to the app.
- Python 3.12 Flask and ASGI apps with simple entry points, or Python and Node apps with a documented setup Ollama can turn into a plan.
- HTTP APIs with a JSON entry point or an OpenAPI document. App Builder provides a form to send requests and inspect responses.
- Python and Node command-line tools with a working `--help` command. The generated website accepts arguments for the configured command and returns text output.

App Builder serves web projects in an origin-sandboxed frame through AutoYou's existing path proxy. Same-app WebSockets and server-sent events use that proxy, including on owner devices paired over WebRTC. The proxy keeps HTTP session cookies within each preview. Projects that require JavaScript-managed cookies, their own browser origin, service workers, external runtime services, host devices, or multiple containers need additional integration. Native code signing and Apple App Store or Google Play submission require their own deployment workflows. The Website Apps catalog provides the private client launch entry.

The project runs with resource limits in an unprivileged container. The build can reach the supported package registries through a restricted relay. The running app has its own isolated network. Restart preserves writable files while the workload container survives. After Docker stops the workload, opening the app restores its verified build with its installed dependencies when the saved archive and images are available. Files changed after launch live in the running container and expire when that container stops. App Builder falls back to the saved source when it needs to rebuild.

## Docker-hosted AutoYou

Run the server and App Builder workloads on the same dedicated Docker Engine. Use a dedicated rootless daemon or an isolated VM for that engine. The Compose overlay gives the trusted AutoYou container access to the engine socket and puts its preview relays on a private bridge. Imported projects receive only their own job network. The server proxies the apps over TLS without publishing a host port for each app.

Set `AUTOYOU_APP_BUILDER_ENGINE_SOCKET` to the daemon's Unix socket on its host. Set `AUTOYOU_APP_BUILDER_ENGINE_GROUP` if the socket requires a supplementary group other than group 0 as seen from the container. The base Compose service supplies `OLLAMA_API_BASE`. Enable App Builder using the usual agent settings.

Run this from the server checkout.

```sh
docker compose -f docker-compose.yml -f docker-compose.app-builder.yml up -d --build
```

From the parent checkout, use `-f AutoYou-Server/docker-compose.app-builder.yml` for the second file. The overlay also works with the compiled Linux image when the base Compose service uses that image. The existing `autoyou-data` volume stores imported projects, build records, and prepared snapshots across server container replacement. On the host, open Website Apps through the signed-in admin origin on port 8001. Paired owner devices use the existing browser proxy. Server folder paths are inside the AutoYou container. Upload folders from the host or use an existing bind mount.

The compiled Linux image built with `Dockerfile.compiled-linux` defaults to the core profile, which includes App Builder's Ollama integration. The optional Cognee memory backend is selected with `--build-arg AUTOYOU_INCLUDE_COGNEE=1` when its dependencies are compatible with the server lock.

## Optional repository build plan

Add `autoyou.app.json` at the project root when the app uses unusual directories, startup commands, or ports. Commands are argument arrays run inside the selected Python or Node container. An explicit plan for a Python HTTP app can be as simple as

```json
{
  "stack": "python",
  "mode": "web",
  "workdir": ".",
  "install": ["python", "-m", "pip", "install", "-r", "requirements.txt"],
  "run": ["python", "-m", "uvicorn", "example:app", "--host", "0.0.0.0", "--port", "8000"],
  "port": 8000,
  "health_path": "/health"
}
```

`mode` can be `web`, `static`, or `cli`. Use `build` when a separate build command is needed. For `static`, set `directory` to the directory containing the built `index.html` and omit `run`. The runner checks the web entry page before adding the app to Website Apps. For `cli`, set the fixed command in `run`.

Use `runtime_version` to select Python 3.11, 3.12, or 3.13, or Node 22 or 24. App Builder also recognizes those versions in `.python-version` and `.nvmrc`.

An authenticated owner harness can send this same object as `plan` in its project submission or in a restart request for a failed build. App Builder checks the plan against the saved project and verifies the running result before adding it to Website Apps. A supplied plan uses zero local model requests.
