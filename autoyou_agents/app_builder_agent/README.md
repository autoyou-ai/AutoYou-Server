# App Builder

App Builder follows the Website Builder install setting until the owner saves a separate choice for App Builder. Open **Website Apps > App Builder** from AutoYou on the host computer or from a paired owner device with the admin browser role. Ready-to-serve HTML sites open from their saved files without Docker or Ollama. Projects that run setup, build, or startup commands use a local Docker Engine 28 or newer in Linux container mode. When the selected engine is an installed Docker Desktop Linux engine, starting a build can launch Docker Desktop and wait for it to become ready. Recognized stacks can build without a model request. App Builder can use up to two local Ollama requests to plan an unknown layout and repair build errors. It prioritizes setup and run sections from long READMEs and uses a JSON schema for the plan. Internet Agent search, when enabled, receives a generic setup query without repository names or logs.

App Builder retries package registry connection failures once for each build component. The registry relay shares one connection budget across a host's public addresses, and npm uses short delays between fetch retries. A persistent failure reports how to restore container registry access and skips model repair.

If the AutoYou server already runs behind an outbound `HTTPS_PROXY`, the build relay uses that proxy for its supported package registries. Use an HTTP CONNECT endpoint reachable from the Docker engine without embedded credentials. `NO_PROXY` host exclusions retain a direct connection. The relay resolves and checks each registry address before requesting a tunnel, and the package client validates the registry's TLS certificate.

Paste a GitHub or GitLab URL for a repository, branch, tag, commit, or project folder within a repository. Standard source download links use the same ref and pinned dependency lookup. For folder links such as `https://github.com/owner/project/tree/main/examples/web` and GitLab directory downloads, App Builder imports the repository within its normal limits and selects the requested folder. It keeps the shared build files for declared Node and uv workspaces and Maven reactors, even when the linked app needs Ollama to plan its launch. Ollama uses the linked app's README for launch planning when available. Supplied plan paths are relative to the workspace or to the selected folder for a standalone project.

If the full GitHub or GitLab archive exceeds the import limits, App Builder retries the linked directory at a pinned commit. It retains inherited Git metadata for submodules and LFS files. A directory-only retry needs the app's required source and build files within the selected folder.

You can also paste a public HTTPS link that downloads a ZIP or TAR archive, including redirects and links without a file extension, or an absolute project folder on the server. Use the folder or archive upload for a project on another device. App Builder retries a dropped connection and can continue one interrupted upload when you reopen it on the same browser and paired computer. The browser keeps that pending transfer available for up to a day when local storage is available. App Builder saves the complete source on the server and publishes the verified result in the private **Website Apps** catalog. The job view has the launch link, build status, restart, and removal controls.

Repository links include GitHub and GitLab submodules at their recorded commits, including nested submodules. Public submodules work directly. Private submodules use the server's repository access configuration. Upload an initialized checkout for submodules hosted elsewhere. The downloaded modules count toward the same 256 MB and 12,000-entry project limits.

The importer can skip harness skill links whose targets are generated files inside an excluded dependency directory, such as a project's local virtual environment. It validates archive paths and keeps project execution inside the app runtime.

App Builder downloads tracked Git LFS files that the repository archive supplies as pointers. It uses the configured GitHub repository token to request download links for files in a private GitHub repository. It checks each file's size and SHA-256 at the saved commit before building, and counts the files toward the same project limits. For a custom LFS host, upload a checkout with its assets initialized.

To import private repositories by link, set `AUTOYOU_APP_BUILDER_GITHUB_TOKEN` or `AUTOYOU_APP_BUILDER_GITLAB_TOKEN` in the AutoYou server process environment and restart the server. Use a token scoped to the repositories to import. GitHub requires **Contents: read** and GitLab requires a token with read API access. App Builder first attempts the public download. It scopes authentication to the submitted repository's provider API and drops it on download redirects. A saved private checkout also works through folder or archive import.

