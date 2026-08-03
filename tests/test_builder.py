import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ds5bridge_steamos.builder import (
    BUILD_STAGES,
    MINIMUM_FREE_BYTES,
    LocalBuilder,
    normalize_image_id,
)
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


class OwnedImagesRunner:
    def __init__(self, images: list[str]) -> None:
        self.images = images
        self.removed: list[str] = []
        self.list_arguments: list[str] | None = None

    async def run(self, arguments: list[str], **__: object) -> CommandResult:
        operation = arguments[arguments.index("image") + 1]
        if operation == "list":
            self.list_arguments = arguments
            return CommandResult("".join(f"{image}\n" for image in self.images), "")
        if operation == "rm":
            self.removed.append(arguments[-1])
            return CommandResult("", "")
        raise AssertionError(arguments)


class CaptureRunner:
    def __init__(self) -> None:
        self.arguments: list[str] | None = None

    async def run(self, arguments: list[str], **__: object) -> CommandResult:
        self.arguments = arguments
        raise PluginError("captured", "captured")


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
    @staticmethod
    def host() -> HostFacts:
        return HostFacts(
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
        )

    async def test_builder_reuse_is_independent_of_kernel_source_revision(self) -> None:
        payload = SimpleNamespace(
            pin={
                "source": {"revision": "1" * 40},
                "builder": {
                    "image": "localhost/ds5bridge-builder:test",
                    "context_sha256": "b" * 64,
                },
            },
        )
        builder = LocalBuilder(
            Path("/tmp/runtime"),
            payload,
            InspectRunner(),
            SimpleNamespace(),
            SimpleNamespace(),
            SimpleNamespace(),
        )
        inspected = await builder._inspect_builder(self.host())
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

    async def test_stale_builder_cleanup_keeps_only_the_current_image(self) -> None:
        current = f"sha256:{'a' * 64}"
        stale = f"sha256:{'b' * 64}"
        runner = OwnedImagesRunner([current, stale, stale])
        messages: list[str] = []
        builder = LocalBuilder(
            Path("/tmp/runtime"),
            SimpleNamespace(),
            runner,
            SimpleNamespace(log=messages.append),
            SimpleNamespace(),
            SimpleNamespace(),
        )

        await builder._remove_owned_builder_images(self.host(), keep=current, strict=False)

        self.assertEqual(runner.removed, [stale])
        self.assertIsNotNone(runner.list_arguments)
        self.assertIn("label=org.ds5bridge.local-build-provider=steamos", runner.list_arguments)
        self.assertIn("reference=localhost/ds5bridge-steamos-builder:*", runner.list_arguments)

    async def test_compile_executes_the_script_from_bundled_source(self) -> None:
        runner = CaptureRunner()
        builder = LocalBuilder(
            Path("/tmp/runtime"),
            SimpleNamespace(),
            runner,
            SimpleNamespace(log=lambda _: None),
            SimpleNamespace(),
            SimpleNamespace(),
        )
        target = SimpleNamespace(
            id="local-test",
            kernel_release="test",
            kernel_package="linux-test",
            kernel_version="1-1",
            headers_package="linux-test-headers",
            headers_version="1-1",
            architecture="x86_64",
            lock_sha256="1" * 64,
            builder_base_image="example.test/base@sha256:" + "2" * 64,
            builder_context_sha256="3" * 64,
            source_revision="4" * 40,
            source_date_epoch=123,
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaisesRegex(PluginError, "captured"):
                await builder._compile(
                    self.host(),
                    target,
                    "sha256:" + "5" * 64,
                    root / "source",
                    root / "headers",
                    {"sha256": "6" * 64},
                    root,
                    "a",
                )

        self.assertIsNotNone(runner.arguments)
        assert runner.arguments is not None
        entrypoint = runner.arguments.index("--entrypoint")
        self.assertEqual(
            runner.arguments[entrypoint + 1],
            "/usr/bin/bash",
        )
        self.assertEqual(runner.arguments[-2], "sha256:" + "5" * 64)
        self.assertEqual(
            runner.arguments[-1],
            "/src/tools/kernel-builder/build-module.sh",
        )

    async def test_decky_cleanup_removes_all_owned_builder_images_and_cache(self) -> None:
        first = f"sha256:{'a' * 64}"
        second = f"sha256:{'b' * 64}"
        runner = OwnedImagesRunner([first, second])
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            archive = runtime / "cache/builder/builder.tar.zst"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"builder")
            builder = LocalBuilder(
                runtime,
                SimpleNamespace(builder_archive=archive),
                runner,
                SimpleNamespace(log=lambda _: None),
                SimpleNamespace(),
                SimpleNamespace(),
            )

            await builder.remove_builder(self.host())

            self.assertEqual(runner.removed, [first, second])
            self.assertFalse((runtime / "cache").exists())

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
            with (
                patch(
                    "ds5bridge_steamos.builder.shutil.disk_usage",
                    return_value=SimpleNamespace(free=MINIMUM_FREE_BYTES),
                ),
                self.assertRaisesRegex(PluginError, "payload test failure"),
            ):
                await builder.build_and_activate(self.host(), task_id)
            self.assertEqual(task.snapshot["stage"], "verify_payload")
