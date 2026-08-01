import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ds5bridge_steamos.builder import BUILD_STAGES, LocalBuilder, normalize_image_id
from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.modules import ModuleStore
from ds5bridge_steamos.platform import CommandPaths, HostFacts
from ds5bridge_steamos.runner import CommandResult
from ds5bridge_steamos.task import TaskStore


class InspectRunner:
    async def run(self, _: list[str], **__: object) -> CommandResult:
        return CommandResult(
            json.dumps(
                [
                    {
                        "Id": "c" * 64,
                        "Labels": {
                            "org.ds5bridge.local-build-provider": "steamos",
                            "org.ds5bridge.builder-context-sha256": "b" * 64,
                            "org.ds5bridge.source-revision": "2" * 40,
                        },
                    }
                ]
            ),
            "",
        )


class InvalidPayload:
    def resolve(self, _: HostFacts) -> object:
        return object()

    def validate(self) -> None:
        raise PluginError("invalid_payload", "payload test failure")


class BuilderTests(unittest.TestCase):
    def test_normalize_image_id_accepts_podman_bare_digest(self) -> None:
        digest = "a" * 64
        self.assertEqual(normalize_image_id(digest), f"sha256:{digest}")

    def test_normalize_image_id_accepts_prefixed_digest(self) -> None:
        digest = "b" * 64
        self.assertEqual(normalize_image_id(f"sha256:{digest}"), f"sha256:{digest}")

    def test_normalize_image_id_rejects_non_sha256_values(self) -> None:
        self.assertIsNone(normalize_image_id("abc"))
        self.assertIsNone(normalize_image_id("g" * 64))
        self.assertIsNone(normalize_image_id(None))


class BuilderInspectTests(unittest.IsolatedAsyncioTestCase):
    async def test_builder_uses_descriptor_revision_not_kernel_source_revision(self) -> None:
        payload = SimpleNamespace(
            pin={
                "source": {"revision": "1" * 40},
                "builder": {
                    "image": "localhost/ds5bridge-builder:test",
                    "context_sha256": "b" * 64,
                },
            },
            builder={"source_revision": "2" * 40},
        )
        builder = LocalBuilder(
            Path("/tmp/runtime"),
            payload,
            InspectRunner(),
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(),
        )
        account_uid = os.getuid()
        account_gid = os.getgid()
        host = HostFacts(
            architecture="x86_64",
            kernel_release="test",
            kernel_package="linux-test",
            kernel_version="1-1",
            headers_package="linux-test-headers",
            headers_version="1-1",
            repository_suffix="test",
            build_user="deck",
            build_uid=account_uid,
            build_gid=account_gid,
            build_home="/tmp",
            runtime_dir="/tmp",
            commands=CommandPaths(),
        )
        inspected = await builder._inspect_builder(host)
        self.assertEqual(
            inspected,
            (
                f"sha256:{'c' * 64}",
                {
                    "org.ds5bridge.local-build-provider": "steamos",
                    "org.ds5bridge.builder-context-sha256": "b" * 64,
                    "org.ds5bridge.source-revision": "2" * 40,
                },
            ),
        )

    async def test_cleanup_does_not_hide_the_failed_build_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            task = TaskStore(runtime / "task.json")
            builder = LocalBuilder(
                runtime,
                InvalidPayload(),
                InspectRunner(),
                task,
                ModuleStore(runtime),
                SimpleNamespace(),
            )
            task_id = task.begin("build_validate", BUILD_STAGES, "开始")
            with self.assertRaisesRegex(PluginError, "payload test failure"):
                await builder.build_and_activate(
                    HostFacts(
                        architecture="x86_64",
                        kernel_release="test",
                        kernel_package="linux-test",
                        kernel_version="1-1",
                        headers_package="linux-test-headers",
                        headers_version="1-1",
                        repository_suffix="test",
                        build_user="deck",
                        build_uid=os.getuid(),
                        build_gid=os.getgid(),
                        build_home="/tmp",
                        runtime_dir="/tmp",
                        commands=CommandPaths(),
                    ),
                    task_id,
                )
            self.assertEqual(task.snapshot["stage"], "verify_payload")