Set `AUTOYOU_APP_BUILDER_SUBMODULE_ACCESS` to a JSON map from each permitted root repository URL to its permitted private dependency URLs, including nested dependencies. For example, `{"https://github.com/example/site":["https://gitlab.com/example/shared/widget","https://github.com/example/assets"]}` allows the site to import those two submodules using their respective provider tokens. Submit the site's usual URL in App Builder after setting the server environment. Each approved dependency opens at its recorded commit, with the same private access used for its pinned tree and Git LFS files when needed.

The job directory also contains the generated AutoYou agent package under `agent/`. Its launch tool resolves to the protected app on this computer. The generated Python comes from AutoYou's Agent Builder template. Once verified, an app also appears in the chat agent picker on owner devices with admin browser access. Selecting its command opens the app on the requesting paired device without a model call. Website Apps and the chat picker use the same protected launch path in packaged runtimes.

For a harness with access to the same AutoYou origin, import the [portable skill](website/frontend/assets/app-builder/SKILL.md). A running App Builder serves it at `/agent/app_builder_agent/assets/app-builder/SKILL.md`. The skill can request automatic setup or submit a plan prepared by the harness's own model. Its [archive upload guide](website/frontend/assets/app-builder/UPLOAD.md) covers resumable transfers from the harness's computer with an end-to-end SHA-256 check.

## Supported projects

- Static projects with an `index.html`, including GitHub Pages projects with `docs/index.html` and `docs/.nojekyll` and GitLab Pages projects that publish an existing site.
- Vite projects with a standard `vite build` command. App Builder uses `dist` or the declared `outDir` within the project and builds with relative asset URLs for the protected preview. When the project's `start` script specifies a production server, App Builder launches that server.
- For static builds with Vite 5 or later, App Builder connects React Router's `BrowserRouter` and `createBrowserRouter`, and Vue Router's `createWebHistory`, to the private preview path. It applies this during compilation while loading the project's existing Vite config. An existing build gets the router support when App Builder recompiles it from source.
- Astro projects with a standard `astro build` script. App Builder serves compiled static output from `dist` or the directory declared in `outDir`. For server output with the `@astrojs/node` standalone adapter, it launches the compiled Node entry point. A project can also declare its own production `start` script.
- Node 22, 24, and 26 HTTP apps with a `start` script. App Builder passes `HOST=0.0.0.0` and `PORT=8000` to the app.
- Single-stage Python and Node Dockerfiles with a supported base image, local `COPY` instructions that keep project paths, supported package install and build commands, an exec-form start command, and one app port. A Compose file can set the build context, launch command, internal port, and managed database dependencies. App Builder uses its private network for the resulting workload.
- Two-stage Dockerfiles that build a frontend in a supported Node image and copy the built directory into the default Nginx document root. App Builder runs the build and serves the specified output through the protected preview. A Compose file can supply the build context and map the default Nginx port.
- A public Linux image in a Compose file or one README `docker run` quick start with a declared HTTP port. A Compose deployment can include one managed SQL database and one Redis service. App Builder pulls the app image anonymously, uses its entrypoint as a non-root process on a private network, and generates credentials for declared services and recognized secret placeholders. A local HTTP health check in Compose guides verification. Restarts reuse the verified image digest, volumes, and secrets.
- Compose projects with that Node frontend and a separate supported Python or Node HTTP API. The frontend's Nginx site can specify a static root and one local API mount, such as `/api/`, targeting the API service's internal port. App Builder builds both parts, serves them through one protected URL, and saves the frontend output and backend snapshot for restart. The API can use the managed databases below. A successful preview requires an HTTP success at the mounted API root, a conventional health or schema route, or the plan's explicit health path. App Builder derives the routing from the Compose files and runs its own gateway configuration.
- Python 3.11 through 3.14 Flask and ASGI apps. App Builder recognizes FastAPI's `pyproject.toml` entrypoint, a local Python file passed to the FastAPI CLI, or a Uvicorn launch command documented in the README. It selects the runtime from `.python-version` or compatible project metadata when available.
- Streamlit dashboards with a local `streamlit run` command in the README or a conventional `streamlit_app.py`, `app.py`, or `main.py` that imports Streamlit. Interactive widgets, file uploads, and downloads work in the private preview. Each upload request can use up to 2 MiB including form data. App Builder reuses the project's Python environment on restart.
- The FastAPI full-stack template layout with a Bun/Vite workspace, a locked uv backend, and PostgreSQL. App Builder builds the frontend into the API's document root, runs the migrations and initial data setup, and generates a private first-owner password. Open **Initial app login** above the app to sign in. This uses the template's existing login and UI.
- Django apps with a standard `manage.py`. App Builder runs database migrations and supplies a local signing key. For a recognized Django Render Blueprint, it collects static assets and starts the project's ASGI app with Gunicorn inside AutoYou.
- Go web and command-line apps with `go.mod` and a main package at the root or a single command under `cmd/`.
- Rust web and command-line apps with a Cargo binary at the project root. Projects with multiple declared binaries can set Cargo's `default-run`.
- ASP.NET Core web apps and .NET 10 or 11 command-line projects. App Builder reads SDK-style project files, restores public NuGet dependencies, and saves the published app for restart. It honors a compatible SDK version pinned in `global.json`. In a repository with several runnable projects, document the intended app with `dotnet run --project` in the root README.
- Maven projects with Java 17, 21, or 25, including Spring Boot web apps and command-line apps with a declared main class. App Builder builds the selected project with Maven Central dependencies and saves its executable JAR or WAR. It can select an app from the root Maven reactor, including a module named with `mvn -pl` or `./mvnw --projects` in the README. Spring Boot APIs can publish their schema at `/v3/api-docs`.
- PHP 8.2 through 8.5 projects with an `index.php` in `public`, `web`, or the project root. App Builder installs Composer dependencies and serves the selected directory through Apache. Composer projects with one declared PHP executable use the generated command interface.
- Laravel apps with `artisan` and a PHP entry point. App Builder initializes a private application key and database and runs the migrations. It also builds frontend assets when the Laravel project declares an npm build script.
- HTTP APIs with a JSON entry point or a published OpenAPI or Swagger document. App Builder generates operation choices and fields for documented path parameters, query parameters, and JSON request bodies. The custom request form can also send requests to the app.
- Command-line tools with a working `--help` command. App Builder generates a website that accepts arguments and shows the output. It recognizes Python console commands declared in `pyproject.toml` and JavaScript commands declared under `bin` in `package.json`. A Node workspace can build the command before launch. If the package declares several distinct commands, App Builder selects the one matching the unscoped package name when available.

