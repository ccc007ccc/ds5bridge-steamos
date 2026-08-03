from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.manager import ModuleManager


def fake_host() -> SimpleNamespace:
    return SimpleNamespace(
        architecture="x86_64",
        kernel_release="test-kernel",
        kernel_package="linux-test",
        kernel_version="1-1",
        commands=SimpleNamespace(),
    )


class FakeLifecycle:
    def __init__(
        self,
        events: list[str],
        fail_delete: bool = False,
        module_snapshot: dict[str, object] | None = None,
    ) -> None:
        self.events = events
        self.fail_delete = fail_delete
        self.module_snapshot = module_snapshot or {
            "state": "missing",
            "installed": False,
            "loaded": False,
            "source_revision": None,
        }

    async def unload_managed(self) -> None:
        self.events.append("unload")

    async def recover_activation(self) -> None:
        return

    def delete_bundles(self) -> None:
        self.events.append("delete_bundles")

    async def delete_modules(self) -> None:
        self.events.append("delete_modules")
        if self.fail_delete:
            raise PluginError("module_conflict", "module ownership conflict")

    def snapshot(self, _: object) -> dict[str, object]:
        return dict(self.module_snapshot)


class FakeBuilder:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def remove_builder(self, _: object) -> None:
        self.events.append("delete_builder")

    async def build_and_activate(self, _: object, __: str) -> dict[str, object]:
        self.events.append("build")
        return {"kernel_release": "test-kernel"}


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

    def prepare_reload_now(self) -> None:
        self.events.append("prepare_reload_now")

    def snapshot(self, desired_enabled: bool) -> dict[str, object]:
        return {
            "desired_enabled": desired_enabled,
            "state": self.state,
            "hook_configured": False,
            "runtime": {
                "state": "stopped",
                "version": "test",
                "protocol_version": 20,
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
    async def test_startup_module_missing_preserves_enable_intent_and_allows_build(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = root / "plugin"
            runtime = root / "runtime"
            settings = root / "settings"
            settings.mkdir()
            (settings / "integration.json").write_text(
                '{"schema":1,"desired_enabled":true}',
                encoding="utf-8",
            )
            events: list[str] = []
            host = fake_host()
            payload = SimpleNamespace(pin={"source": {"revision": "a" * 40}})
            runtime_payload = SimpleNamespace()
            lifecycle = FakeLifecycle(events)
            builder = FakeBuilder(events)
            integration = FakeIntegration(events)
            enable = integration.enable
            integration.enable = AsyncMock(  # type: ignore[method-assign]
                side_effect=PluginError(
                    "module_missing",
                    "当前 SteamOS 内核没有可用模块",
                )
            )
            manager = ModuleManager(
                plugin,
                runtime,
                "deck",
                "/home/deck",
                settings_dir=settings,
            )
            with (
                patch(
                    "ds5bridge_steamos.manager.probe_host",
                    return_value=host,
                ),
                patch(
                    "ds5bridge_steamos.manager.KernelPayload.load",
                    return_value=payload,
                ),
                patch(
                    "ds5bridge_steamos.manager.RuntimePayload.load",
                    return_value=runtime_payload,
                ),
                patch(
                    "ds5bridge_steamos.manager.ModuleLifecycle",
                    return_value=lifecycle,
                ),
                patch(
                    "ds5bridge_steamos.manager.LocalBuilder",
                    return_value=builder,
                ),
                patch(
                    "ds5bridge_steamos.manager.BridgeIntegration",
                    return_value=integration,
                ),
            ):
                await manager.initialize()

            current = manager.snapshot()
            self.assertTrue(manager.desired_enabled)
            self.assertIsNone(manager.startup_error)
            self.assertIsNone(current["error"])
            self.assertEqual(current["module"]["state"], "missing")
            self.assertIsNone(current["integration"]["error"])
            integration.enable.assert_not_awaited()  # type: ignore[attr-defined]

            integration.enable = enable  # type: ignore[method-assign]
            manager.start_build()
            background = manager.background
            self.assertIsNotNone(background)
            await background

            self.assertEqual(events, ["disable", "build", "enable"])
            self.assertEqual(manager.task.snapshot["status"], "succeeded")

    async def test_snapshot_only_requests_rebuild_for_a_new_source_revision(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = ModuleManager(root / "plugin", root / "runtime", "deck", "/home/deck")
            events: list[str] = []
            installed_revision = "a" * 40
            manager.host = fake_host()
            manager.payload = SimpleNamespace(
                pin={"source": {"revision": installed_revision}}
            )
            manager.lifecycle = FakeLifecycle(
                events,
                module_snapshot={
                    "state": "loaded",
                    "installed": True,
                    "loaded": True,
                    "source_revision": installed_revision,
                },
            )  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            self.assertFalse(manager.snapshot()["module"]["update_available"])

            manager.payload.pin["source"]["revision"] = "b" * 40
            self.assertTrue(manager.snapshot()["module"]["update_available"])

    async def test_rebuild_while_disabled_unloads_after_health_check(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = ModuleManager(root / "plugin", root / "runtime", "deck", "/home/deck")
            events: list[str] = []
            manager.host = fake_host()
            manager.builder = FakeBuilder(events)  # type: ignore[assignment]
            manager.lifecycle = FakeLifecycle(
                events,
                module_snapshot={
                    "state": "ready",
                    "installed": True,
                    "loaded": False,
                    "source_revision": "a" * 40,
                },
            )  # type: ignore[assignment]
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]

            manager.start_build()
            background = manager.background
            self.assertIsNotNone(background)
            await background

            self.assertEqual(events, ["build", "unload"])
            self.assertFalse(manager.desired_enabled)
            self.assertEqual(manager.task.snapshot["status"], "succeeded")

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

    async def test_decky_uninstall_clears_plugin_data_but_preserves_decky_roots(self) -> None:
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
            runtime_identity = runtime.stat()
            settings_identity = settings.stat()

            await manager.uninstall()

            self.assertEqual(
                events,
                ["disable", "delete_modules", "delete_builder", "delete_integration"],
            )
            self.assertTrue(runtime.is_dir())
            self.assertEqual(list(runtime.iterdir()), [])
            self.assertEqual(runtime.stat().st_ino, runtime_identity.st_ino)
            self.assertEqual(runtime.stat().st_uid, runtime_identity.st_uid)
            self.assertTrue(settings.is_dir())
            self.assertEqual(list(settings.iterdir()), [])
            self.assertEqual(settings.stat().st_ino, settings_identity.st_ino)
            self.assertEqual(settings.stat().st_uid, settings_identity.st_uid)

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
            manager.runner = SimpleNamespace(cancel_all=AsyncMock())  # type: ignore[assignment]

            await manager.prepare_reload()

            self.assertEqual(events, ["prepare_reload"])
            manager.runner.cancel_all.assert_not_awaited()

    async def test_loader_unload_only_signals_owned_work(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manager = ModuleManager(root / "plugin", root / "runtime", "deck", "/home/deck")
            events: list[str] = []
            manager.integration = FakeIntegration(events)  # type: ignore[assignment]
            manager.runner = SimpleNamespace(  # type: ignore[assignment]
                terminate_all_now=lambda: events.append("terminate_commands")
            )

            manager.prepare_reload_now()

            self.assertEqual(events, ["terminate_commands", "prepare_reload_now"])


if __name__ == "__main__":
    unittest.main()
