from __future__ import annotations

import hashlib
import json
import os
import pwd
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.payload import KernelPayload
from ds5bridge_steamos.platform import CommandPaths, HostFacts


def write_json(path: Path, value: object) -> str:
    encoded = (json.dumps(value, sort_keys=True) + "\n").encode()
    path.write_bytes(encoded)
    return hashlib.sha256(encoded).hexdigest()


class PayloadTests(unittest.TestCase):
    def test_payload_resolves_current_kernel_without_a_target_table(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            plugin = Path(temporary) / "plugin"
            runtime = Path(temporary) / "runtime"
            payload = plugin / "payload/kernel"
            config = plugin / "config"
            payload.mkdir(parents=True)
            config.mkdir()
            source_archive = payload / "source.tar.zst"
            source_archive.write_bytes(b"source")
            source_digest = hashlib.sha256(b"source").hexdigest()
            builder_archive = {
                "file": "builder.tar.zst",
                "format": "oci-archive.zst",
                "sha256": "1" * 64,
                "size": 123,
                "uncompressed_sha256": "2" * 64,
                "uncompressed_size": 456,
            }
            builder = {
                "provider": "steamos",
                "architecture": "x86_64",
                "release_tag": "kernel-local-build-builder-test",
                "archive": builder_archive,
                "base_image": "example.test/base@sha256:" + "3" * 64,
                "context_sha256": "4" * 64,
                "holo_keyring_sha256": "5" * 64,
                "holo_keyring_url": "https://steamdeck-packages.steamos.cloud/keyring",
                "image": "localhost/ds5bridge-steamos-builder:" + "4" * 16,
            }
            plan = {
                "schema": 3,
                "repository": "owner/kernel",
                "release_tag": "kernel-local-build-source-test",
                "source": {
                    "revision": "6" * 40,
                    "date_epoch": 123,
                    "archive": {
                        "file": "source.tar.zst",
                        "format": "tar.zst",
                        "root": "ds5bridge-kernel",
                        "sha256": source_digest,
                        "size": len(b"source"),
                    },
                },
                "builders": [builder],
            }
            plan_digest = write_json(payload / "plan.json", plan)
            descriptor = dict(builder, schema=1, repository="owner/kernel", source_revision="6" * 40)
            descriptor_digest = write_json(payload / "builder.json", descriptor)
            pin = {
                "schema": 1,
                "repository": "owner/kernel",
                "source": {
                    "release_tag": plan["release_tag"],
                    "revision": "6" * 40,
                    "plan_file": "plan.json",
                    "plan_sha256": plan_digest,
                    "archive_file": "source.tar.zst",
                    "archive_sha256": source_digest,
                    "archive_size": len(b"source"),
                },
                "builder": {
                    "release_tag": builder["release_tag"],
                    "descriptor_file": "builder.json",
                    "descriptor_sha256": descriptor_digest,
                    "archive_file": builder_archive["file"],
                    "archive_sha256": builder_archive["sha256"],
                    "archive_size": builder_archive["size"],
                    "uncompressed_sha256": builder_archive["uncompressed_sha256"],
                    "uncompressed_size": builder_archive["uncompressed_size"],
                    "image": builder["image"],
                    "context_sha256": builder["context_sha256"],
                },
            }
            write_json(config / "kernel-source.json", pin)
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
            resolved = KernelPayload.load(plugin, runtime).resolve(host)
            self.assertEqual(resolved.kernel_release, "6.16.12-test")
            self.assertTrue(resolved.id.startswith("local-x86_64-"))


if __name__ == "__main__":
    unittest.main()