App Builder serves web projects in an origin-sandboxed frame through AutoYou's existing path proxy. Compiled static sites resolve relative assets from the HTML file the server actually returns, including index fallbacks when reloading a client-side route. Same-app WebSockets and server-sent events use that proxy, including on owner devices paired over WebRTC. HTTP session cookies, app bearer credentials, and a bounded browser-storage area are scoped to the current preview. A new launch starts a fresh browser session. Projects that require JavaScript-managed cookies, their own browser origin, service workers, external runtime services, or host devices need additional integration. Native code signing and Apple App Store or Google Play submission require their own deployment workflows. The Website Apps catalog provides the private client launch entry.

For an automatically detected web app, App Builder prefers the planned port and can verify a single different port opened by the app. It discovers the listener again after a restart. An app that listens on localhost opens through the protected preview using a relay on its private Docker network.

When a start command exits and the app reports a corrected invocation that adds options to that same command, App Builder retries it once inside the build container.

When a build error points to project code, App Builder can include a short excerpt in its local Ollama repair request. A repair can make up to three exact text replacements in existing source files or build manifests. App Builder packages the revised files in the isolated build and saves successful repairs for future restarts and rebuilds.

App Builder can start one PostgreSQL, MySQL, or MariaDB database and one Redis service on the app's private Docker network. It recognizes official service images referenced by Compose dependencies and PostgreSQL connections referenced by Render Blueprints. It generates credentials for the app's own database and provides `DATABASE_URL` and `REDIS_URL` as applicable. When a Compose app declares these URLs for its managed services, App Builder keeps options such as a PostgreSQL schema or a Redis database index and supplies the managed credentials. MySQL and MariaDB apps also receive `DB_HOST`, `DB_PORT`, `DB_DATABASE`, `DB_USERNAME`, and `DB_PASSWORD`. The services use separate data volumes and are checked before the app starts. App removal also removes those volumes.

