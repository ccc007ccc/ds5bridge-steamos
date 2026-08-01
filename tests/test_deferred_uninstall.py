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
from ds5bridge_steamos.modules import ModuleLifecycle
from ds5bridge_steamos.platform import CommandPaths


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class DeferredUninstallTests(unittest.IsolatedAsyncioTestCase):
    async def test_plugin_update_cancels_staged_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            token = schedule_cleanup(
                REPOSITORY_ROOT,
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

    async def test_true_uninstall_runs_cleanup_after_the_grace_period(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            settings = root / "settings"
            settings.mkdir()
            (settings / "value.json").write_text("{}", encoding="utf-8")
            token = schedule_cleanup(
                REPOSITORY_ROOT,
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
                patch.object(ModuleLifecycle, "delete_modules", new=AsyncMock()) as delete_modules,
                patch.object(LocalBuilder, "remove_builder", new=AsyncMock()) as remove_builder,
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
            delete_modules.assert_awaited_once()
            remove_builder.assert_awaited_once()
            self.assertFalse(runtime.exists())
            self.assertFalse(settings.exists())


if __name__ == "__main__":
    unittest.main()
