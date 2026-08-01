# DS5Bridge for SteamOS

`ds5bridge-steamos` is the SteamOS downstream product for DS5Bridge. It is a
root Decky Loader plugin that prepares the kernel modules locally, loads them,
and removes every owned module artifact when Decky uninstalls the plugin.

The first release deliberately has a narrow scope:

- SteamOS only;
- local kernel-module builds only;
- persistent, recoverable task progress;
- transactional install and update;
- explicit module-file deletion;
- complete `_uninstall` cleanup through Decky Loader.

There is no DS5Bridge systemd service and no separately updated backend. Decky
loads the Python backend, and every executable or source payload belongs to the
plugin package. Prebuilt module downloads and controller/audio settings are out
of scope until the local-build lifecycle is reliable.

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
  pnpm test &&
  pnpm build &&
  python3 -m unittest discover -s tests -v
'
```

The license is MIT; bundled kernel source retains its upstream SPDX licenses.

