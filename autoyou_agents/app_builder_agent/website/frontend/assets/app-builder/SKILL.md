---
name: app-builder
description: Import and build a repository or project folder on an AutoYou computer, verify that it runs, and return its private Website Apps link.
---

# AutoYou App Builder

Use the owner's existing AutoYou connection. Open **Website Apps > App Builder** or `/agent/app_builder_agent/` on the computer's website origin. A harness with access to that origin can call the same protected API.

1. Submit the user's source with `POST /agent/app_builder_agent/api/builds`. Send `{"kind":"url","source":"https://github.com/owner/project"}` for a GitHub or GitLab repository, branch, tag, commit, folder, or source download link. Other HTTPS links that download a ZIP or TAR archive can redirect and can omit the file extension. Private repositories and permitted private submodules use the server's configured repository tokens. Use `{"kind":"folder","source":"/absolute/path/to/project"}` for an existing folder on the AutoYou computer. For a checkout on the harness's computer, follow [Upload a local project](UPLOAD.md).
2. Poll `GET /agent/app_builder_agent/api/builds/{id}` at intervals of at least two seconds. AutoYou installs dependencies in the build container and uses Ollama for automatic planning or repair as needed. If you already determined a working setup with your own model, include a `plan` object when creating the build. A supplied plan uses zero Ollama requests.
3. If the build fails and you can revise the plan using its recorded `message`, send `{"plan": {...}}` to `POST /agent/app_builder_agent/api/builds/{id}/restart`. This reuses the saved source. Poll the same job and return the recorded `message` if the revision fails.
4. When `phase` is `ready`, call `GET /agent/app_builder_agent/api/builds/{id}/verify`. Once it returns `{"ready":true}`, return the build status's `launch_path` on the connected client's AutoYou origin. For a previously verified app that is offline, send a bodyless `POST /agent/app_builder_agent/api/builds/{id}/restart` or open its launch page to recover it.

Use the same plan fields for the API or an `autoyou.app.json` file in the project. Supply `stack` (`python`, `node`, `go`, `rust`, `dotnet`, `java`, or `php`), `mode` (`web`, `static`, or `cli`), and the relevant `workdir`, `install`, `build`, `run`, `port`, `health_path`, `directory`, or `runtime_version`. For Node, `runtime_version` accepts `22`, `24`, or `26` and version pins within those series. Use argument arrays for commands and relative paths for directories. For web apps, use the documented server start command. Keep project execution inside App Builder.

For a source repair, include `edits` in the revised plan. Each edit supplies a project-relative `path`, a unique `before` fragment, and replacement `after` text. For example, use `{"path":"app.py","before":"from older_library import feature","after":"from newer_library import feature"}` in the array. A plan can apply up to three edits to existing source files or build manifests. App Builder applies the edits while packaging the isolated build.

For a published Linux image, use `stack: "container"`, `mode: "web"`, the documented internal HTTP `port`, and a `container` object with the public `reference`. The object can include private absolute data `mounts`, literal `environment` values, a non-root numeric `user`, and a `command` argument array. Use `generate_secrets` inside that object for supported app variables such as `APP_SECRET`. App Builder can read these settings from a Compose file or a README `docker run` quick start. Compose can declare managed SQL and Redis dependencies. On restart, App Builder reuses the verified digest and the app's private data and secrets.

For a GitHub or GitLab folder link, use paths relative to the linked folder. When that folder is part of a recognized Node or uv workspace or a Maven reactor, use paths relative to its workspace root and select the app with `workdir`.
If the full repository exceeds the import limits, App Builder retries the linked folder. That folder needs to contain the app's required source and build files.

For JavaScript commands using pnpm, Yarn, or Bun, set `package_manager` to the repository's exact pin, such as `pnpm@10.33.0`. Include the pin's checksum when the repository declares one. For a workspace, set `install_workdir` to the dependency installation directory when it differs from `workdir`. For example, use `"."` for installation at the repository root and `"apps/web"` to build and run the app.

For a JavaScript package with a declared `bin` entry, App Builder can verify `--help` and expose the command in a private form. In a supplied plan, set `mode` to `cli` and use a command such as `["node", "./bin/cli.mjs"]` for `run`. With Yarn, use `["yarn", "node", "./bin/cli.mjs"]` so dependencies resolve in Plug'n'Play projects.

