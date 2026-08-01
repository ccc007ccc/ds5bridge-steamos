from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import decky

from ds5bridge_steamos import ModuleManager, PluginError
from ds5bridge_steamos.deferred_uninstall import cancel_cleanup, schedule_cleanup


class Plugin:
    manager: ModuleManager | None = None
    loop: asyncio.AbstractEventLoop | None = None

    def _emit_snapshot(self, snapshot: dict[str, Any]) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(
                lambda: asyncio.create_task(decky.emit("state_changed", snapshot))
            )

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        runtime_dir = Path(decky.DECKY_PLUGIN_RUNTIME_DIR)
        try:
            cancelled = cancel_cleanup(runtime_dir)
        except PluginError as error:
            decky.logger.error("Could not inspect deferred DS5Bridge cleanup: %s", error)
        else:
            if cancelled is not None:
                decky.logger.info("Canceled deferred DS5Bridge cleanup during plugin update")
        self.manager = ModuleManager(
            Path(decky.DECKY_PLUGIN_DIR),
            runtime_dir,
            decky.DECKY_USER,
            decky.DECKY_USER_HOME,
            settings_dir=Path(decky.DECKY_PLUGIN_SETTINGS_DIR),
            on_change=self._emit_snapshot,
        )
        await self.manager.initialize()
        decky.logger.info("DS5Bridge SteamOS module manager initialized")

    def _backend(self) -> ModuleManager:
        if self.manager is None:
            raise PluginError("backend_not_ready", "插件后端尚未准备完成")
        return self.manager

    async def get_snapshot(self) -> dict[str, Any]:
        return self._backend().snapshot()

    async def start_local_build(self) -> dict[str, Any]:
        return self._backend().start_build()

    async def load_modules(self) -> dict[str, Any]:
        return await self._backend().load_ready()

    async def delete_modules(self) -> dict[str, Any]:
        return self._backend().start_delete()

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        return self._backend().start_set_enabled(enabled)

    async def runtime_control(
        self,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._backend().runtime_control(method, params)

    async def _unload(self) -> None:
        if self.manager is not None:
            await self.manager.shutdown()

    async def _uninstall(self) -> None:
        if self.manager is not None:
            await self.manager.shutdown()
            token = await asyncio.to_thread(
                schedule_cleanup,
                self.manager.plugin_dir,
                self.manager.runtime_dir,
                self.manager.settings_dir,
                self.manager.decky_user,
                self.manager.decky_user_home,
            )
            decky.logger.info("Scheduled deferred DS5Bridge cleanup %s", token[:12])
