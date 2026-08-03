from __future__ import annotations

import argparse
import asyncio
import fcntl
import os
import shutil
import stat
import time
import uuid
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from .builder import LocalBuilder
from .errors import PluginError
from .integration import BridgeIntegration, IntegrationPaths, restore_native_bluetooth
from .modules import ModuleLifecycle, ModuleStore
from .payload import KernelPayload
from .platform import CommandPaths, probe_host
from .runner import CommandRunner
from .runtime import RuntimePayload, RuntimeProcess
from .storage import (
    atomic_write_json,
    clear_owned_directory,
    ensure_directory,
    read_json,
    remove_owned_tree,
    thaw_tree,
)

PENDING_DIRECTORY = "pending-uninstall"
WATCH_DIRECTORY = "uninstall-watch"
GENERATION_FILE = "active-generation.json"
MARKER_FILE = "pending-uninstall.json"
LOG_FILE = "pending-uninstall.log"
LOCK_FILE = "pending-uninstall.lock"
DEFAULT_DELAY_SECONDS = 0
WATCH_GRACE_SECONDS = 3
UNINSTALL_INTENT = "decky_uninstall"


class CleanupLog:
    def log(self, message: str) -> None:
        print(message.rstrip(), flush=True)


def _copy_file(source: Path, destination: Path, mode: int = 0o400) -> None:
    if not source.is_file() or source.is_symlink():
        raise PluginError("uninstall_stage_failed", f"卸载清理源文件无效：{source.name}")
    ensure_directory(destination.parent)
    with source.open("rb") as source_handle, destination.open("xb") as target_handle:
        shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
        target_handle.flush()
        os.fsync(target_handle.fileno())
    os.chmod(destination, mode)


def _stage_runtime(
    plugin_dir: Path,
    runtime_dir: Path,
    relative_directory: Path = Path(PENDING_DIRECTORY),
) -> Path:
    pending = runtime_dir / relative_directory
    if pending.exists():
        thaw_tree(pending)
        remove_owned_tree(runtime_dir, pending)
    ensure_directory(pending)
    package_source = plugin_dir / "py_modules/ds5bridge_steamos"
    package_target = pending / "py_modules/ds5bridge_steamos"
    for source in sorted(package_source.glob("*.py")):
        _copy_file(source, package_target / source.name)
    _copy_file(
        plugin_dir / "config/kernel-source.json",
        pending / "plugin/config/kernel-source.json",
    )
    _copy_file(plugin_dir / "config/runtime.json", pending / "plugin/config/runtime.json")
    for name in ("ds5bridge-kernel-source.tar.zst",):
        _copy_file(plugin_dir / "payload/kernel" / name, pending / "plugin/payload/kernel" / name)
    for name, mode in (
        ("bin/ds5bridge-runtime", 0o500),
        ("lib/libds5bridge_bluez_hook.so", 0o400),
        ("contracts/control-api.v1.json", 0o400),
    ):
        _copy_file(
            plugin_dir / "payload/runtime" / name,
            pending / "plugin/payload/runtime" / name,
            mode,
        )
    return pending


def _proc_start_ticks(pid: int, proc_root: Path = Path("/proc")) -> int | None:
    try:
        value = (proc_root / str(pid) / "stat").read_text(encoding="ascii")
        fields = value.rsplit(")", 1)[1].split()
        return int(fields[19])
    except (OSError, UnicodeError, ValueError, IndexError):
        return None


