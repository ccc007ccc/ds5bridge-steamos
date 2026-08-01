from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.manager import ModuleManager


def fake_host() -> SimpleNamespace:
    return SimpleNamespace(
        architecture="x86_64",
        kernel_release="test-kernel",
        kernel_package="linux-test",
        kernel_version="1-1",
    )


class FakeLifecycle:
    def __init__(self, events: list[str], fail_delete: bool = False) -> None:
        self.events = events
        self.fail_delete = fail_delete

    async def unload_managed(self) -> None:
        self.events.append("unload")

    def delete_bundles(self) -> None:
        self.events.append("delete_bundles")

    async def delete_modules(self) -> None:
        self.events.append("delete_modules")
        if self.fail_delete:
            raise PluginError("module_conflict", "module ownership conflict")

    def snapshot(self, _: object) -> dict[str, object]:
        return {
            "state": "missing",
            "installed": False,
            "loaded": False,
            "source_revision": None,
        }


class FakeBuilder:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def remove_builder(self, _: object) -> None:
        self.events.append("delete_builder")


class FakeIntegration:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.runtime = SimpleNamespace(running=False)
        self.state = "disabled"

    async def disable(self, *, unload_modules: bool = True, stage: object = None) -> None:
        del unload_modules, stage
        self.events.append("disable")

    async def enable(self, stage: object = None) -> None:
        del stage
        self.events.append("enable")
        self.runtime.running = True
        self.state = "running"

    async def remove_persistent_integration(self) -> None:
        self.events.append("delete_integration")

    async def prepare_reload(self) -> None:
        self.events.append("prepare_reload")

    def snapshot(self, desired_enabled: bool) -> dict[str, object]:
        return {
            "desired_enabled": desired_enabled,
            "state": self.state,
            "hook_configured": False,
            "runtime": {
                "state": "stopped",
                "version": "test",
                "protocol_version": 19,
                "pid": None,
                "status": None,
                "telemetry": None,
                "error": None,
                "log": [],
            },
            "legacy_detected": False,
            "error": None,
        }


class ManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_enable_task_result_does_not_claim_a_live_controller_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            manager = ModuleManager(root / "plugin", runtime, "deck", "/home/deck")
            events: list[str] = []
            manager.host = fake_host()
            manager.builder = SimpleNamespace()
            manager.lifecycle = FakeLifecycle(events)  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]
            manager.store = SimpleNamespace(active=lambda: (root / "bundle", {}))  # type: ignore[assignment]

            manager.start_set_enabled(True)
            background = manager.background
            self.assertIsNotNone(background)
            await background

            self.assertEqual(events, ["enable"])
            self.assertEqual(manager.task.snapshot["status"], "succeeded")
            self.assertEqual(manager.task.snapshot["message"], "DS5Bridge 已启用")

    async def test_application_delete_keeps_builder_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            cache_file = runtime / "cache/builder/archive"
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"builder")
            work_file = runtime / "work/interrupted/file"
            work_file.parent.mkdir(parents=True)
            work_file.write_bytes(b"work")
            manager = ModuleManager(root / "plugin", runtime, "deck", "/home/deck")
            events: list[str] = []
            manager.host = fake_host()
            manager.builder = SimpleNamespace()
            manager.lifecycle = FakeLifecycle(events)  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            manager.start_delete()
            background = manager.background
            self.assertIsNotNone(background)
            await background

            self.assertEqual(events, ["disable", "unload", "delete_bundles"])
            self.assertTrue(cache_file.is_file())
            self.assertFalse((runtime / "work").exists())
            self.assertEqual(manager.task.snapshot["status"], "succeeded")

    async def test_decky_uninstall_removes_modules_builder_and_plugin_data(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            settings = root / "settings"
            (runtime / "cache/builder").mkdir(parents=True)
            (runtime / "cache/builder/archive").write_bytes(b"builder")
            settings.mkdir()
            (settings / "settings.json").write_text("{}", encoding="utf-8")
            manager = ModuleManager(
                root / "plugin",
                runtime,
                "deck",
                "/home/deck",
                settings_dir=settings,
            )
            events: list[str] = []
            manager.host = fake_host()
            manager.builder = FakeBuilder(events)  # type: ignore[assignment]
            manager.lifecycle = FakeLifecycle(events)  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            await manager.uninstall()

            self.assertEqual(
                events,
                ["disable", "delete_modules", "delete_builder", "delete_integration"],
            )
            self.assertFalse(runtime.exists())
            self.assertFalse(settings.exists())

    async def test_failed_module_cleanup_keeps_receipts_for_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "state.json").write_text("{}", encoding="utf-8")
            manager = ModuleManager(root / "plugin", runtime, "deck", "/home/deck")
            events: list[str] = []
            manager.host = fake_host()
            manager.builder = FakeBuilder(events)  # type: ignore[assignment]
            manager.lifecycle = FakeLifecycle(events, fail_delete=True)  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            with self.assertRaisesRegex(PluginError, "module ownership conflict"):
                await manager.uninstall()

            self.assertEqual(events, ["disable", "delete_modules"])
            self.assertTrue(runtime.exists())

    async def test_load_is_rejected_while_a_build_task_is_running(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            manager = ModuleManager(root / "plugin", runtime, "deck", "/home/deck")
            manager.host = fake_host()
            manager.builder = SimpleNamespace()
            manager.lifecycle = FakeLifecycle([])  # type: ignore[assignment]
            manager.integration = FakeIntegration([])  # type: ignore[assignment]
            manager.task.begin("build_install", ["preflight"], "开始构建")

            with self.assertRaisesRegex(PluginError, "另一个模块任务"):
                await manager.load_ready()

    async def test_loader_reload_does_not_disable_hook_or_unload_modules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = ModuleManager(root / "plugin", root / "runtime", "deck", "/home/deck")
            events: list[str] = []
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            await manager.prepare_reload()

            self.assertEqual(events, ["prepare_reload"])


if __name__ == "__main__":
    unittest.main()
