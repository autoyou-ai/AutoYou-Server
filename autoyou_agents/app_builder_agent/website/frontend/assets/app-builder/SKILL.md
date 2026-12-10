---
name: app-builder
description: Import and build a repository or project folder on an AutoYou computer, verify that it runs, and return its private Website Apps link.
---

# AutoYou App Builder

Use the owner's existing AutoYou connection. Open **Website Apps > App Builder** or `/agent/app_builder_agent/` on the computer's website origin. A harness with access to that origin can call the same protected API.

1. Submit the user's source with `POST /agent/app_builder_agent/api/builds`. Send `{"kind":"url","source":"https://github.com/owner/project"}` for a GitHub or GitLab repository, branch, tag, or commit, or a direct HTTPS archive. Private repository links can use the server's existing repository token. For a private checkout or a folder on a different device, use the website's folder picker or drop zone. Use `{"kind":"folder","source":"/absolute/path/to/project"}` for an existing folder on the AutoYou computer.
2. Poll `GET /agent/app_builder_agent/api/builds/{id}` at intervals of at least two seconds. AutoYou installs dependencies in the build container and uses Ollama for automatic planning or repair as needed. If you already determined a working setup with your own model, include a `plan` object when creating the build. A supplied plan uses zero Ollama requests.
3. If the build fails and you can revise the plan using its recorded `message`, send `{"plan": {...}}` to `POST /agent/app_builder_agent/api/builds/{id}/restart`. This reuses the saved source. Poll the same job and return the recorded `message` if the revision fails.
4. When `phase` is `ready`, call `GET /agent/app_builder_agent/api/builds/{id}/verify` and return the reported `launch_path` on the connected client's AutoYou origin. For a previously verified app that is offline, send a bodyless `POST /agent/app_builder_agent/api/builds/{id}/restart` or open its launch page to recover it.

Use the same plan fields for the API or an `autoyou.app.json` file in the project. Supply `stack` (`python` or `node`), `mode` (`web`, `static`, or `cli`), and the relevant `workdir`, `install`, `build`, `run`, `port`, `health_path`, `directory`, or `runtime_version`. Use argument arrays for commands, relative paths for directories, and a start command that binds to `0.0.0.0` for web apps. Keep project execution inside App Builder.
