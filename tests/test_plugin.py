from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


def load_plugin_module(fake_decky: types.ModuleType):
    module_path = Path(__file__).parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("ds5bridge_test_plugin", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"decky": fake_decky}):
        spec.loader.exec_module(module)
    return module


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_updates_are_coalesced_and_emitter_stops(self) -> None:
        fake_decky = types.ModuleType("decky")
        fake_decky.emit = AsyncMock()  # type: ignore[attr-defined]
        fake_decky.logger = types.SimpleNamespace(  # type: ignore[attr-defined]
            debug=Mock(),
            warning=Mock(),
        )
        module = load_plugin_module(fake_decky)
        plugin = module.Plugin()
        plugin.loop = asyncio.get_running_loop()

        for value in range(100):
            plugin._emit_snapshot({"value": value})
        await asyncio.sleep(0.12)

        self.assertEqual(fake_decky.emit.await_count, 1)  # type: ignore[attr-defined]
        fake_decky.emit.assert_awaited_once_with(  # type: ignore[attr-defined]
            "state_changed", {"value": 99}
        )

        await plugin._stop_snapshot_emitter()
        self.assertIsNone(plugin._snapshot_emit_task)

    async def test_unload_only_signals_and_returns(self) -> None:
        fake_decky = types.ModuleType("decky")
        fake_decky.emit = AsyncMock()  # type: ignore[attr-defined]
        fake_decky.logger = types.SimpleNamespace(  # type: ignore[attr-defined]
            debug=Mock(),
            warning=Mock(),
        )
        module = load_plugin_module(fake_decky)
        plugin = module.Plugin()
        plugin.loop = asyncio.get_running_loop()

        prepare_reload_now = Mock()
        plugin.manager = types.SimpleNamespace(prepare_reload_now=prepare_reload_now)
        await asyncio.wait_for(plugin._unload(), timeout=0.01)

        prepare_reload_now.assert_called_once_with()

    async def test_main_registers_generation_without_arming_uninstall(self) -> None:
        fake_decky = types.ModuleType("decky")
        fake_decky.emit = AsyncMock()  # type: ignore[attr-defined]
        fake_decky.logger = types.SimpleNamespace(  # type: ignore[attr-defined]
            debug=Mock(),
            error=Mock(),
            info=Mock(),
            warning=Mock(),
        )
        fake_decky.DECKY_PLUGIN_DIR = "/plugin"  # type: ignore[attr-defined]
        fake_decky.DECKY_PLUGIN_RUNTIME_DIR = "/runtime"  # type: ignore[attr-defined]
        fake_decky.DECKY_PLUGIN_SETTINGS_DIR = "/settings"  # type: ignore[attr-defined]
        fake_decky.DECKY_USER = "deck"  # type: ignore[attr-defined]
        fake_decky.DECKY_USER_HOME = "/home/deck"  # type: ignore[attr-defined]
        module = load_plugin_module(fake_decky)
        plugin = module.Plugin()
        manager = types.SimpleNamespace(initialize=AsyncMock(), startup_error=None)
        with (
            patch.object(module, "register_generation", return_value="a" * 32) as generation,
            patch.object(module, "recover_cleanup", new=AsyncMock(return_value=False)) as recover,
            patch.object(module, "arm_cleanup_watch") as arm,
            patch.object(module, "ModuleManager", return_value=manager),
        ):
            await plugin._main()

        generation.assert_called_once()
        recover.assert_awaited_once()
        arm.assert_not_called()
        manager.initialize.assert_awaited_once()

    async def test_uninstall_arms_cleanup_watch(self) -> None:
        fake_decky = types.ModuleType("decky")
        fake_decky.emit = AsyncMock()  # type: ignore[attr-defined]
        fake_decky.logger = types.SimpleNamespace(  # type: ignore[attr-defined]
            debug=Mock(),
            info=Mock(),
            warning=Mock(),
        )
        fake_decky.DECKY_PLUGIN_DIR = "/plugin"  # type: ignore[attr-defined]
        fake_decky.DECKY_PLUGIN_RUNTIME_DIR = "/runtime"  # type: ignore[attr-defined]
        fake_decky.DECKY_PLUGIN_SETTINGS_DIR = "/settings"  # type: ignore[attr-defined]
        fake_decky.DECKY_USER = "deck"  # type: ignore[attr-defined]
        fake_decky.DECKY_USER_HOME = "/home/deck"  # type: ignore[attr-defined]
        module = load_plugin_module(fake_decky)
        plugin = module.Plugin()
        with patch.object(
            module,
            "arm_cleanup_watch",
            return_value=("a" * 32, 4321),
        ) as arm:
            await plugin._uninstall()

        arm.assert_called_once()
        self.assertEqual(plugin.cleanup_watch_pid, 4321)


if __name__ == "__main__":
    unittest.main()
