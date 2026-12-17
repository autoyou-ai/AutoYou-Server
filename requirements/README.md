# Dependency profiles and advisory checks

The `.txt` files select dependencies. They do not certify security or determine
the license of third-party packages. Installation executes code from selected
package sources with the installer's permissions.

## Launcher profiles

`run_autoyou.sh` and `run_autoyou.bat` call `scripts/bootstrap_autoyou.py`, which installs the
components of the selected `--profile` (default `recommended`). Profiles are cumulative. The
launchers always add `internet`, and add `voice` when it installs (setup continues without it).
`--with <component>` adds a component, `--without <component>` removes one.

| Profile       | Components                                                                  |
| ------------- | --------------------------------------------------------------------------- |
| `base`        | `base`                                                                      |
| `local`       | `base`, `local-llm`                                                         |
| `recommended` | `base`, `local-llm`, `messaging`, `bluetooth`                               |
| `full`        | `recommended` plus `voice`, `internet`, `desktop-automation`                |
| `training-full` | `full` plus `tuning`                                                      |

Packaging scripts use additional internal profile names (`binary-default`, `source-full`,
`connector-full`, `cloud`); prefer the profiles above for source installs.

## Components and files

| Component            | File                       | Provides                                                             |
| -------------------- | -------------------------- | -------------------------------------------------------------------- |
| `base`               | `base.txt`                 | Admin console, encrypted config, WebRTC, cloud AI path, page service |
| `local-llm`          | `local-llm.txt`            | Ollama client, offline intent routing, Hugging Face model library    |
| `messaging`          | `messaging.txt`            | Telegram, Signal, and WhatsApp transports                            |
| `bluetooth`          | `bluetooth.txt`            | Bluetooth Pair transport                                             |
| `voice`              | `voice.txt`                | Realtime speech-to-text, text-to-speech, and call media              |
| `internet`           | `internet.txt`             | Browser-backed Internet agent (Playwright)                           |
| `desktop-automation` | `desktop-automation.txt`   | Screenshots, mouse, keyboard, and window automation                  |
| `tuning`             | `tuning.txt`               | Local fine-tuning and experimentation stack                          |

Without `local-llm`, the bootstrap warns that local model support is missing; configure a cloud
provider before expecting replies.

Other files:

- `full.txt` composes every runtime component; `training-full.txt` adds `tuning.txt`.
- `binary-default.txt` selects the native package profile. It uses
  `speech-transcription.txt` (Faster Whisper only) instead of the full voice stack.
- `server-macos.txt` is the macOS native package's Nuitka-compatible runtime set.
- `voice-clone.txt` is installed by `scripts/install_voice_clone_runtime.py` into a separate
  environment for the custom-voice TTS provider, never into the server environment.
- `realtimestt-runtime.txt` pins the separately installed RealtimeSTT package. Its installer uses
  `--no-deps` and adjusts installed dependency metadata.
- `cognee.txt` adds the optional graph/vector memory backend from upstream Git sources pinned to
  full commit IDs.
- `test.txt` and `e2e.txt` are development dependencies.
- `locked.txt` contains exact releases and hashes from a Windows x64 Python 3.13 resolution.
  Python 3.11 uses `locked-py311.txt` to replace the five incompatible pins and their hashes.
  Rerun the command in each lock's header to refresh it. Bootstrap uses the Python version
  of the server virtual environment. Run the constraints generator with the target Python.
- `advisory-decisions.json` records reviewed advisory decisions used by the advisory check below.

Bootstrap and build paths derive version constraints from the lock. Constraints alone
discard hashes, extras, and markers. The source bootstrap also checks package hashes
against the lock when planning verified installs. Build tools, some optional packages,
and separate installers have additional dependency paths. An operator can also override lock usage.

Because the launchers add components and `--with`/`--without` change them, a profile name alone
is not an inventory of what was installed.

## Reproduce the manifest advisory check

This standard-library script queries PyPI's release-specific advisory API.
It sends public package names and versions, installs no packages, and writes
the requested report:

```bash
python scripts/audit_dependency_advisories.py --all-manifests --include-minimums --output build/dependency-advisories.json
```

Run it from the repository root. Without `--all-manifests`, only the lock is
checked. A nonzero exit indicates an advisory or lookup error. A minimum-version
check examines the declared floor, not every release allowed by a range.
Unpinned requirements and Git sources are reported as skipped, not clean.

The dated [dependency review](../docs/security/dependency-audit.md) records
scope and unresolved items. Advisory information changes; rerun at release time.

## Release and source integrity

For each supported platform/profile, resolve dependencies in an isolated build
environment, retain the exact resolved inventory and artifact hashes, review
advisories and upstream changes, and inspect the resulting package. Generate
an artifact SBOM from that resolved inventory. A manifest-derived SBOM is a
declaration of intended dependencies, not proof of bundled versions.

Keep publishing credentials and production secrets out of dependency-install
jobs. Use minimally privileged CI, review dependency changes, and verify
upstream sources. Hashes identify artifacts but do not prove that an upstream
artifact is benign. Public source and SBOMs aid inspection without granting
repository write access.

## Known scope limits

The shared lock does not cover every optional or platform-only dependency.
In particular, the Intel macOS voice/full NumPy constraint conflicts with the
shared lock, and the selected Torch, torchaudio, and Numba versions have no
macOS x86_64 wheels in the reviewed PyPI metadata. That optional profile is
not validated for Intel macOS; removing one constraint does not resolve its
native dependency requirements. See the dated review for the exact scope.
No successful full platform build or complete optional dependency closure is
implied by a manifest advisory check.

Report suspected vulnerabilities privately under [SECURITY.md](../SECURITY.md).
Third-party notice, source-offer, and relinking duties remain separate from
dependency security.
