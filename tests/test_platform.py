from __future__ import annotations

import os
import pwd
import subprocess
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.platform import (
    CommandPaths,
    ProbePaths,
    parse_os_release,
    parse_repository_suffix,
    probe_host,
)


class PlatformTests(unittest.TestCase):
    def test_parsers_accept_current_steamos_shape(self) -> None:
        self.assertEqual(parse_os_release('ID=steamos\nNAME="SteamOS"\n')["ID"], "steamos")
        self.assertEqual(
            parse_repository_suffix("[jupiter-3.8]\n[holo-3.8]\n[core-3.8]\n"),
            "3.8",
        )

    def test_repository_suffix_must_be_unambiguous(self) -> None:
        with self.assertRaises(PluginError):
            parse_repository_suffix("[jupiter-3.8]\n[holo-3.9]\n")

    def test_probe_resolves_running_kernel_headers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            release = "6.16.12-test"
            paths = ProbePaths(
                os_release=root / "os-release",
                kernel_release=root / "osrelease",
                modules_root=root / "modules",
                pacman_conf=root / "pacman.conf",
                user_runtime_root=root / "run-user",
                commands=CommandPaths(**{
                    name: root / name for name in CommandPaths.__dataclass_fields__
                }),
            )
            paths.os_release.write_text("ID=steamos\n", encoding="utf-8")
            paths.kernel_release.write_text(release, encoding="utf-8")
            (paths.modules_root / release).mkdir(parents=True)
            (paths.modules_root / release / "pkgbase").write_text("linux-test\n", encoding="utf-8")
            paths.pacman_conf.write_text("[jupiter-3.8]\n[holo-3.8]\n", encoding="utf-8")
            for executable in vars(paths.commands).values():
                executable.write_text("#!/bin/sh\n", encoding="utf-8")
                executable.chmod(0o755)
            account = pwd.getpwuid(os.getuid())

            def run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(arguments, 0, "linux-test 6.16.12-1\n", "")

            (paths.user_runtime_root / str(account.pw_uid)).mkdir(parents=True)
            facts = probe_host(
                account.pw_name,
                account.pw_dir,
                paths=paths,
                architecture="x86_64",
                trusted_uid=os.getuid(),
                run=run,
            )
            self.assertEqual(facts.headers_package, "linux-test-headers")
            self.assertEqual(facts.headers_version, "6.16.12-1")


if __name__ == "__main__":
    unittest.main()
