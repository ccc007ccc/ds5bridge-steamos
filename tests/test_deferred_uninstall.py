from __future__ import annotations

import asyncio
import fcntl
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ds5bridge_steamos.builder import LocalBuilder
from ds5bridge_steamos.deferred_uninstall import (
    GENERATION_FILE,
    MARKER_FILE,
    PENDING_DIRECTORY,
    WATCH_DIRECTORY,
    _acquire_cleanup_lock,
    arm_cleanup_watch,
    discard_orphan_staging,
    execute_cleanup,
    recover_cleanup,
    register_generation,
    schedule_cleanup,
    watch_for_uninstall,
)
from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.integration import BridgeIntegration
from ds5bridge_steamos.modules import ModuleLifecycle
from ds5bridge_steamos.platform import CommandPaths
from ds5bridge_steamos.runtime import RuntimePayload, RuntimeProcess


PAYLOAD_FILES = ("ds5bridge-kernel-source.tar.zst",)

RUNTIME_FILES = (
    "bin/ds5bridge-runtime",
    "lib/libds5bridge_bluez_hook.so",
    "contracts/control-api.v1.json",
)


def create_plugin_fixture(root: Path) -> Path:
    plugin = root / "plugin"
    package = plugin / "py_modules/ds5bridge_steamos"
    package.mkdir(parents=True)
    package_source = Path(__file__).parents[1] / "py_modules/ds5bridge_steamos"
    for source in package_source.glob("*.py"):
        shutil.copyfile(source, package / source.name)
    config = plugin / "config"
    config.mkdir()
    (config / "kernel-source.json").write_text("{}", encoding="utf-8")
    (config / "runtime.json").write_text("{}", encoding="utf-8")
    payload = plugin / "payload/kernel"
    payload.mkdir(parents=True)
    for name in PAYLOAD_FILES:
        (payload / name).write_bytes(b"test fixture")
    runtime_payload = plugin / "payload/runtime"
    for name in RUNTIME_FILES:
        path = runtime_payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test fixture")
    (runtime_payload / "bin/ds5bridge-runtime").chmod(0o755)
    return plugin


class DeferredUninstallTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_does_not_cancel_an_active_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token, pid = schedule_cleanup(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                launch=False,
            )
            staged_plugin = runtime / PENDING_DIRECTORY / "plugin"
            self.assertIsNone(pid)
            self.assertTrue((runtime / MARKER_FILE).is_file())
            self.assertTrue(staged_plugin.is_dir())

            self.assertFalse(discard_orphan_staging(runtime))
            self.assertTrue((runtime / MARKER_FILE).is_file())
            self.assertTrue(staged_plugin.is_dir())
            self.assertEqual(len(token), 32)
            marker = json.loads((runtime / MARKER_FILE).read_text())
            self.assertEqual(marker["schema"], 3)
            self.assertEqual(marker["intent"], "decky_uninstall")

    async def test_startup_removes_orphaned_staging_without_a_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            pending = runtime / PENDING_DIRECTORY
            pending.mkdir(parents=True)
            (pending / "stale.py").write_text("stale", encoding="utf-8")

            self.assertTrue(discard_orphan_staging(runtime))
            self.assertFalse(pending.exists())

    async def test_schedule_uses_an_independent_posix_spawn_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            with patch(
                "ds5bridge_steamos.deferred_uninstall.os.posix_spawn",
                return_value=4321,
            ) as spawn:
                token, pid = schedule_cleanup(
                    plugin,
                    runtime,
                    root / "settings",
                    "deck",
                    "/home/deck",
                )

            self.assertEqual(pid, 4321)
            self.assertEqual(len(token), 32)
            self.assertTrue((runtime / MARKER_FILE).is_file())
            self.assertNotIn("setsid", spawn.call_args.kwargs)
            self.assertEqual(spawn.call_args.args[0], "/usr/bin/python3")

    async def test_spawned_worker_survives_its_launcher_and_exits_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            _, pid = schedule_cleanup(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                delay_seconds=1,
            )
            self.assertIsNotNone(pid)
            (runtime / MARKER_FILE).unlink()
            _, status = await asyncio.to_thread(os.waitpid, pid, 0)
            log = (runtime / "pending-uninstall.log").read_text()

            self.assertEqual(os.waitstatus_to_exitcode(status), 0, log)
            self.assertIn("uninstall not required", log)

    async def test_cleanup_watch_uses_portable_posix_spawn(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            with (
                patch(
                    "ds5bridge_steamos.deferred_uninstall._proc_start_ticks",
                    return_value=1234,
                ),
                patch(
                    "ds5bridge_steamos.deferred_uninstall.os.posix_spawn",
                    return_value=4321,
                ) as spawn,
            ):
                token, pid = arm_cleanup_watch(
                    plugin,
                    runtime,
                    None,
                    "deck",
                    "/home/deck",
                    parent_pid=5678,
                )

            self.assertEqual(pid, 4321)
            generation = json.loads((runtime / GENERATION_FILE).read_text())
            self.assertEqual(generation["token"], token)
            self.assertIn("--watch", spawn.call_args.args[1])
            self.assertNotIn("setsid", spawn.call_args.kwargs)

    async def test_plugin_start_registers_a_new_generation_without_a_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            with patch(
                "ds5bridge_steamos.deferred_uninstall._proc_start_ticks",
                return_value=1234,
            ):
                token = register_generation(runtime, parent_pid=5678)

            generation = json.loads((runtime / GENERATION_FILE).read_text())
            self.assertEqual(generation["schema"], 1)
            self.assertEqual(generation["token"], token)
            self.assertEqual(generation["parent_pid"], 5678)
            self.assertEqual(generation["parent_start_ticks"], 1234)
            self.assertFalse((runtime / WATCH_DIRECTORY).exists())

    async def test_new_plugin_generation_cancels_old_cleanup_watch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token, _ = arm_cleanup_watch(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                parent_pid=os.getpid(),
                launch=False,
            )
            watch_root = runtime / WATCH_DIRECTORY / token
            (runtime / GENERATION_FILE).write_text(
                json.dumps({"schema": 1, "token": "f" * 32}),
                encoding="utf-8",
            )

            cleaned = await watch_for_uninstall(
                runtime,
                watch_root / "plugin",
                watch_root,
                None,
                "deck",
                "/home/deck",
                token,
                999999,
                1,
                0,
            )

            self.assertFalse(cleaned)
            self.assertFalse(watch_root.exists())
            self.assertFalse((runtime / MARKER_FILE).exists())

    async def test_new_generation_preserves_an_already_claimed_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token, _ = arm_cleanup_watch(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                parent_pid=os.getpid(),
                launch=False,
            )
            watch_root = runtime / WATCH_DIRECTORY / token
            marker = {
                "schema": 3,
                "intent": "decky_uninstall",
                "token": "e" * 32,
                "created_at": 1,
                "staged_plugin": f"{WATCH_DIRECTORY}/{token}/plugin",
            }
            (runtime / MARKER_FILE).write_text(json.dumps(marker), encoding="utf-8")
            (runtime / GENERATION_FILE).write_text(
                json.dumps({"schema": 1, "token": "f" * 32}),
                encoding="utf-8",
            )

            cleaned = await watch_for_uninstall(
                runtime,
                watch_root / "plugin",
                watch_root,
                None,
                "deck",
                "/home/deck",
                token,
                999999,
                1,
                0,
            )

            self.assertFalse(cleaned)
            self.assertTrue(watch_root.is_dir())
            self.assertEqual(
                json.loads((runtime / MARKER_FILE).read_text()),
                marker,
            )

    async def test_current_generation_claims_cleanup_after_parent_exit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token, _ = arm_cleanup_watch(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                parent_pid=os.getpid(),
                launch=False,
            )
            watch_root = runtime / WATCH_DIRECTORY / token
            with patch(
                "ds5bridge_steamos.deferred_uninstall.execute_cleanup",
                new=AsyncMock(return_value=True),
            ) as cleanup:
                cleaned = await watch_for_uninstall(
                    runtime,
                    watch_root / "plugin",
                    watch_root,
                    None,
                    "deck",
                    "/home/deck",
                    token,
                    999999,
                    1,
                    0,
                )

            marker = json.loads((runtime / MARKER_FILE).read_text())
            self.assertTrue(cleaned)
            self.assertEqual(marker["schema"], 3)
            self.assertEqual(marker["intent"], "decky_uninstall")
            self.assertEqual(
                marker["staged_plugin"],
                f"{WATCH_DIRECTORY}/{token}/plugin",
            )
            cleanup.assert_awaited_once()

    async def test_startup_discards_a_legacy_reboot_watch_without_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            watch_token = "a" * 32
            watch_root = runtime / WATCH_DIRECTORY / watch_token
            (watch_root / "plugin").mkdir(parents=True)
            (runtime / MARKER_FILE).write_text(
                json.dumps(
                    {
                        "schema": 2,
                        "token": "b" * 32,
                        "created_at": 1,
                        "staged_plugin": f"{WATCH_DIRECTORY}/{watch_token}/plugin",
                    }
                ),
                encoding="utf-8",
            )
            with patch(
                "ds5bridge_steamos.deferred_uninstall.execute_cleanup",
                new=AsyncMock(return_value=True),
            ) as execute:
                recovered = await recover_cleanup(runtime, None, "deck", "/home/deck")

            self.assertFalse(recovered)
            execute.assert_not_awaited()
            self.assertFalse((runtime / MARKER_FILE).exists())
            self.assertFalse(watch_root.exists())

    async def test_cleanup_lock_accepts_the_decky_data_directory_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            lock_path = runtime / "pending-uninstall.lock"
            lock_path.touch(mode=0o600)
            actual_uid = os.geteuid()
            with patch(
                "ds5bridge_steamos.deferred_uninstall.os.geteuid",
                return_value=actual_uid + 1,
            ):
                descriptor = _acquire_cleanup_lock(runtime)
            try:
                self.assertEqual(os.fstat(descriptor).st_uid, runtime.stat().st_uid)
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    async def test_true_uninstall_runs_all_cleanup_steps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            settings = root / "settings"
            settings.mkdir()
            (settings / "value.json").write_text("{}", encoding="utf-8")
            token, _ = schedule_cleanup(
                plugin,
                runtime,
                settings,
                "deck",
                "/home/deck",
                launch=False,
            )
            runtime_identity = runtime.stat()
            settings_identity = settings.stat()
            staged_plugin = runtime / PENDING_DIRECTORY / "plugin"
            host = SimpleNamespace(commands=CommandPaths())
            with (
                patch(
                    "ds5bridge_steamos.deferred_uninstall.probe_host",
                    return_value=host,
                ),
                patch(
                    "ds5bridge_steamos.deferred_uninstall.KernelPayload.load",
                    return_value=SimpleNamespace(),
                ),
                patch.object(RuntimePayload, "load", return_value=SimpleNamespace()),
                patch.object(RuntimeProcess, "stop", new=AsyncMock()) as stop_runtime,
                patch.object(ModuleLifecycle, "delete_modules", new=AsyncMock()) as delete_modules,
                patch.object(LocalBuilder, "remove_builder", new=AsyncMock()) as remove_builder,
                patch(
                    "ds5bridge_steamos.deferred_uninstall.restore_native_bluetooth",
                    new=AsyncMock(),
                ) as restore_bluetooth,
                patch.object(
                    BridgeIntegration,
                    "remove_persistent_integration",
                    new=AsyncMock(),
                ) as remove_integration,
            ):
                cleaned = await execute_cleanup(
                    runtime,
                    staged_plugin,
                    settings,
                    "deck",
                    "/home/deck",
                    token,
                    0,
                )

            self.assertTrue(cleaned)
            stop_runtime.assert_awaited_once()
            restore_bluetooth.assert_awaited_once()
            delete_modules.assert_awaited_once()
            remove_builder.assert_awaited_once()
            remove_integration.assert_awaited_once()
            self.assertTrue(runtime.is_dir())
            self.assertEqual(list(runtime.iterdir()), [])
            self.assertEqual(runtime.stat().st_ino, runtime_identity.st_ino)
            self.assertEqual(runtime.stat().st_uid, runtime_identity.st_uid)
            self.assertTrue(settings.is_dir())
            self.assertEqual(list(settings.iterdir()), [])
            self.assertEqual(settings.stat().st_ino, settings_identity.st_ino)
            self.assertEqual(settings.stat().st_uid, settings_identity.st_uid)

    async def test_runtime_failure_does_not_skip_bluetooth_modules_or_builder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token, _ = schedule_cleanup(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                launch=False,
            )
            staged_plugin = runtime / PENDING_DIRECTORY / "plugin"
            host = SimpleNamespace(commands=CommandPaths())
            with (
                patch(
                    "ds5bridge_steamos.deferred_uninstall.probe_host",
                    return_value=host,
                ),
                patch(
                    "ds5bridge_steamos.deferred_uninstall.KernelPayload.load",
                    return_value=SimpleNamespace(),
                ),
                patch.object(RuntimePayload, "load", return_value=SimpleNamespace()),
                patch.object(
                    RuntimeProcess,
                    "stop",
                    new=AsyncMock(side_effect=PluginError("runtime_failed", "runtime failed")),
                ),
                patch.object(ModuleLifecycle, "delete_modules", new=AsyncMock()) as delete_modules,
                patch.object(LocalBuilder, "remove_builder", new=AsyncMock()) as remove_builder,
                patch(
                    "ds5bridge_steamos.deferred_uninstall.restore_native_bluetooth",
                    new=AsyncMock(),
                ) as restore_bluetooth,
                patch.object(
                    BridgeIntegration,
                    "remove_persistent_integration",
                    new=AsyncMock(),
                ) as remove_integration,
            ):
                with self.assertRaises(PluginError) as raised:
                    await execute_cleanup(
                        runtime,
                        staged_plugin,
                        None,
                        "deck",
                        "/home/deck",
                        token,
                        0,
                    )

            self.assertIn("runtime failed", raised.exception.detail or "")
            restore_bluetooth.assert_awaited_once()
            delete_modules.assert_awaited_once()
            remove_builder.assert_awaited_once()
            remove_integration.assert_awaited_once()
            self.assertTrue((runtime / MARKER_FILE).is_file())

    async def test_reinstall_resumes_an_interrupted_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            schedule_cleanup(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                launch=False,
            )
            with patch(
                "ds5bridge_steamos.deferred_uninstall.execute_cleanup",
                new=AsyncMock(return_value=True),
            ) as execute:
                recovered = await recover_cleanup(runtime, None, "deck", "/home/deck")

            self.assertTrue(recovered)
            execute.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
