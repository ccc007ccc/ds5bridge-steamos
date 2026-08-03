# DS5Bridge for SteamOS

`ds5bridge-steamos` is the SteamOS downstream product for DS5Bridge. It is a
root Decky Loader plugin that builds the kernel modules locally, supervises the
bundled runtime and BlueZ hook, and exposes the complete runtime control surface.

The current release deliberately has a narrow platform scope:

- SteamOS only;
- local kernel-module builds only;
- persistent, recoverable task progress;
- state-driven Quick Access status with a full-screen advanced interface;
- one transactional switch for modules, the BlueZ hook and runtime;
- controller, feedback, audio and microphone controls from protocol 20;
- transactional install and update;
- explicit module-file deletion;
- complete cleanup when Decky Loader removes the plugin, including forced shutdowns.

There is no DS5Bridge systemd service and no separately updated backend. Decky
loads the Python backend and directly supervises the foreground runtime. The
only systemd integration is an ephemeral `/run` drop-in for SteamOS's existing
`bluetooth.service`, because an `LD_PRELOAD` hook must be present when BlueZ
starts. The verified runtime ELF and hook execute from short-lived `/run`
snapshots so Decky can replace the plugin package without writing over a mapped
file. They still belong to the same plugin package and have no separate update
path. Prebuilt module downloads remain out of scope.

`ds5bridge-kernel` publishes source only and has no module Release. During
packaging this repository creates a deterministic archive directly from one
pinned kernel-source commit and bundles that small archive in the plugin. Every
SteamOS machine builds modules for its own complete running kernel. The larger
SteamOS toolchain image is a downstream asset, downloaded once and reused from
the user's rootless Podman cache; it never contains a prebuilt DS5Bridge module.

The authoritative design is documented in:

- [Architecture](docs/ARCHITECTURE.zh-CN.md)
- [User flow](docs/USER_FLOW.zh-CN.md)
- [Task model](docs/TASK_MODEL.zh-CN.md)

The shared runtime and kernel sources remain in their own repositories:

- <https://github.com/ccc007ccc/ds5bridge-runtime>
- <https://github.com/ccc007ccc/ds5bridge-kernel>

## Development

The SteamOS host is immutable. Build and test inside the `dev` distrobox:

```sh
distrobox enter dev -- bash -lc '
  pnpm install --frozen-lockfile &&
  pnpm verify &&
  pnpm package
'
```

`pnpm package` archives the pinned sibling `ds5bridge-kernel` commit, verifies
and stages the runtime payload, builds the Decky frontend, and writes
`out/ds5bridge-steamos-<version>.zip`. Ordinary tests and the manual local-build
integration test never load or unload host modules.

To exercise the real SteamOS builder without loading modules:

```sh
distrobox enter dev -- distrobox-host-exec env \
  PYTHONPATH=/home/deck/Code/Steam/ds5bridge-steamos/py_modules \
  python3 /home/deck/Code/Steam/ds5bridge-steamos/scripts/test-local-build.py \
  --execute --keep --runtime-dir /tmp/ds5bridge-steamos-integration-runtime
```

The license is MIT; bundled kernel source retains its upstream SPDX licenses.
