from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .errors import PluginError
from .storage import atomic_write_json, ensure_directory, read_json
from .task import sanitize_log

PROTOCOL_VERSION = 19
MONITOR_HZ = 2
START_TIMEOUT_SECONDS = 10.0
STOP_TIMEOUT_SECONDS = 20.0
MAX_RUNTIME_LOG_LINES = 100
EXECUTION_DIRECTORY = "executables"
MAX_EXECUTION_BINARY_BYTES = 64 * 1024 * 1024

_EXECUTION_NAME = re.compile(r"^ds5bridge-runtime-([0-9a-f]{64})$")
_EXECUTION_TEMP_PREFIX = ".ds5bridge-runtime."

CONTROL_METHODS = {
    "settings.reset",
    "input.poll",
    "audio.set",
    "controller.tuning",
    "controller.idle_disconnect",
    "audio.buffer",
    "audio.pace",
    "audio.trim",
    "audio.test",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_private_directory(path: Path) -> None:
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_mode & 0o022
    ):
        raise PluginError("unsafe_runtime_path", f"runtime 执行目录不安全：{path}")


def _validate_execution_binary(path: Path, digest: str, size: int) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise PluginError("runtime_snapshot_failed", "无法核对 runtime 执行快照", str(error)) from error
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_nlink != 1
        or metadata.st_size != size
        or metadata.st_mode & 0o222
        or not metadata.st_mode & stat.S_IXUSR
        or sha256_file(path) != digest
    ):
        raise PluginError("runtime_snapshot_conflict", "runtime 执行快照校验失败")


def remove_execution_snapshots(run_root: Path) -> None:
    root = run_root / EXECUTION_DIRECTORY
    try:
        root.lstat()
    except FileNotFoundError:
        return
    _validate_private_directory(root)
    for child in root.iterdir():
        try:
            metadata = child.lstat()
        except OSError as error:
            raise PluginError("runtime_snapshot_conflict", "无法核对 runtime 执行快照", str(error)) from error
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_ISLNK(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1
            or metadata.st_size > MAX_EXECUTION_BINARY_BYTES
            or metadata.st_mode & 0o022
        ):
            raise PluginError("runtime_snapshot_conflict", f"拒绝清理未知 runtime 快照：{child}")
        match = _EXECUTION_NAME.fullmatch(child.name)
        if match is not None:
            if sha256_file(child) != match.group(1):
                raise PluginError("runtime_snapshot_conflict", f"runtime 快照哈希不匹配：{child}")
        elif not child.name.startswith(_EXECUTION_TEMP_PREFIX):
            raise PluginError("runtime_snapshot_conflict", f"拒绝清理未知 runtime 快照：{child}")
        child.unlink()
    root.rmdir()