For Python projects with `uv.lock`, use `["uv", "sync", "--locked", "--no-dev"]` for `install` and run `python` directly from the prepared environment. For an app in a uv workspace, add `"--package"` and the member's project name to `install`, set `install_workdir` to `"."`, and set `workdir` to the member directory.

For Python projects with `poetry.lock`, use `["poetry", "sync", "--only", "main", "--no-interaction", "--no-ansi"]` for `install` and run `python` directly from the prepared environment.

Set `native_toolchain` to `true` for a Python, Node, or Rust plan that needs Linux compilers or the development libraries bundled in the full Bookworm image. App Builder can also retry automatically when an install or build reports a missing native tool.

Set `auto_port` to `true` in a web plan when the app chooses its own listener. App Builder prefers the configured `port` and can verify one other port inside the app container.

Set `openapi_path` to the app's local schema endpoint when its published JSON schema uses a custom path. App Builder builds an operation form from a published schema when the app has an API entry point.

For a separate Node frontend, describe the API as the main web plan. Set `frontend` to a Node build with `workdir`, `install`, `build`, `directory`, and an `api_prefix` ending in `/`, such as `/api/`. Set `strip_prefix` when requests to `/api/health` should reach `/health` on the backend. Set `spa` if frontend routes fall back to `index.html`. The main plan's `health_path` is the backend route App Builder verifies through the mount.

If the backend serves the built frontend itself, set `frontend.target_directory` to its document root relative to the project root. App Builder copies the output there before backend setup. For a recognized FastAPI full-stack import with generated credentials, **Initial app login** in the launch page reveals the first login to the authenticated owner.

For repeatable migrations or other unattended setup, send `setup` as a list of up to four argument arrays. For example, `[["npm", "run", "db:migrate"]]` runs the project's migration script after the build and before the app opens. App Builder saves setup outputs with the verified build.

For persistent files, use `/data` or the `AUTOYOU_APP_DATA_DIR` environment variable. The `data_dirs` plan field can name any direct working-directory folders that should use this volume. The default folder names are `data`, `uploads`, and `instance`.

Use `services` for one SQL database and one Redis service. A plan can declare `[{"kind":"mysql","name":"db","version":"8.4"}]`, for example. SQL service kinds are `postgres`, `mysql`, and `mariadb`. App Builder supplies `DATABASE_URL` and `REDIS_URL` as applicable and keeps the data on the AutoYou computer. For connection options, set `connection_url` to the service's local URL without credentials, such as `redis://cache:6379/2`. Use an empty list to skip service discovery.

Go and Rust use `mode` `web` or `cli` and run `/work/.autoyou-app`. Set Go's `build` to `["go", "build", "-o", "/work/.autoyou-app", "."]`, adjusting the package argument as needed. Add `-mod=mod` after `build` if Go needs to complete missing checksums. Set Rust's `build` to `["cargo", "build", "--bin", "app"]` with the Cargo binary name. App Builder stages the Rust executable at the same launch path.

For .NET 10 or 11, set `workdir` to the application project's directory, use `dotnet restore` for `install`, and use `dotnet publish --no-restore --output /work/.autoyou-publish` for `build`. Use `["dotnet", "/work/.autoyou-publish/Example.dll"]` for `run` with the actual published DLL. App Builder passes the selected web port to ASP.NET Core.

For Maven with Java 17, 21, or 25, use `["mvn", "--batch-mode", "-DskipTests", "package"]` for `build`. Use `["java", "-jar", "target/.autoyou-app.jar"]` to let App Builder select an executable archive from the app working directory's `target` output. Name the actual archive in `run` when the build publishes elsewhere or produces several executables.

For PHP 8.2 through 8.5, use Composer to install dependencies. Set `directory` to the PHP document root and run `["apache2", "-f", "/etc/apache2/autoyou.conf", "-DFOREGROUND"]` for a website. For a command-line app, run `php` with the project entry file. With `framework` set to `laravel`, App Builder provides the app key and database. Set `setup` to `[["php", "artisan", "migrate", "--force", "--no-interaction"]]` and include `storage` in `data_dirs`. When the project defines an npm asset build, set `build` to `["npm", "run", "build"]`.