def _spawn_worker(arguments: list[str], python_path: Path, log_path: Path) -> int:
    log_fd = os.open(
        log_path,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    null_fd = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fchmod(log_fd, 0o600)
        return os.posix_spawn(
            arguments[0],
            arguments,
            {
                "PYTHONPATH": str(python_path),
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
            },
            file_actions=(
                (os.POSIX_SPAWN_DUP2, null_fd, 0),
                (os.POSIX_SPAWN_DUP2, log_fd, 1),
                (os.POSIX_SPAWN_DUP2, log_fd, 2),
                (os.POSIX_SPAWN_CLOSE, null_fd),
                (os.POSIX_SPAWN_CLOSE, log_fd),
            ),
        )
    finally:
        os.close(null_fd)
        os.close(log_fd)


def schedule_cleanup(
    plugin_dir: Path,
    runtime_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
    *,
    delay_seconds: int = DEFAULT_DELAY_SECONDS,
    launch: bool = True,
) -> tuple[str, int | None]:
    if delay_seconds < 0 or delay_seconds > 300:
        raise PluginError("uninstall_stage_failed", "卸载延迟无效")
    ensure_directory(runtime_dir)
    if read_json(runtime_dir / MARKER_FILE, default=None) is not None:
        raise PluginError("uninstall_already_running", "已有卸载清理尚未完成")
    pending = _stage_runtime(plugin_dir, runtime_dir)
    token = uuid.uuid4().hex
    marker = {
        "schema": 3,
        "intent": UNINSTALL_INTENT,
        "token": token,
        "created_at": time.time(),
        "staged_plugin": f"{PENDING_DIRECTORY}/plugin",
    }
    atomic_write_json(runtime_dir / MARKER_FILE, marker)
    if not launch:
        return token, None
    arguments = [
        "/usr/bin/python3",
        "-m",
        "ds5bridge_steamos.deferred_uninstall",
        "--run",
        "--runtime-dir",
        str(runtime_dir),
        "--staged-plugin-dir",
        str(pending / "plugin"),
        "--decky-user",
        decky_user,
        "--decky-user-home",
        decky_user_home,
        "--token",
        token,
        "--delay-seconds",
        str(delay_seconds),
    ]
    if settings_dir is not None:
        arguments.extend(("--settings-dir", str(settings_dir)))
    pid = _spawn_worker(arguments, pending / "py_modules", runtime_dir / LOG_FILE)
    return token, pid


def register_generation(
    runtime_dir: Path,
    *,
    parent_pid: int | None = None,
) -> str:
    """Invalidate cleanup watchers from an older plugin process."""

    ensure_directory(runtime_dir)
    parent_pid = os.getpid() if parent_pid is None else parent_pid
    parent_start_ticks = _proc_start_ticks(parent_pid)
    if parent_start_ticks is None:
        raise PluginError("uninstall_stage_failed", "无法记录 Decky 插件进程身份")
    token = uuid.uuid4().hex
    atomic_write_json(
        runtime_dir / GENERATION_FILE,
        {
            "schema": 1,
            "token": token,
            "parent_pid": parent_pid,
            "parent_start_ticks": parent_start_ticks,
            "created_at": time.time(),
        },
    )
    return token


def arm_cleanup_watch(
    plugin_dir: Path,
    runtime_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
    *,
    parent_pid: int | None = None,
    grace_seconds: int = WATCH_GRACE_SECONDS,
    launch: bool = True,
) -> tuple[str, int | None]:
    if grace_seconds < 0 or grace_seconds > 30:
        raise PluginError("uninstall_stage_failed", "卸载观察等待时间无效")
    ensure_directory(runtime_dir)
    parent_pid = os.getpid() if parent_pid is None else parent_pid
    parent_start_ticks = _proc_start_ticks(parent_pid)
    if parent_start_ticks is None:
        raise PluginError("uninstall_stage_failed", "无法记录 Decky 插件进程身份")
    token = uuid.uuid4().hex
    relative_watch = Path(WATCH_DIRECTORY) / token
    watch_root = _stage_runtime(plugin_dir, runtime_dir, relative_watch)
    generation_path = runtime_dir / GENERATION_FILE
    previous_generation = read_json(generation_path, default=None)
    atomic_write_json(
        generation_path,
        {
            "schema": 1,
            "token": token,
            "parent_pid": parent_pid,
            "parent_start_ticks": parent_start_ticks,
            "created_at": time.time(),
        },
    )
    if not launch:
        return token, None
    arguments = [
        "/usr/bin/python3",
        "-m",
        "ds5bridge_steamos.deferred_uninstall",
        "--watch",
        "--runtime-dir",
        str(runtime_dir),
        "--staged-plugin-dir",
        str(watch_root / "plugin"),
        "--watch-root",
        str(watch_root),
        "--watch-token",
        token,
        "--parent-pid",
        str(parent_pid),
        "--parent-start-ticks",
        str(parent_start_ticks),
        "--grace-seconds",
        str(grace_seconds),
        "--decky-user",
        decky_user,
        "--decky-user-home",
        decky_user_home,
    ]
    if settings_dir is not None:
        arguments.extend(("--settings-dir", str(settings_dir)))
    try:
        pid = _spawn_worker(
            arguments,
            watch_root / "py_modules",
            watch_root / LOG_FILE,
        )
    except BaseException:
        if previous_generation is None:
            generation_path.unlink(missing_ok=True)
        else:
            atomic_write_json(generation_path, previous_generation)
        thaw_tree(watch_root)
        remove_owned_tree(runtime_dir, watch_root)
        raise
    return token, pid


def discard_orphan_staging(runtime_dir: Path) -> bool:
    marker_path = runtime_dir / MARKER_FILE
    marker = read_json(marker_path, default=None)
    if marker is not None:
        return False
    removed = False
    pending = runtime_dir / PENDING_DIRECTORY
    if pending.exists():
        thaw_tree(pending)
        remove_owned_tree(runtime_dir, pending)
        removed = True
    for name in (LOG_FILE, LOCK_FILE):
        try:
            (runtime_dir / name).unlink()
            removed = True
        except FileNotFoundError:
            pass
    return removed


def _marker_matches(runtime_dir: Path, token: str) -> bool:
    details = _marker_details(runtime_dir)
    return details is not None and details[0] == token


def _marker_details(runtime_dir: Path) -> tuple[str, Path] | None:
    marker = read_json(runtime_dir / MARKER_FILE, default=None)
    if marker is None:
        return None
    schema = marker.get("schema") if isinstance(marker, dict) else None
    token = marker.get("token") if isinstance(marker, dict) else None
    if (
        not isinstance(marker, dict)
        or schema not in (1, 2, 3)
        or not isinstance(token, str)
        or len(token) != 32
        or any(character not in "0123456789abcdef" for character in token)
    ):
        raise PluginError("invalid_uninstall_state", "卸载清理状态无效")
    if schema == 1:
        relative = Path(PENDING_DIRECTORY) / "plugin"
    else:
        if schema == 3 and marker.get("intent") != UNINSTALL_INTENT:
            raise PluginError("invalid_uninstall_state", "卸载清理意图无效")
        staged = marker.get("staged_plugin")
        if not isinstance(staged, str):
            raise PluginError("invalid_uninstall_state", "卸载清理 payload 状态无效")
        relative = Path(staged)
        parts = relative.parts
        fixed = parts == (PENDING_DIRECTORY, "plugin")
        watched = bool(
            len(parts) == 3
            and parts[0] == WATCH_DIRECTORY
            and len(parts[1]) == 32
            and all(character in "0123456789abcdef" for character in parts[1])
            and parts[2] == "plugin"
        )
        if relative.is_absolute() or not (fixed or watched):
            raise PluginError("invalid_uninstall_state", "卸载清理 payload 路径无效")
    return token, runtime_dir / relative


def _acquire_cleanup_lock(runtime_dir: Path) -> int:
    ensure_directory(runtime_dir)
    runtime_metadata = runtime_dir.lstat()
    descriptor = os.open(
        runtime_dir / LOCK_FILE,
        os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        metadata = os.fstat(descriptor)
        trusted_owner_uids = {os.geteuid(), runtime_metadata.st_uid}
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid not in trusted_owner_uids
            or metadata.st_mode & 0o077
        ):
            raise PluginError("invalid_uninstall_state", "卸载清理锁归属或权限无效")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _discard_watch(runtime_dir: Path, watch_root: Path) -> None:
    if not watch_root.exists():
        return
    expected_parent = runtime_dir / WATCH_DIRECTORY
    if watch_root.parent != expected_parent or len(watch_root.name) != 32:
        raise PluginError("invalid_uninstall_state", "卸载观察目录无效")
    thaw_tree(watch_root)
    remove_owned_tree(runtime_dir, watch_root)


def _cancel_watch_if_unclaimed(runtime_dir: Path, watch_root: Path) -> None:
    lock = _acquire_cleanup_lock(runtime_dir)
    try:
        if _marker_details(runtime_dir) is None:
            _discard_watch(runtime_dir, watch_root)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


def _claim_watched_cleanup(
    runtime_dir: Path,
    watch_root: Path,
) -> str | None:
    descriptor = _acquire_cleanup_lock(runtime_dir)
    try:
        if _marker_details(runtime_dir) is not None:
            return None
        token = uuid.uuid4().hex
        relative = (watch_root / "plugin").relative_to(runtime_dir)
        atomic_write_json(
            runtime_dir / MARKER_FILE,
            {
                "schema": 3,
                "intent": UNINSTALL_INTENT,
                "token": token,
                "created_at": time.time(),
                "staged_plugin": relative.as_posix(),
            },
        )
        return token
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


async def watch_for_uninstall(
    runtime_dir: Path,
    staged_plugin_dir: Path,
    watch_root: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
    watch_token: str,
    parent_pid: int,
    parent_start_ticks: int,
    grace_seconds: int,
) -> bool:
    while _proc_start_ticks(parent_pid) == parent_start_ticks:
        await asyncio.sleep(0.25)
    await asyncio.sleep(grace_seconds)
    if not runtime_dir.exists():
        return False
    generation = read_json(runtime_dir / GENERATION_FILE, default=None)
    if not isinstance(generation, dict) or generation.get("schema") != 1:
        raise PluginError("invalid_uninstall_state", "插件代次状态无效")
    current_token = generation.get("token")
    if not isinstance(current_token, str):
        raise PluginError("invalid_uninstall_state", "插件代次标识无效")
    if current_token != watch_token:
        _cancel_watch_if_unclaimed(runtime_dir, watch_root)
        return False
    cleanup_token = _claim_watched_cleanup(runtime_dir, watch_root)
    if cleanup_token is None:
        return False
    return await execute_cleanup(
        runtime_dir,
        staged_plugin_dir,
        settings_dir,
        decky_user,
        decky_user_home,
        cleanup_token,
        0,
    )


async def _run_cleanup(
    runtime_dir: Path,
    staged_plugin_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
) -> None:
    failures: list[str] = []

    async def attempt(label: str, operation: Awaitable[Any]) -> None:
        try:
            await operation
            print(f"completed: {label}", flush=True)
        except Exception as error:
            message = f"{label}: {error}"
            failures.append(message)
            print(f"failed: {message}", flush=True)

    runner = CommandRunner()
    store = ModuleStore(runtime_dir)
    lifecycle = ModuleLifecycle(store, runner, CommandPaths())
    paths = IntegrationPaths.for_user_home(decky_user_home)

    runtime_payload: RuntimePayload | None = None
    try:
        runtime_payload = RuntimePayload.load(staged_plugin_dir)
    except Exception as error:
        failures.append(f"读取 runtime payload: {error}")
    if runtime_payload is not None:
        runtime = RuntimeProcess(
            runtime_payload,
            paths.run_root,
            paths.state_root / "runtime",
        )
        await attempt("停止 runtime", runtime.stop())

    await attempt(
        "恢复原生 BlueZ",
        restore_native_bluetooth(runner, CommandPaths(), paths),
    )
    await attempt("卸载并删除内核模块", lifecycle.delete_modules())

    host = None
    try:
        host = await asyncio.to_thread(probe_host, decky_user, decky_user_home)
    except Exception as error:
        failures.append(f"读取 SteamOS 主机身份: {error}")
    payload = None
    try:
        payload = KernelPayload.load(staged_plugin_dir, runtime_dir)
    except Exception as error:
        failures.append(f"读取内核源码配置: {error}")

    if host is not None and payload is not None:
        builder = LocalBuilder(
            runtime_dir,
            payload,
            runner,
            CleanupLog(),  # type: ignore[arg-type]
            store,
            lifecycle,
        )
        await attempt("删除 builder 镜像与下载缓存", builder.remove_builder(host))
    elif (runtime_dir / "cache").exists():
        failures.append("删除 builder 镜像与下载缓存: 无法确认主机或 builder 身份")

    if host is not None and runtime_payload is not None:
        integration = BridgeIntegration(
            host,
            runtime_payload,
            store,
            lifecycle,
            runner,
            paths,
        )
        await attempt("删除持久系统集成", integration.remove_persistent_integration())
    elif (
        paths.run_root.exists()
        or paths.state_root.exists()
        or paths.wireplumber_rule.exists()
        or paths.wireplumber_script.exists()
        or paths.legacy_wireplumber_script.exists()
    ):
        failures.append("删除持久系统集成: 无法确认主机或 runtime 身份")

    if failures:
        raise PluginError(
            "uninstall_cleanup_incomplete",
            "DS5Bridge 卸载清理未完全完成",
            " | ".join(failures),
        )
    if runtime_dir.exists():
        clear_owned_directory(runtime_dir)
    if settings_dir is not None and settings_dir.exists():
        clear_owned_directory(settings_dir)


async def execute_cleanup(
    runtime_dir: Path,
    staged_plugin_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
    token: str,
    delay_seconds: int,
) -> bool:
    await asyncio.sleep(delay_seconds)
    lock = _acquire_cleanup_lock(runtime_dir)
    try:
        if not _marker_matches(runtime_dir, token):
            return False
        await _run_cleanup(
            runtime_dir,
            staged_plugin_dir,
            settings_dir,
            decky_user,
            decky_user_home,
        )
        return True
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


async def recover_cleanup(
    runtime_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
) -> bool:
    marker = read_json(runtime_dir / MARKER_FILE, default=None)
    if isinstance(marker, dict) and marker.get("schema") == 2:
        staged = marker.get("staged_plugin")
        if isinstance(staged, str):
            relative = Path(staged)
            parts = relative.parts
            legacy_watch = bool(
                len(parts) == 3
                and parts[0] == WATCH_DIRECTORY
                and len(parts[1]) == 32
                and all(character in "0123456789abcdef" for character in parts[1])
                and parts[2] == "plugin"
            )
            if legacy_watch:
                lock = _acquire_cleanup_lock(runtime_dir)
                try:
                    current = read_json(runtime_dir / MARKER_FILE, default=None)
                    if current == marker:
                        (runtime_dir / MARKER_FILE).unlink()
                        watch_root = runtime_dir / WATCH_DIRECTORY / parts[1]
                        _discard_watch(runtime_dir, watch_root)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    os.close(lock)
                discard_orphan_staging(runtime_dir)
                return False
    marker = _marker_details(runtime_dir)
    if marker is None:
        discard_orphan_staging(runtime_dir)
        return False
    token, staged_plugin_dir = marker
    return await execute_cleanup(
        runtime_dir,
        staged_plugin_dir,
        settings_dir,
        decky_user,
        decky_user_home,
        token,
        0,
    )


def _path(value: str) -> Path:
    return Path(value).resolve()


def main() -> int:
    os.chdir("/")
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--watch", action="store_true")
    parser.add_argument("--runtime-dir", required=True, type=_path)
    parser.add_argument("--staged-plugin-dir", required=True, type=_path)
    parser.add_argument("--settings-dir", type=_path)
    parser.add_argument("--decky-user", required=True)
    parser.add_argument("--decky-user-home", required=True)
    parser.add_argument("--token")
    parser.add_argument("--delay-seconds", type=int)
    parser.add_argument("--watch-root", type=_path)
    parser.add_argument("--watch-token")
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--parent-start-ticks", type=int)
    parser.add_argument("--grace-seconds", type=int)
    arguments = parser.parse_args()
    try:
        if arguments.run:
            if arguments.token is None or arguments.delay_seconds is None:
                parser.error("--run requires --token and --delay-seconds")
            cleaned = asyncio.run(
                execute_cleanup(
                    arguments.runtime_dir,
                    arguments.staged_plugin_dir,
                    arguments.settings_dir,
                    arguments.decky_user,
                    arguments.decky_user_home,
                    arguments.token,
                    arguments.delay_seconds,
                )
            )
        else:
            if (
                arguments.watch_root is None
                or arguments.watch_token is None
                or arguments.parent_pid is None
                or arguments.parent_start_ticks is None
                or arguments.grace_seconds is None
            ):
                parser.error("--watch requires its watch identity arguments")
            cleaned = asyncio.run(
                watch_for_uninstall(
                    arguments.runtime_dir,
                    arguments.staged_plugin_dir,
                    arguments.watch_root,
                    arguments.settings_dir,
                    arguments.decky_user,
                    arguments.decky_user_home,
                    arguments.watch_token,
                    arguments.parent_pid,
                    arguments.parent_start_ticks,
                    arguments.grace_seconds,
                )
            )
    except Exception as error:
        print(f"DS5Bridge uninstall worker failed: {error}", flush=True)
        return 1
    message = "DS5Bridge uninstall completed" if cleaned else "DS5Bridge uninstall not required"
    print(message, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
