from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ds5bridge_steamos.builder import LocalBuilder
from ds5bridge_steamos.deferred_uninstall import (
    MARKER_FILE,
    PENDING_DIRECTORY,
    cancel_cleanup,
    execute_cleanup,
    schedule_cleanup,
)
from ds5bridge_steamos.integration import BridgeIntegration
from ds5bridge_steamos.modules import ModuleLifecycle
from ds5bridge_steamos.platform import CommandPaths
from ds5bridge_steamos.runtime import RuntimePayload


PAYLOAD_FILES = (
    "ds5bridge-kernel-source.tar.zst",
    "ds5bridge-local-build-plan.json",
    "ds5bridge-steamos-builder.json",
)

RUNTIME_FILES = (
    "bin/ds5bridge-runtime",
    "lib/libds5bridge_bluez_hook.so",
    "contracts/control-api.v1.json",
)


def create_plugin_fixture(root: Path) -> Path:
    plugin = root / "plugin"
    package = plugin / "py_modules/ds5bridge_steamos"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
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
    async def test_plugin_update_cancels_staged_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            token = schedule_cleanup(
                plugin,
                runtime,
                None,
                "deck",
                "/home/deck",
                launch=False,
            )
            staged_plugin = runtime / PENDING_DIRECTORY / "plugin"
            self.assertTrue((runtime / MARKER_FILE).is_file())
            self.assertTrue(staged_plugin.is_dir())

            self.assertEqual(cancel_cleanup(runtime), token)
            self.assertFalse((runtime / MARKER_FILE).exists())
            self.assertFalse((runtime / PENDING_DIRECTORY).exists())
            cleaned = await execute_cleanup(
                runtime,
                staged_plugin,
                None,
                "deck",
                "/home/deck",
                token,
                0,
            )
            self.assertFalse(cleaned)

    async def test_startup_removes_orphaned_staging_without_a_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            pending = runtime / PENDING_DIRECTORY
            pending.mkdir(parents=True)
            (pending / "stale.py").write_text("stale", encoding="utf-8")

            self.assertIsNone(cancel_cleanup(runtime))
            self.assertFalse(pending.exists())

    async def test_true_uninstall_runs_cleanup_after_the_grace_period(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plugin = create_plugin_fixture(root)
            runtime = root / "runtime"
            settings = root / "settings"
            settings.mkdir()
            (settings / "value.json").write_text("{}", encoding="utf-8")
            token = schedule_cleanup(
                plugin,
                runtime,
                settings,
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
                patch.object(ModuleLifecycle, "delete_modules", new=AsyncMock()) as delete_modules,
                patch.object(LocalBuilder, "remove_builder", new=AsyncMock()) as remove_builder,
                patch.object(BridgeIntegration, "disable", new=AsyncMock()) as disable,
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
            disable.assert_awaited_once()
            delete_modules.assert_awaited_once()
            remove_builder.assert_awaited_once()
            remove_integration.assert_awaited_once()
            self.assertFalse(runtime.exists())
            self.assertFalse(settings.exists())


if __name__ == "__main__":
    unittest.main()
