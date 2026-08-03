from __future__ import annotations

import asyncio
import traceback
from pathlib import Path
from typing import Any, Callable

from .builder import BUILD_STAGES, LocalBuilder
from .errors import PluginError
from .integration import BridgeIntegration, DISABLE_STAGES, ENABLE_STAGES
from .modules import ModuleLifecycle, ModuleStore
from .payload import KernelPayload
from .platform import CommandPaths, HostFacts, probe_host
from .runner import CommandRunner
from .runtime import RuntimePayload
from .storage import atomic_write_json, clear_owned_directory, read_json
from .storage import remove_owned_tree, thaw_tree
from .task import TaskStore

DELETE_STAGES = ("stop_bridge", "preflight", "unload_modules", "delete_bundles", "cleanup")
BUILD_TASK_STAGES = (
    "pause_runtime",
    *BUILD_STAGES,
    "unload_after_build",
    "resume_runtime",
)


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
        self.runtime_payload: RuntimePayload | None = None
        self.store = ModuleStore(runtime_dir)
        self.lifecycle = ModuleLifecycle(self.store, self.runner, CommandPaths())
        self.builder: LocalBuilder | None = None
        self.integration: BridgeIntegration | None = None
        self.background: asyncio.Task[None] | None = None
        self.startup_error: PluginError | None = None
        self.preferences_path = (settings_dir or runtime_dir) / "integration.json"
        self.desired_enabled = False
        self.preferences_existed = False

    def _task_changed(self, _: dict[str, Any]) -> None:
        self._notify()

    def _notify(self) -> None:
        if self.on_change is not None:
            self.on_change(self.snapshot())

    def _require_ready(
        self,
    ) -> tuple[HostFacts, LocalBuilder, ModuleLifecycle, BridgeIntegration]:
        if self.host is None or self.builder is None or self.integration is None:
            raise PluginError("backend_not_ready", "插件后端尚未准备完成")
        return self.host, self.builder, self.lifecycle, self.integration

    def _load_preferences(self) -> None:
        value = read_json(self.preferences_path, default=None)
        self.preferences_existed = value is not None
        if value is None:
            self.desired_enabled = False
            return
        if (
            not isinstance(value, dict)
            or value.get("schema") != 1
            or not isinstance(value.get("desired_enabled"), bool)
        ):
            raise PluginError("invalid_preferences", "DS5Bridge 开关设置格式无效")
        self.desired_enabled = value["desired_enabled"]

    def _save_preferences(self) -> None:
        atomic_write_json(
            self.preferences_path,
            {"schema": 1, "desired_enabled": self.desired_enabled},
        )

    async def initialize(self) -> None:
        self.task.interrupt_if_running()
        try:
            self.host = await asyncio.to_thread(
                probe_host,
                self.decky_user,
                self.decky_user_home,
            )
            self.payload = KernelPayload.load(self.plugin_dir, self.runtime_dir)
            self.runtime_payload = RuntimePayload.load(self.plugin_dir)
            self.lifecycle = ModuleLifecycle(self.store, self.runner, self.host.commands)
            self.builder = LocalBuilder(
                self.runtime_dir,
                self.payload,
                self.runner,
                self.task,
                self.store,
                self.lifecycle,
            )
            self.integration = BridgeIntegration(
                self.host,
                self.runtime_payload,
                self.store,
                self.lifecycle,
                self.runner,
                on_change=self._notify,
            )
            self._load_preferences()
            await self._cleanup_interrupted_work()
            await self.lifecycle.recover_activation()
            if not self.preferences_existed and await self.integration.legacy_active():
                self.desired_enabled = True
                self._save_preferences()
            if self.desired_enabled:
                active = self.store.active()
                available = (
                    active is not None
                    and active[1].get("kernel_release") == self.host.kernel_release
                )
                if available:
                    try:
                        await self.integration.enable()
                    except PluginError as error:
                        if error.code == "module_missing":
                            # The bundle disappeared after the preflight.  It
                            # is still recoverable by rebuilding, so restore a
                            # clean native Bluetooth state without discarding
                            # the user's request to enable DS5Bridge.
                            try:
                                await self.integration.disable()
                            except PluginError as cleanup_error:
                                self.startup_error = cleanup_error
                        else:
                            self.desired_enabled = False
                            self._save_preferences()
                            self.startup_error = error
                else:
                    # Missing or old-kernel bundles are normal after a module
                    # deletion or SteamOS kernel update.  Keep the enable
                    # intent and wait for the local build action; do not turn
                    # an installable module state into a global backend error.
                    try:
                        await self.integration.disable()
                    except PluginError as error:
                        self.startup_error = error
            else:
                try:
                    await self.integration.disable()
                except PluginError as error:
                    self.startup_error = error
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
        integration = (
            {
                "desired_enabled": self.desired_enabled,
                "state": "unavailable",
                "hook_configured": False,
                "runtime": {
                    "state": "stopped",
                    "version": None,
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
            if self.integration is None
            else self.integration.snapshot(self.desired_enabled)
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
            "integration": integration,
            "task": self.task.snapshot,
            "error": None if self.startup_error is None else self.startup_error.as_dict(),
        }

    def start_build(self) -> dict[str, Any]:
        host, builder, lifecycle, integration = self._require_ready()
        module_before = self.lifecycle.snapshot(host)
        enable_after = self.desired_enabled or not bool(module_before.get("installed"))
        if enable_after != self.desired_enabled:
            self.desired_enabled = enable_after
            self._save_preferences()
        task_id = self.task.begin("build_install", BUILD_TASK_STAGES, "开始本地构建")
        self.background = asyncio.create_task(
            self._run_build(host, builder, lifecycle, integration, task_id, enable_after)
        )
        return self.snapshot()

    async def _run_build(
        self,
        host: HostFacts,
        builder: LocalBuilder,
        lifecycle: ModuleLifecycle,
        integration: BridgeIntegration,
        task_id: str,
        enable_after: bool,
    ) -> None:
        was_running = integration.runtime.running or integration.state == "running"
        try:
            if was_running:
                self.task.stage("pause_runtime", "暂停 runtime 与 hook，保留当前模块用于回滚")
                await integration.disable(unload_modules=False)
            module = await builder.build_and_activate(host, task_id)
            if enable_after:
                self.task.stage("resume_runtime", "启动 hook、runtime 与自动桥接")
                await integration.enable()
            else:
                self.task.stage("unload_after_build", "健康核对完成，保持 DS5Bridge 关闭")
                await lifecycle.unload_managed()
            self.task.succeed(
                f"模块已为 {module.get('kernel_release', host.kernel_release)} 构建"
                + ("并启用" if enable_after else "并安装")
            )
            self.startup_error = None
        except asyncio.CancelledError:
            self.task.interrupt_if_running()
            raise
        except PluginError as error:
            if was_running and not integration.runtime.running:
                try:
                    await integration.enable()
                    self.task.log("构建失败后已恢复上一版运行环境")
                except PluginError as restore_error:
                    self.task.log(f"上一版运行环境恢复失败：{restore_error}")
            if not self.store.active():
                self.desired_enabled = False
                self._save_preferences()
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
        _, _, lifecycle, integration = self._require_ready()
        self.desired_enabled = False
        self._save_preferences()
        self.task.begin("delete_modules", DELETE_STAGES, "开始删除模块文件")
        self.background = asyncio.create_task(self._run_delete(lifecycle, integration))
        return self.snapshot()

    async def _run_delete(
        self,
        lifecycle: ModuleLifecycle,
        integration: BridgeIntegration,
    ) -> None:
        try:
            self.task.stage("stop_bridge", "停止 runtime、hook 与蓝牙桥接")
            await integration.disable(unload_modules=False)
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
        host, _, lifecycle, _ = self._require_ready()
        if self.task.running:
            raise PluginError("task_busy", "另一个模块任务正在执行")
        active = self.store.active()
        if active is None or active[1]["kernel_release"] != host.kernel_release:
            raise PluginError("module_missing", "当前内核没有可加载的模块")
        await lifecycle.load(*active)
        self._notify()
        return self.snapshot()

    def start_set_enabled(self, enabled: bool) -> dict[str, Any]:
        _, _, _, integration = self._require_ready()
        if self.task.running:
            raise PluginError("task_busy", "另一个任务正在执行")
        if enabled and not self.store.active():
            raise PluginError("module_missing", "请先为当前 SteamOS 内核构建模块")
        self.desired_enabled = enabled
        self._save_preferences()
        stages = ENABLE_STAGES if enabled else DISABLE_STAGES
        message = "开始启用 DS5Bridge" if enabled else "开始停止 DS5Bridge"
        self.task.begin("enable_bridge" if enabled else "disable_bridge", stages, message)
        self.background = asyncio.create_task(self._run_set_enabled(integration, enabled))
        return self.snapshot()

    async def _run_set_enabled(
        self,
        integration: BridgeIntegration,
        enabled: bool,
    ) -> None:
        try:
            if enabled:
                await integration.enable(self.task.stage)
                # A completed task describes the action that finished, not a
                # live controller state.  The latter changes independently as
                # a pad connects and bridges, and is rendered from runtime
                # status elsewhere in the UI.
                self.task.succeed("DS5Bridge 已启用")
            else:
                await integration.disable(stage=self.task.stage)
                self.task.succeed("DS5Bridge 已停止，hook 与内核模块均已关闭")
            self.startup_error = None
        except asyncio.CancelledError:
            self.task.interrupt_if_running()
            raise
        except PluginError as error:
            if enabled:
                self.desired_enabled = False
                self._save_preferences()
            self.task.fail(error)
        except Exception as error:
            if enabled:
                self.desired_enabled = False
                self._save_preferences()
            self.task.fail(
                PluginError(
                    "integration_internal_error",
                    "DS5Bridge 启停遇到内部错误",
                    "".join(traceback.format_exception_only(type(error), error)).strip(),
                )
            )
        finally:
            self.background = None
            self._notify()

    async def runtime_control(
        self,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        _, _, _, integration = self._require_ready()
        if self.task.running:
            raise PluginError("task_busy", "系统任务执行期间不能修改 runtime 设置")
        if not isinstance(method, str) or not isinstance(params, dict):
            raise PluginError("bad_request", "runtime 设置请求格式无效")
        await integration.control(method, params)
        self._notify()
        return self.snapshot()

    async def shutdown(self) -> None:
        background = self.background
        if background is not None:
            background.cancel()
        await self.runner.cancel_all()
        if background is not None:
            await asyncio.gather(background, return_exceptions=True)
        if self.integration is not None:
            try:
                await self.integration.disable()
            except PluginError as error:
                self.task.log(error.detail or error.message)

    async def prepare_reload(self) -> None:
        background = self.background
        if background is not None:
            background.cancel()
            await self.runner.cancel_all(grace_seconds=0.5)
            await asyncio.gather(background, return_exceptions=True)
        if self.integration is not None:
            await self.integration.prepare_reload()

    def prepare_reload_now(self) -> None:
        """Signal owned work and return within Decky's unload callback."""

        if self.background is not None:
            self.background.cancel()
        self.runner.terminate_all_now()
        if self.integration is not None:
            self.integration.prepare_reload_now()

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
        if self.integration is not None:
            await self.integration.remove_persistent_integration()
        if self.runtime_dir.exists():
            clear_owned_directory(self.runtime_dir)
        if self.settings_dir is not None and self.settings_dir.exists():
            clear_owned_directory(self.settings_dir)
