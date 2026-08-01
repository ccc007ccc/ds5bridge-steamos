from __future__ import annotations

import asyncio
import traceback
from pathlib import Path
from typing import Any, Callable

from .builder import BUILD_STAGES, LocalBuilder
from .errors import PluginError
from .modules import ModuleLifecycle, ModuleStore
from .payload import KernelPayload
from .platform import CommandPaths, HostFacts, probe_host
from .runner import CommandRunner
from .storage import remove_owned_tree, thaw_tree
from .task import TaskStore

DELETE_STAGES = ("preflight", "unload_modules", "delete_bundles", "cleanup")


class ModuleManager:
    """Facade used by the Decky plugin; build and lifecycle methods land next."""

    def __init__(
        self,
        plugin_dir: Path,
        runtime_dir: Path,
        decky_user: str,
        decky_user_home: str,
        settings_dir: Path | None = None,
        on_change: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.plugin_dir = plugin_dir
        self.runtime_dir = runtime_dir
        self.decky_user = decky_user
        self.decky_user_home = decky_user_home
        self.settings_dir = settings_dir
        self.on_change = on_change
        self.runner = CommandRunner()
        self.task = TaskStore(runtime_dir / "task.json", self._task_changed)
        self.host: HostFacts | None = None
        self.payload: KernelPayload | None = None
        self.store = ModuleStore(runtime_dir)
        self.lifecycle = ModuleLifecycle(self.store, self.runner, CommandPaths())
        self.builder: LocalBuilder | None = None
        self.background: asyncio.Task[None] | None = None
        self.startup_error: PluginError | None = None

    def _task_changed(self, _: dict[str, Any]) -> None:
        self._notify()

    def _notify(self) -> None:
        if self.on_change is not None:
            self.on_change(self.snapshot())

    def _require_ready(self) -> tuple[HostFacts, LocalBuilder, ModuleLifecycle]:
        if self.host is None or self.builder is None:
            raise PluginError("backend_not_ready", "插件后端尚未准备完成")
        return self.host, self.builder, self.lifecycle

    async def initialize(self) -> None:
        self.task.interrupt_if_running()
        try:
            self.host = await asyncio.to_thread(
                probe_host,
                self.decky_user,
                self.decky_user_home,
            )
            self.payload = KernelPayload.load(self.plugin_dir, self.runtime_dir)
            self.lifecycle = ModuleLifecycle(self.store, self.runner, self.host.commands)
            self.builder = LocalBuilder(
                self.runtime_dir,
                self.payload,
                self.runner,
                self.task,
                self.store,
                self.lifecycle,
            )
            await self._cleanup_interrupted_work()
            await self.lifecycle.recover_activation()
            active = self.store.active()
            if active is not None and active[1]["kernel_release"] == self.host.kernel_release:
                await self.lifecycle.load(*active)
        except PluginError as error:
            self.startup_error = error
        self._notify()

    async def _cleanup_interrupted_work(self) -> None:
        work = self.runtime_dir / "work"
        if work.exists():
            thaw_tree(work)
            remove_owned_tree(self.runtime_dir, work)

    def snapshot(self) -> dict[str, Any]:
        host = self.host
        module: dict[str, Any]
        if host is None:
            module = {
                "state": "unavailable",
                "installed": None,
                "loaded": False,
                "source_revision": None,
            }
        else:
            try:
                module = self.lifecycle.snapshot(host)
            except PluginError as error:
                module = {
                    "state": "error",
                    "installed": None,
                    "loaded": False,
                    "source_revision": None,
                    "error": error.as_dict(),
                }
        if self.payload is not None:
            desired_revision = self.payload.pin["source"]["revision"]
            module["desired_source_revision"] = desired_revision
            module["update_available"] = bool(
                module.get("installed")
                and module.get("source_revision") != desired_revision
            )
        return {
            "schema": 1,
            "platform": None
            if host is None
            else {
                "supported": True,
                "architecture": host.architecture,
                "kernel_release": host.kernel_release,
                "kernel_package": host.kernel_package,
                "kernel_version": host.kernel_version,
            },
            "module": module,
            "task": self.task.snapshot,
            "channel": "stage7-development",
            "error": None if self.startup_error is None else self.startup_error.as_dict(),
        }

    def start_build(self) -> dict[str, Any]:
        host, builder, _ = self._require_ready()
        task_id = self.task.begin("build_install", BUILD_STAGES, "开始本地构建")
        self.background = asyncio.create_task(self._run_build(host, builder, task_id))
        return self.snapshot()

    async def _run_build(self, host: HostFacts, builder: LocalBuilder, task_id: str) -> None:
        try:
            module = await builder.build_and_activate(host, task_id)
            self.task.succeed(
                f"模块已为 {module.get('kernel_release', host.kernel_release)} 构建并加载"
            )
        except asyncio.CancelledError:
            self.task.interrupt_if_running()
            raise
        except PluginError as error:
            self.task.fail(error)
        except Exception as error:  # keep Decky alive and retain a bounded diagnostic
            self.task.fail(
                PluginError(
                    "internal_error",
                    "本地构建遇到内部错误",
                    "".join(traceback.format_exception_only(type(error), error)).strip(),
                )
            )
        finally:
            self.background = None
            self._notify()

    def start_delete(self) -> dict[str, Any]:
        _, _, lifecycle = self._require_ready()
        self.task.begin("delete_modules", DELETE_STAGES, "开始删除模块文件")
        self.background = asyncio.create_task(self._run_delete(lifecycle))
        return self.snapshot()

    async def _run_delete(self, lifecycle: ModuleLifecycle) -> None:
        try:
            self.task.stage("preflight", "核对受管模块收据")
            self.task.stage("unload_modules", "卸载受管模块")
            await lifecycle.unload_managed()
            self.task.stage("delete_bundles", "删除已构建模块文件")
            lifecycle.delete_bundles()
            self.task.stage("cleanup", "清理模块工作区")
            await self._cleanup_interrupted_work()
            self.task.succeed("模块文件已删除；编译环境缓存已保留")
        except asyncio.CancelledError:
            self.task.interrupt_if_running()
            raise
        except PluginError as error:
            self.task.fail(error)
        finally:
            self.background = None
            self._notify()

    async def load_ready(self) -> dict[str, Any]:
        host, _, lifecycle = self._require_ready()
        if self.task.running:
            raise PluginError("task_busy", "另一个模块任务正在执行")
        active = self.store.active()
        if active is None or active[1]["kernel_release"] != host.kernel_release:
            raise PluginError("module_missing", "当前内核没有可加载的模块")
        await lifecycle.load(*active)
        self._notify()
        return self.snapshot()

    async def shutdown(self) -> None:
        background = self.background
        if background is not None:
            background.cancel()
        await self.runner.cancel_all()
        if background is not None:
            await asyncio.gather(background, return_exceptions=True)

    async def uninstall(self) -> None:
        await self.shutdown()
        try:
            await self.lifecycle.delete_modules()
        except PluginError as error:
            self.task.log(error.detail or error.message)
            raise
        if self.host is not None and self.builder is not None:
            await self.builder.remove_builder(self.host)
        elif (self.runtime_dir / "cache").exists():
            raise PluginError(
                "builder_cleanup_unavailable",
                "插件后端未能确认 rootless Podman 身份，已保留编译缓存以避免残留不可追踪",
            )
        if self.runtime_dir.exists():
            thaw_tree(self.runtime_dir)
            remove_owned_tree(self.runtime_dir.parent, self.runtime_dir)
        if self.settings_dir is not None and self.settings_dir.exists():
            remove_owned_tree(self.settings_dir.parent, self.settings_dir)