JavaScript projects use their declared npm, pnpm, Yarn, or Bun version when the manifest pins it. App Builder also recognizes lockfiles and workspaces with one runnable app. It installs workspace dependencies from the root and runs the app from its directory. If the package manager reports a stale lockfile, App Builder retries once in its private build container. The original checkout keeps its lockfile.

If npm rejects a dependency because its Node engine requirement conflicts with the running version, App Builder can retry once with a compatible runtime before asking Ollama. The retry honors the project's engine constraints and pins in `.nvmrc` or `.node-version`.

Python projects with `uv.lock` use uv to install the locked dependencies, including local workspace packages. App Builder runs the app from the saved virtual environment. If uv reports that the lockfile needs an update, App Builder can refresh it in the isolated build and leave the submitted checkout intact. A cold restart reuses the installed environment.

Python projects with `poetry.lock` use Poetry to synchronize the main dependency group into the app's virtual environment. This includes projects with `package-mode = false`. App Builder can refresh a stale Poetry lockfile inside the build container. Verified restarts reuse the installed dependencies.

When a Python, Node, or Rust build reports a missing compiler or a supported development library, App Builder retries once with the matching full Bookworm image before considering an Ollama repair. This covers common requirements such as `make`, `pg_config`, Python for node-gyp, and OpenSSL headers. For supported Python and Node Dockerfiles, App Builder also recognizes standard `apt-get install` declarations for packages included in that image. The selected image and compiled files are saved for restart.

App Builder recognizes standalone Node README commands such as `pnpm run db:migrate` when the repository defines the script. It runs setup after dependency installation and compilation. The verified snapshot carries the selected package manager, installed dependencies, and setup outputs into ordinary restarts. When a managed data volume needs rebuilding, App Builder restores the setup from the saved project.

When a web project uses static assets from supported CDNs, App Builder saves eligible scripts, stylesheets, fonts, and images it finds in the entry page and project templates. The protected preview serves those copies, including supported relative URLs in stylesheets. Downloads use public HTTPS and are bounded by time, file count, and size. The preview uses the saved copies after a restart.

HTMX pages can swap HTML fragments and receive app events and navigation instructions through the protected preview. App Builder stages version-pinned HTMX and Hyperscript scripts referenced by their unpkg package URLs. App navigation stays under the current preview, and the app receives its own request URL.

Projects that run commands use unprivileged containers with resource limits. The build can reach the supported package registries through a restricted relay. The running app has its own isolated network. When the workload has stopped or cannot restart, App Builder restores its verified build and installed dependencies from the saved archive and images. It can rebuild from the saved source if restoration is unavailable. Both recovery paths retain the app's persistent data volumes.

A ready-to-serve site keeps its protected preview across AutoYou restarts. App Builder reads the published directory from the saved project snapshot and uses the same browser sandbox and cache for its public dependencies.

Web and command-line apps have a private Docker data volume at `/data`, available through `AUTOYOU_APP_DATA_DIR` and `DATA_DIR`. App Builder links `data`, `uploads`, and `instance` in the working directory to the volume and initializes each from the project on first use. An app's saved data survives workload replacement and an AutoYou restart on the same Docker engine. Other writable runtime files expire when the workload stops. Removing the app also removes its data volume. The volume uses the Docker engine's local disk space.

Go builds use the public Go module proxy and checksum database. Rust builds use crates.io. Go and Rust builds save the compiled executable in the prepared snapshot and use a separate compiler cache during the build. Dependencies from private module registries can be included in the submitted checkout as vendored dependencies.

