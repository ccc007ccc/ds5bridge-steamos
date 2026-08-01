# Repository instructions

- The host is immutable SteamOS.
- Run builds, tests, package installation and `gh` inside the `dev` distrobox.
- Do not install development tools on the host.
- Do not load or unload kernel modules during ordinary automated tests.
- Keep this repository SteamOS-specific; shared runtime and kernel behavior
  belongs in the upstream repositories.

