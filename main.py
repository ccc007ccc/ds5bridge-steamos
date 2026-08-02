from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import decky

from ds5bridge_steamos import ModuleManager, PluginError
from ds5bridge_steamos.deferred_uninstall import arm_cleanup_watch, recover_cleanup


class Plugin:
    def __init__(self) -> None:
        self.manager: ModuleManager | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._snapshot_lock = threading.Lock()
        self._pending_snapshot: dict[str, Any] | None = None
        self._snapshot_emit_scheduled = False
        self._snapshot_emit_task: asyncio.Task[None] | None = None
        self.cleanup_watch_token: str | None = None
        self.cleanup_watch_pid: int | None = None

    def _emit_snapshot(self, snapshot: dict[str, Any]) -> None:
        loop = self.loop
        if loop is None:
            return
        with self._snapshot_lock:
            self._pending_snapshot = snapshot
            if self._snapshot_emit_scheduled:
                return
            self._snapshot_emit_scheduled = True
        loop.call_soon_threadsafe(self._start_snapshot_emitter)

    def _start_snapshot_emitter(self) -> None:
        with self._snapshot_lock:
            should_run = self._snapshot_emit_scheduled
        if should_run and (
            self._snapshot_emit_task is None or self._snapshot_emit_task.done()
        ):
            self._snapshot_emit_task = asyncio.create_task(self._flush_snapshots())

    async def _flush_snapshots(self) -> None:
        try:
            while True:
                await asyncio.sleep(0.05)
                with self._snapshot_lock:
                    snapshot = self._pending_snapshot
                    self._pending_snapshot = None
                if snapshot is None:
                    continue
                try:
                    await decky.emit("state_changed", snapshot)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    decky.logger.debug("Could not emit DS5Bridge snapshot: %s", error)
        finally:
            with self._snapshot_lock:
                self._snapshot_emit_scheduled = False
                self._pending_snapshot = None
            self._snapshot_emit_task = None

    def _stop_snapshot_emitter_now(self) -> None:
        task = self._snapshot_emit_task
        if task is not None:
            task.cancel()
            # Decky stops reading plugin events before it asks the backend to
            # unload. Waiting for a socket write task here can consume the
            # Loader's entire five-second shutdown window.
            task.add_done_callback(
                lambda completed: None
                if completed.cancelled()
                else completed.exception()
            )
            self._snapshot_emit_task = None
        with self._snapshot_lock:
            self._snapshot_emit_scheduled = False
            self._pending_snapshot = None

    async def _stop_snapshot_emitter(self) -> None:
        self._stop_snapshot_emitter_now()

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        runtime_dir = Path(decky.DECKY_PLUGIN_RUNTIME_DIR)
        settings_dir = Path(decky.DECKY_PLUGIN_SETTINGS_DIR)
        cleanup_error: PluginError | None = None
        try:
            recovered = await recover_cleanup(
                runtime_dir,
                settings_dir,
                decky.DECKY_USER,
                decky.DECKY_USER_HOME,
            )
        except PluginError as error:
            cleanup_error = error
            decky.logger.error("Could not finish interrupted DS5Bridge uninstall: %s", error)
        else:
            if recovered:
                decky.logger.info("Finished interrupted DS5Bridge uninstall before startup")
        if cleanup_error is None:
            try:
                self.cleanup_watch_token, self.cleanup_watch_pid = arm_cleanup_watch(
                    Path(decky.DECKY_PLUGIN_DIR),
                    runtime_dir,
                    settings_dir,
                    decky.DECKY_USER,
                    decky.DECKY_USER_HOME,
                )
            except PluginError as error:
                cleanup_error = error
                decky.logger.error("Could not arm DS5Bridge uninstall cleanup: %s", error)
            else:
                decky.logger.info(
                    "Armed DS5Bridge uninstall cleanup %s (pid %s)",
                    self.cleanup_watch_token[:12],
                    self.cleanup_watch_pid,
                )
        self.manager = ModuleManager(
            Path(decky.DECKY_PLUGIN_DIR),
            runtime_dir,
            decky.DECKY_USER,
            decky.DECKY_USER_HOME,
            settings_dir=settings_dir,
            on_change=self._emit_snapshot,
        )
        if cleanup_error is not None:
            self.manager.startup_error = cleanup_error
            return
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
        self._stop_snapshot_emitter_now()
        if self.manager is not None:
            self.manager.prepare_reload_now()

    async def _uninstall(self) -> None:
        decky.logger.info(
            "DS5Bridge uninstall cleanup is armed in watcher %s",
            self.cleanup_watch_pid,
        )
