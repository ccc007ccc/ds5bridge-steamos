from __future__ import annotations

import hashlib
import json
import os
import pwd
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.payload import KernelPayload
from ds5bridge_steamos.platform import CommandPaths, HostFacts


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def pin(source_digest: str, source_size: int) -> dict[str, object]:
    return {
        "schema": 2,
        "source": {
            "repository": "owner/kernel",
            "revision": "6" * 40,
            "date_epoch": 123,
            "archive": {
                "file": "ds5bridge-kernel-source.tar.zst",
                "format": "tar.zst",
                "root": "ds5bridge-kernel",
                "sha256": source_digest,
                "size": source_size,
            },
        },
        "builder": {
            "repository": "owner/steamos",
            "tag": "steamos-toolchain-test",
            "architecture": "x86_64",
            "image": "localhost/ds5bridge-steamos-builder:" + "4" * 16,
            "base_image": "example.test/base@sha256:" + "3" * 64,
            "context_sha256": "4" * 64,
            "archive": {
                "file": "ds5bridge-steamos-builder-x86_64.oci.tar.zst",
                "format": "oci-archive.zst",
                "sha256": "1" * 64,
                "size": 123,
            },
        },
    }


class PayloadTests(unittest.TestCase):
    def test_bundled_source_resolves_current_kernel_without_remote_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            plugin = Path(temporary) / "plugin"
            runtime = Path(temporary) / "runtime"
            payload_root = plugin / "payload/kernel"
            config = plugin / "config"
            payload_root.mkdir(parents=True)
            config.mkdir()
            source = b"source"
            source_archive = payload_root / "ds5bridge-kernel-source.tar.zst"
            source_archive.write_bytes(source)
            source_digest = hashlib.sha256(source).hexdigest()
            write_json(config / "kernel-source.json", pin(source_digest, len(source)))

            account = pwd.getpwuid(os.getuid())
            host = HostFacts(
                architecture="x86_64",
                kernel_release="6.16.12-test",
                kernel_package="linux-test",
                kernel_version="6.16.12-1",
                headers_package="linux-test-headers",
                headers_version="6.16.12-1",
                repository_suffix="3.8",
                build_user=account.pw_name,
                build_uid=account.pw_uid,
                build_gid=account.pw_gid,
                build_home=account.pw_dir,
                runtime_dir=f"/run/user/{account.pw_uid}",
                commands=CommandPaths(),
            )
            payload = KernelPayload.load(plugin, runtime)
            resolved = payload.resolve(host)

            self.assertEqual(resolved.kernel_release, "6.16.12-test")
            self.assertTrue(resolved.id.startswith("local-x86_64-"))
            self.assertEqual(
                payload.builder_url,
                "https://github.com/owner/steamos/releases/download/"
                "steamos-toolchain-test/ds5bridge-steamos-builder-x86_64.oci.tar.zst",
            )
            self.assertFalse((payload_root / "ds5bridge-local-build-plan.json").exists())
            self.assertFalse((payload_root / "ds5bridge-steamos-builder.json").exists())

    def test_bundled_source_hash_is_mandatory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            plugin = Path(temporary) / "plugin"
            payload_root = plugin / "payload/kernel"
            config = plugin / "config"
            payload_root.mkdir(parents=True)
            config.mkdir()
            source = payload_root / "ds5bridge-kernel-source.tar.zst"
            source.write_bytes(b"changed")
            write_json(config / "kernel-source.json", pin("0" * 64, len(b"changed")))

            with self.assertRaisesRegex(PluginError, "校验失败"):
                KernelPayload.load(plugin, Path(temporary) / "runtime")


if __name__ == "__main__":
    unittest.main()