class RuntimePayload:
    def __init__(self, plugin_dir: Path, pin: dict[str, Any]) -> None:
        self.plugin_dir = plugin_dir
        self.pin = pin
        self.root = plugin_dir / "payload/runtime"
        self.binary = self.root / "bin/ds5bridge-runtime"
        self.hook = self.root / "lib/libds5bridge_bluez_hook.so"
        self.contract = self.root / "contracts/control-api.v1.json"

    @classmethod
    def load(cls, plugin_dir: Path) -> RuntimePayload:
        pin = read_json(plugin_dir / "config/runtime.json")
        if not isinstance(pin, dict):
            raise PluginError("invalid_runtime_payload", "runtime 固定配置无效")
        payload = cls(plugin_dir, pin)
        payload.validate()
        return payload

    @property
    def version(self) -> str:
        value = self.pin.get("version")
        if not isinstance(value, str):
            raise PluginError("invalid_runtime_payload", "runtime 版本无效")
        return value

    def descriptor(self, relative: str) -> dict[str, Any]:
        value = self.pin.get("files", {}).get(relative)
        if not isinstance(value, dict):
            raise PluginError("invalid_runtime_payload", f"runtime 文件未固定：{relative}")
        return value

    def validate(self) -> None:
        if (
            self.pin.get("schema") != 1
            or self.pin.get("architecture") != "x86_64-unknown-linux-gnu"
            or self.pin.get("protocol_version") != PROTOCOL_VERSION
        ):
            raise PluginError("invalid_runtime_payload", "runtime 固定配置与插件不兼容")
        paths = {
            "bin/ds5bridge-runtime": self.binary,
            "lib/libds5bridge_bluez_hook.so": self.hook,
            "contracts/control-api.v1.json": self.contract,
        }
        if set(self.pin.get("files", {})) != set(paths):
            raise PluginError("invalid_runtime_payload", "runtime 固定文件集合无效")
        for relative, path in paths.items():
            descriptor = self.descriptor(relative)
            try:
                metadata = path.lstat()
            except OSError as error:
                raise PluginError(
                    "invalid_runtime_payload",
                    f"runtime 文件缺失：{relative}",
                    str(error),
                ) from error
            if (
                not stat.S_ISREG(metadata.st_mode)
                or stat.S_ISLNK(metadata.st_mode)
                or metadata.st_nlink != 1
                or metadata.st_size != descriptor.get("size")
                or sha256_file(path) != descriptor.get("sha256")
            ):
                raise PluginError("invalid_runtime_payload", f"runtime 文件校验失败：{relative}")
        if not os.access(self.binary, os.X_OK):
            raise PluginError("invalid_runtime_payload", "runtime 二进制不可执行")
        contract = read_json(self.contract)
        methods = contract.get("methods", []) if isinstance(contract, dict) else []
        advertised = {
            method.get("name") for method in methods if isinstance(method, dict)
        }
        if (
            not isinstance(contract, dict)
            or contract.get("protocol_version") != PROTOCOL_VERSION
            or not CONTROL_METHODS.issubset(advertised)
            or not {"status", "subscribe", "bridge.stop"}.issubset(advertised)
        ):
            raise PluginError("invalid_runtime_payload", "runtime 控制合同无效")

    def materialize_binary(self, run_root: Path) -> Path:
        """Create an immutable execution inode outside Decky's update target."""

        self.validate()
        descriptor = self.descriptor("bin/ds5bridge-runtime")
        digest = descriptor.get("sha256")
        size = descriptor.get("size")
        if (
            not isinstance(digest, str)
            or _EXECUTION_NAME.fullmatch(f"ds5bridge-runtime-{digest}") is None
            or not isinstance(size, int)
            or size <= 0
            or size > MAX_EXECUTION_BINARY_BYTES
        ):
            raise PluginError("invalid_runtime_payload", "runtime 二进制描述无效")
        ensure_directory(run_root)
        _validate_private_directory(run_root)
        execution_root = run_root / EXECUTION_DIRECTORY
        ensure_directory(execution_root)
        _validate_private_directory(execution_root)
        destination = execution_root / f"ds5bridge-runtime-{digest}"
        try:
            destination.lstat()
        except FileNotFoundError:
            descriptor_fd, temporary_name = tempfile.mkstemp(
                prefix=_EXECUTION_TEMP_PREFIX,
                dir=execution_root,
            )
            temporary = Path(temporary_name)
            try:
                os.fchmod(descriptor_fd, 0o500)
                with os.fdopen(descriptor_fd, "wb", closefd=True) as target, self.binary.open(
                    "rb"
                ) as source:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                _validate_execution_binary(temporary, digest, size)
                os.replace(temporary, destination)
                directory_fd = os.open(execution_root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        _validate_execution_binary(destination, digest, size)
        return destination


class RuntimeProcess:
    def __init__(
        self,
        payload: RuntimePayload,
        run_root: Path,
        state_root: Path,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.payload = payload
        self.run_root = run_root
        self.runtime_dir = run_root / "runtime"
        self.socket_path = self.runtime_dir / "control.sock"
        self.receipt_path = run_root / "runtime-process.json"
        self.state_root = state_root
        self.on_change = on_change
        self.process: asyncio.subprocess.Process | None = None
        self.monitor_task: asyncio.Task[None] | None = None
        self.watch_task: asyncio.Task[None] | None = None
        self.log_tasks: list[asyncio.Task[None]] = []
        self.running = False
        self.stopping = False
        self.status: dict[str, Any] | None = None
        self.telemetry: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None
        self.logs: list[str] = []
        self._next_id = 1

    def _notify(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def _log(self, line: str) -> None:
        value = sanitize_log(line)
        if not value:
            return
        self.logs.append(value)
        self.logs = self.logs[-MAX_RUNTIME_LOG_LINES:]
        self._notify()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": "running" if self.running else "stopped",
            "version": self.payload.version,
            "protocol_version": PROTOCOL_VERSION,
            "pid": None if self.process is None else self.process.pid,
            "status": self.status,
            "telemetry": self.telemetry,
            "error": self.error,
            "log": list(self.logs),
        }

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(self.socket_path),
                timeout=timeout,
            )
        except (OSError, TimeoutError) as error:
            raise PluginError("runtime_unavailable", "runtime 控制接口不可用", str(error)) from error
        try:
            encoded = json.dumps(
                {"id": request_id, "method": method, "params": params or {}},
                separators=(",", ":"),
            ).encode("utf-8") + b"\n"
            writer.write(encoded)
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if not line:
                    raise PluginError("runtime_unavailable", "runtime 控制连接已关闭")
                try:
                    message = json.loads(line)
                except (UnicodeError, json.JSONDecodeError) as error:
                    raise PluginError("runtime_protocol_error", "runtime 返回了无效消息", str(error)) from error
                if not isinstance(message, dict) or message.get("version") != PROTOCOL_VERSION:
                    raise PluginError("runtime_protocol_error", "runtime 控制协议版本不兼容")
                if message.get("id") != request_id:
                    continue
                error = message.get("error")
                if isinstance(error, dict):
                    code = str(error.get("code", "internal"))
                    raise PluginError(f"runtime_{code}", str(error.get("message", "runtime 操作失败")))
                result = message.get("result")
                if not isinstance(result, dict):
                    raise PluginError("runtime_protocol_error", "runtime 返回结果格式无效")
                return result
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def control(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method not in CONTROL_METHODS:
            raise PluginError("unsupported_runtime_method", f"插件不允许调用 runtime 方法：{method}")
        if not self.running:
            raise PluginError("runtime_unavailable", "请先启用 DS5Bridge")
        result = await self.request(method, params)
        if method not in {"audio.buffer", "audio.pace", "audio.test"}:
            self.status = result
        else:
            try:
                self.status = await self.request("status")
            except PluginError:
                pass
        self._notify()
        return result

    @staticmethod
    def _proc_start_ticks(pid: int, proc_root: Path = Path("/proc")) -> int | None:
        try:
            value = (proc_root / str(pid) / "stat").read_text(encoding="ascii")
            fields = value.rsplit(")", 1)[1].split()
            return int(fields[19])
        except (OSError, UnicodeError, ValueError, IndexError):
            return None

    def _owned_receipt_pid(self) -> int | None:
        receipt = read_json(self.receipt_path, default=None)
        if receipt is None:
            return None
        receipt_digest = receipt.get("executable_sha256") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt, dict)
            or receipt.get("schema") != 1
            or not isinstance(receipt.get("pid"), int)
            or not isinstance(receipt.get("start_ticks"), int)
            or not isinstance(receipt_digest, str)
            or len(receipt_digest) != 64
            or any(character not in "0123456789abcdef" for character in receipt_digest)
        ):
            raise PluginError("runtime_conflict", "runtime 进程收据无效")
        pid = receipt["pid"]
        start_ticks = self._proc_start_ticks(pid)
        if start_ticks is None:
            self.receipt_path.unlink(missing_ok=True)
            return None
        if start_ticks != receipt["start_ticks"]:
            raise PluginError("runtime_conflict", "runtime PID 已被其他进程复用")
        executable = Path("/proc") / str(pid) / "exe"
        try:
            digest = sha256_file(executable)
        except OSError as error:
            raise PluginError("runtime_conflict", "无法确认遗留 runtime 进程归属", str(error)) from error
        if digest != receipt_digest:
            raise PluginError("runtime_conflict", "遗留进程与 DS5Bridge runtime 收据不匹配")
        return pid

    async def _stop_pid(self, pid: int) -> None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._proc_start_ticks(pid) is None:
                return
            await asyncio.sleep(0.1)
        raise PluginError("runtime_stop_timeout", "runtime 未能在安全时限内停止")

    async def _cancel_observers(self) -> None:
        tasks = [self.monitor_task, self.watch_task, *self.log_tasks]
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in tasks if task is not None),
            return_exceptions=True,
        )
        self.monitor_task = None
        self.watch_task = None
        self.log_tasks = []

    def _cancel_observers_for_reload(self) -> None:
        for task in (self.monitor_task, self.watch_task, *self.log_tasks):
            if task is not None and not task.done():
                task.cancel()
        self.monitor_task = None
        self.watch_task = None
        self.log_tasks = []

    async def _consume(self, stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while True:
            line = await stream.readline()
            if not line:
                return
            self._log(line.decode("utf-8", errors="replace"))

    async def _watch(self, process: asyncio.subprocess.Process) -> None:
        return_code = await process.wait()
        if not self.stopping:
            self.running = False
            self.status = None
            self.telemetry = None
            self.error = {
                "code": "runtime_exited",
                "message": f"runtime 意外退出（exit {return_code}）",
                "detail": self.logs[-1] if self.logs else None,
            }
            self._notify()

    async def _monitor(self) -> None:
        while self.running and not self.stopping:
            try:
                reader, writer = await asyncio.open_unix_connection(self.socket_path)
                writer.write(
                    (
                        json.dumps({"id": 1, "method": "status", "params": {}})
                        + "\n"
                        + json.dumps(
                            {"id": 2, "method": "subscribe", "params": {"hz": MONITOR_HZ}}
                        )
                        + "\n"
                    ).encode("utf-8")
                )
                await writer.drain()
                while self.running and not self.stopping:
                    line = await reader.readline()
                    if not line:
                        break
                    message = json.loads(line)
                    if not isinstance(message, dict) or message.get("version") != PROTOCOL_VERSION:
                        raise PluginError("runtime_protocol_error", "runtime 事件协议版本不兼容")
                    if message.get("id") == 1 and isinstance(message.get("result"), dict):
                        self.status = message["result"]
                        self.error = None
                        self._notify()
                    elif message.get("event") == "status" and isinstance(message.get("data"), dict):
                        self.status = message["data"]
                        self.error = None
                        self._notify()
                    elif message.get("event") == "telemetry" and isinstance(message.get("data"), dict):
                        self.telemetry = message["data"]
                        self._notify()
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
            except asyncio.CancelledError:
                raise
            except (OSError, UnicodeError, json.JSONDecodeError, PluginError) as error:
                if self.running and not self.stopping:
                    self.error = {
                        "code": "runtime_monitor_error",
                        "message": "runtime 状态连接中断，正在重连",
                        "detail": str(error),
                    }
                    self._notify()
                    await asyncio.sleep(0.5)

    async def start(self) -> dict[str, Any]:
        if self.running:
            return self.status or await self.request("status")
        executable = self.payload.materialize_binary(self.run_root)
        ensure_directory(self.run_root)
        ensure_directory(self.runtime_dir)
        ensure_directory(self.state_root)
        stale_pid = self._owned_receipt_pid()
        if stale_pid is not None:
            await self._stop_pid(stale_pid)
            self.receipt_path.unlink(missing_ok=True)

        self.stopping = False
        self.error = None
        self.status = None
        self.telemetry = None
        try:
            process = await asyncio.create_subprocess_exec(
                str(executable),
                "--runtime-dir",
                str(self.runtime_dir),
                "--state-dir",
                str(self.state_root),
                "--quiet",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd="/",
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
                start_new_session=True,
            )
        except OSError as error:
            raise PluginError("runtime_start_failed", "无法启动 runtime", str(error)) from error
        self.process = process
        start_ticks = self._proc_start_ticks(process.pid)
        if start_ticks is None:
            process.terminate()
            await process.wait()
            raise PluginError("runtime_start_failed", "无法记录 runtime 进程身份")
        atomic_write_json(
            self.receipt_path,
            {
                "schema": 1,
                "pid": process.pid,
                "start_ticks": start_ticks,
                "executable_sha256": self.payload.descriptor("bin/ds5bridge-runtime")["sha256"],
            },
        )
        self.log_tasks = [
            asyncio.create_task(self._consume(process.stdout)),
            asyncio.create_task(self._consume(process.stderr)),
        ]
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        last_error: PluginError | None = None
        while time.monotonic() < deadline and process.returncode is None:
            try:
                self.status = await self.request("status", timeout=1.0)
                break
            except PluginError as error:
                last_error = error
                await asyncio.sleep(0.1)
        if self.status is None:
            self.stopping = True
            stopped = process.returncode is not None
            if not stopped:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=STOP_TIMEOUT_SECONDS)
                    stopped = True
                except TimeoutError:
                    stopped = False
            if stopped:
                self.receipt_path.unlink(missing_ok=True)
            detail = str(last_error) if last_error is not None else f"exit {process.returncode}"
            if not stopped:
                detail += "; runtime also did not stop within the safety timeout"
            raise PluginError("runtime_start_failed", "runtime 启动后没有提供控制接口", detail)
        self.running = True
        self.watch_task = asyncio.create_task(self._watch(process))
        self.monitor_task = asyncio.create_task(self._monitor())
        self._notify()
        return self.status

    async def stop(self) -> None:
        self.stopping = True
        if self.running:
            try:
                await self.request("bridge.stop", timeout=5.0)
            except PluginError as error:
                self._log(f"停止桥接控制请求未完成：{error}")
        process = self.process
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=STOP_TIMEOUT_SECONDS)
            except TimeoutError as error:
                self.stopping = False
                raise PluginError("runtime_stop_timeout", "runtime 未能在安全时限内停止") from error
        elif process is None:
            pid = self._owned_receipt_pid()
            if pid is not None:
                await self._stop_pid(pid)

        self.running = False
        await self._cancel_observers()
        self.process = None
        self.receipt_path.unlink(missing_ok=True)
        self.status = None
        self.telemetry = None
        self.error = None
        self.stopping = False
        self._notify()

    def stop_for_reload_now(self) -> None:
        """Signal the owned runtime without awaiting process or socket cleanup.

        Hook, Bluetooth and module teardown belongs to an explicit user stop or
        the independent uninstall worker.  The receipt is deliberately retained
        after a signal so the next plugin instance can safely finish the
        cross-version handover instead of losing ownership of an orphan.
        """

        self.stopping = True
        process = self.process
        pid = process.pid if process is not None and process.returncode is None else None
        if pid is None:
            pid = self._owned_receipt_pid()
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                self.receipt_path.unlink(missing_ok=True)
            else:
                value = "runtime 已收到退出信号；保留进程收据供新版插件接管"
                self.logs.append(value)
                self.logs = self.logs[-MAX_RUNTIME_LOG_LINES:]
        else:
            self.receipt_path.unlink(missing_ok=True)
        self.running = False
        self._cancel_observers_for_reload()
        self.process = None
        self.status = None
        self.telemetry = None
        self.error = None
        self.stopping = False

    async def stop_for_reload(self) -> None:
        self.stop_for_reload_now()