.NET builds use Microsoft's Linux SDK images and the public NuGet package endpoints. Applications run from their published DLL and restart from the saved publish output. ASP.NET Core apps launched from the App Builder publish directory load configuration and generated static assets from that directory. An imported project can define local package sources for dependencies included in the checkout. For apps with no homepage, App Builder checks the standard ASP.NET Core and Swashbuckle OpenAPI routes to generate the operation form.

Maven builds use the official Maven image with Eclipse Temurin and reach Maven Central through the build relay. App Builder looks for an executable archive in the selected project's `target` directory and prefers a single repackaged Spring Boot archive when the project also produces a thin JAR. The protected preview starts from the saved archive after a restart.

PHP builds use Composer in the same PHP version as the Apache runtime. The build relay serves public dependencies from Packagist, GitHub, and npm. Laravel asset builds can fetch Bunny Fonts and Google Fonts through this relay. Laravel uses a persistent SQLite file by default and can use the managed SQL database declared by its project. The private signing key and `storage` directory let Laravel reopen its saved data after a restart.

In WSL, App Builder uses a configured local Docker engine. When the default Linux socket is absent, it can use Docker Desktop through the Windows Docker CLI on the distro's `PATH`. This requires Docker Desktop to publish loopback ports that the distro can reach. If the app relay is unreachable, enable the distro under **Settings > Resources > WSL Integration** or use a Docker engine inside the distro. [Docker Desktop WSL guide](https://docs.docker.com/desktop/features/wsl/#enable-docker-in-a-wsl-2-distribution)

If WSL cannot connect to a public HTTPS archive or browser dependency, App Builder can retry through Windows `curl.exe` on the distro's `PATH`. The retry uses validated public IP addresses and verifies TLS for the original hostname. Archive redirects and download limits apply to both paths.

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

Add `autoyou.app.json` at the project root when the app uses unusual directories, startup commands, or ports. Commands are argument arrays run inside the selected container. An explicit plan for a Python HTTP app can be as simple as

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

`mode` can be `web`, `static`, or `cli`. Use `build` when a separate build command is needed. For `static`, set `directory` to the directory containing the built `index.html`, relative to `workdir`, and omit `run`. App Builder checks the web entry page before adding the app to Website Apps. For `cli`, set the fixed command in `run`.

Set `auto_port` to `true` in a web plan when the app selects its own port. App Builder passes the planned `port` in the environment and can use the app's single other listener.

Use `openapi_path` if the app publishes its API schema at a custom local path, such as `/schema/v1.json`. App Builder recognizes literal FastAPI schema paths and can also discover schemas at `/openapi.json` and `/swagger.json`. Generated requests use the app's protected preview route.

Use `setup` for up to four argument arrays that run after installation and build, such as `[["python", "manage.py", "migrate", "--noinput"]]`. Use repeatable commands that can run unattended in the app container.

Use `data_dirs` to specify different persistent folders for an app. Each entry is a folder name directly under the working directory. Use an empty list for an app that uses `/data` directly or manages its own working-directory layout.

Use `services` to declare database dependencies. Each entry has a `kind` of `postgres`, `mysql`, `mariadb`, or `redis` and may set its local `name` and `version`. SQL services also accept a `database` and a `user`. Set `connection_url` to a local URL such as `redis://cache:6379/2` to preserve its connection options with managed credentials. Supported versions are PostgreSQL 14 through 18, MySQL 8.0 and 8.4, MariaDB 10.11, 11.4, and 11.8, and Redis 7 and 8. Use an empty list to override discovery.

Use `runtime_version` to select Python 3.11 through 3.14, Node 22, 24, or 26, Go 1.26 or 1.27, Rust 1.99 or 1.100, or Java 17, 21, or 25. App Builder recognizes supported versions in `.python-version`, `.nvmrc`, `.node-version`, `go.mod`, Rust toolchain files, and Maven compiler properties. Node plans also accept exact versions within those supported major releases. Automatic Node builds check npm engine ranges from the project and workspace, preserve version-file pins, and consult the Node release index for ranges that need an older patch or minor release.

