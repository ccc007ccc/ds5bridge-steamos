from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from .builder import LocalBuilder
from .errors import PluginError
from .integration import BridgeIntegration
from .modules import ModuleLifecycle, ModuleStore
from .payload import KernelPayload
from .platform import probe_host
from .runner import CommandRunner
from .runtime import RuntimePayload
from .storage import (
    atomic_write_json,
    ensure_directory,
    read_json,
    remove_owned_tree,
    thaw_tree,
)

PENDING_DIRECTORY = "pending-uninstall"
MARKER_FILE = "pending-uninstall.json"
LOG_FILE = "pending-uninstall.log"
DEFAULT_DELAY_SECONDS = 15


class CleanupLog:
    def log(self, _: str) -> None:
        return


def _copy_file(source: Path, destination: Path, mode: int = 0o400) -> None:
    if not source.is_file() or source.is_symlink():
        raise PluginError("uninstall_stage_failed", f"卸载清理源文件无效：{source.name}")
    ensure_directory(destination.parent)
    with source.open("rb") as source_handle, destination.open("xb") as target_handle:
        shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
        target_handle.flush()
        os.fsync(target_handle.fileno())
    os.chmod(destination, mode)


def _stage_runtime(plugin_dir: Path, runtime_dir: Path) -> Path:
    pending = runtime_dir / PENDING_DIRECTORY
    if pending.exists():
        thaw_tree(pending)
        remove_owned_tree(runtime_dir, pending)
    ensure_directory(pending)
    package_source = plugin_dir / "py_modules/ds5bridge_steamos"
    package_target = pending / "py_modules/ds5bridge_steamos"
    for source in sorted(package_source.glob("*.py")):
        _copy_file(source, package_target / source.name)
    _copy_file(plugin_dir / "config/kernel-source.json", pending / "plugin/config/kernel-source.json")
    _copy_file(plugin_dir / "config/runtime.json", pending / "plugin/config/runtime.json")
    for name in (
        "ds5bridge-kernel-source.tar.zst",
        "ds5bridge-local-build-plan.json",
        "ds5bridge-steamos-builder.json",
    ):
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


def schedule_cleanup(
    plugin_dir: Path,
    runtime_dir: Path,
    settings_dir: Path | None,
    decky_user: str,
    decky_user_home: str,
    *,
    delay_seconds: int = DEFAULT_DELAY_SECONDS,
    launch: bool = True,
) -> str:
    if delay_seconds < 0 or delay_seconds > 300:
        raise PluginError("uninstall_stage_failed", "卸载延迟无效")
    ensure_directory(runtime_dir)
    pending = _stage_runtime(plugin_dir, runtime_dir)
    token = uuid.uuid4().hex
    marker = {
        "schema": 1,
        "token": token,
        "created_at": time.time(),
    }
    atomic_write_json(runtime_dir / MARKER_FILE, marker)
    if not launch:
        return token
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
    log_path = runtime_dir / LOG_FILE
    with log_path.open("ab", buffering=0) as log:
        os.chmod(log_path, 0o600)
        subprocess.Popen(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            cwd="/",
            env={
                "PYTHONPATH": str(pending / "py_modules"),
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
            },
            start_new_session=True,
            close_fds=True,
        )
    return token


def cancel_cleanup(runtime_dir: Path) -> str | None:
    marker_path = runtime_dir / MARKER_FILE
    marker = read_json(marker_path, default=None)
    token: str | None = None
    if marker is not None:
        if (
            not isinstance(marker, dict)
            or marker.get("schema") != 1
            or not isinstance(marker.get("token"), str)
        ):
            raise PluginError("invalid_uninstall_state", "延迟卸载状态无效")
        token = marker["token"]
        marker_path.unlink()
    pending = runtime_dir / PENDING_DIRECTORY
    if pending.exists():
        thaw_tree(pending)
        remove_owned_tree(runtime_dir, pending)
    try:
        (runtime_dir / LOG_FILE).unlink()
    except FileNotFoundError:
        pass
    return token


def _marker_matches(runtime_dir: Path, token: str) -> bool:
    marker = read_json(runtime_dir / MARKER_FILE, default=None)
    return bool(
        isinstance(marker, dict)
        and marker.get("schema") == 1
        and marker.get("token") == token
    )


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
    if not _marker_matches(runtime_dir, token):
        return False
    host = await asyncio.to_thread(probe_host, decky_user, decky_user_home)
    payload = KernelPayload.load(staged_plugin_dir, runtime_dir)
    runtime_payload = RuntimePayload.load(staged_plugin_dir)
    runner = CommandRunner()
    store = ModuleStore(runtime_dir)
    lifecycle = ModuleLifecycle(store, runner, host.commands)
    integration = BridgeIntegration(host, runtime_payload, store, lifecycle, runner)
    builder = LocalBuilder(
        runtime_dir,
        payload,
        runner,
        CleanupLog(),  # type: ignore[arg-type]
        store,
        lifecycle,
    )
    await integration.disable()
    await lifecycle.delete_modules()
    await builder.remove_builder(host)
    await integration.remove_persistent_integration()
    if runtime_dir.exists():
        thaw_tree(runtime_dir)
        remove_owned_tree(runtime_dir.parent, runtime_dir)
    if settings_dir is not None and settings_dir.exists():
        remove_owned_tree(settings_dir.parent, settings_dir)
    return True


def _path(value: str) -> Path:
    return Path(value).resolve()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--runtime-dir", required=True, type=_path)
    parser.add_argument("--staged-plugin-dir", required=True, type=_path)
    parser.add_argument("--settings-dir", type=_path)
    parser.add_argument("--decky-user", required=True)
    parser.add_argument("--decky-user-home", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--delay-seconds", required=True, type=int)
    arguments = parser.parse_args()
    if not arguments.run:
        parser.error("--run is required")
    try:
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
    except Exception as error:
        print(f"DS5Bridge deferred uninstall failed: {error}", flush=True)
        return 1
    print("DS5Bridge deferred uninstall completed" if cleaned else "DS5Bridge update canceled uninstall", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