Set `native_toolchain` to `true` on a Python, Node, or Rust plan when the build requires the compiler and development libraries in the full Bookworm image. App Builder can also select this image automatically when it recognizes a missing native build tool.

Use `package_manager` to pin a Node package manager in a supplied plan, such as `pnpm@10.33.0`. pnpm and Yarn commands require this field. An integrity hash in the pin is verified during installation. Use `install_workdir` when a workspace needs dependency installation from a different directory. Both paths are relative to the project root.

For a Python plan with `uv.lock`, use `["uv", "sync", "--locked", "--no-dev"]` for `install` and `python` as the first argument in `run`. For a uv workspace member, add `"--package"` and the member's project name to `install`, set `install_workdir` to `"."`, and use the member directory as `workdir`.

For a Python plan with `poetry.lock`, use `["poetry", "sync", "--only", "main", "--no-interaction", "--no-ansi"]` for `install`. Use `python` as the first argument in `run` to use the prepared environment directly.

Go and Rust plans use `mode` `web` or `cli` and put `/work/.autoyou-app` first in `run`. For Go, set `build` to an array such as `["go", "build", "-o", "/work/.autoyou-app", "."]`. For Rust, use `["cargo", "build", "--bin", "app"]` with the project's binary name. App Builder copies the Cargo executable into the launch path.

For Maven, set `stack` to `java` and use `["mvn", "--batch-mode", "-DskipTests", "package"]` for `build`. Set `run` to `["java", "-jar", "target/.autoyou-app.jar"]` to use automatic archive selection, or specify the project's actual archive path in that command. Use `workdir` for the app module when the executable resides in a subdirectory.

For PHP, set `stack` to `php` and use `["composer", "install", "--no-interaction", "--prefer-dist", "--no-dev"]` when the app has Composer dependencies. A web plan sets `directory` to the document root within `workdir` and runs `["apache2", "-f", "/etc/apache2/autoyou.conf", "-DFOREGROUND"]`. A CLI plan runs `php` with the project entry file. For Laravel, set `framework` to `laravel`, include `storage` in `data_dirs`, and use `["php", "artisan", "migrate", "--force", "--no-interaction"]` as a setup command. Use `["npm", "run", "build"]` in `build` when the app has that asset script.

For a public image, set `stack` to `container`, `mode` to `web`, and `port` to the app's internal HTTP port. Set `container.reference` to the public image name and optional tag or digest. The `container` object also accepts `mounts` for private absolute data directories, `environment` for literal settings, `user` for a non-root numeric UID and GID, and `command` for arguments that override the image's default command. Use `container.generate_secrets` to request saved random values for fields such as `APP_SECRET` and `TWO_FACTOR_ENCRYPTION_KEY`. Declare managed databases or Redis in `services`. The image needs to serve through a URL prefix with a read-only root filesystem.

For a separately built Node frontend, use the API as the main web plan and add a `frontend` object.

```json
{
  "workdir": "frontend",
  "install": ["npm", "ci"],
  "build": ["npm", "run", "build"],
  "directory": "dist",
  "api_prefix": "/api/",
  "strip_prefix": true,
  "spa": true
}
```

The frontend makes requests to the same origin under `api_prefix`. With `strip_prefix` enabled, a request to `/api/health` reaches `/health` on the backend. Set the parent plan's `health_path` to the reachable backend path, such as `/health` for this example. Set `spa` to serve `index.html` for frontend routes without a matching file.

For a backend that serves the built frontend itself, set `frontend.target_directory` to the application's document root relative to the project root. The runner copies the frontend output there before backend setup, and the backend serves both the UI and the API.

An authenticated owner harness can send the complete build plan as `plan` in its project submission or in a restart request for a failed build. App Builder checks the plan against the saved project and verifies the running result before adding it to Website Apps. A supplied plan uses zero local model requests.
