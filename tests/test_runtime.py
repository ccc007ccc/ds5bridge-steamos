from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.runtime import (
    PROTOCOL_VERSION,
    RuntimePayload,
    RuntimeProcess,
    remove_execution_snapshots,
    sha256_file,
)


RUNTIME_METHODS = [
    "status",
    "subscribe",
    "bridge.stop",
    "settings.reset",
    "input.poll",
    "audio.set",
    "controller.tuning",
    "controller.idle_disconnect",
    "audio.buffer",
    "audio.pace",
    "audio.trim",
    "audio.test",
]


def create_payload_fixture(root: Path, binary_bytes: bytes) -> tuple[RuntimePayload, Path]:
    binary = root / "payload/runtime/bin/ds5bridge-runtime"
    hook = root / "payload/runtime/lib/libds5bridge_bluez_hook.so"
    contract = root / "payload/runtime/contracts/control-api.v1.json"
    for path in (binary, hook, contract):
        path.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(binary_bytes)
    binary.chmod(0o755)
    hook.write_bytes(b"hook")
    contract.write_text(
        json.dumps(
            {
                "protocol_version": PROTOCOL_VERSION,
                "methods": [{"name": method} for method in RUNTIME_METHODS],
            }
        ),
        encoding="utf-8",
    )
    files = {}
    for relative, path in {
        "bin/ds5bridge-runtime": binary,
        "lib/libds5bridge_bluez_hook.so": hook,
        "contracts/control-api.v1.json": contract,
    }.items():
        files[relative] = {
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    config = root / "config/runtime.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps(
            {
                "schema": 1,
                "architecture": "x86_64-unknown-linux-gnu",
                "version": "0.2.0-alpha.1",
                "protocol_version": PROTOCOL_VERSION,
                "files": files,
            }
        ),
        encoding="utf-8",
    )
    return RuntimePayload.load(root), binary


class RuntimePayloadTests(unittest.TestCase):
    def test_pinned_runtime_payload_matches_release_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload, _ = create_payload_fixture(root, b"#!/bin/sh\n")

            self.assertEqual(payload.version, "0.2.0-alpha.1")
            self.assertTrue(payload.binary.is_file())
            self.assertTrue(payload.hook.is_file())

    def test_running_snapshot_does_not_block_decky_payload_replacement(self) -> None:
        sleep_name = shutil.which("sleep")
        self.assertIsNotNone(sleep_name)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload, packaged_binary = create_payload_fixture(
                root,
                Path(str(sleep_name)).read_bytes(),
            )
            run_root = root / "run"
            execution_binary = payload.materialize_binary(run_root)

            self.assertNotEqual(execution_binary, packaged_binary)
            self.assertEqual(sha256_file(execution_binary), sha256_file(packaged_binary))
            self.assertEqual(execution_binary.stat().st_mode & 0o777, 0o500)

            process = subprocess.Popen(
                [str(execution_binary), "30"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                packaged_binary.write_bytes(b"new Decky payload")
                self.assertIsNone(process.poll())
            finally:
                process.terminate()
                process.wait(timeout=5)

            remove_execution_snapshots(run_root)
            self.assertFalse((run_root / "executables").exists())


class RuntimeControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_process_starts_the_materialized_executable(self) -> None:
        class FakeProcess:
            pid = 4321

            def __init__(self) -> None:
                self.returncode: int | None = None
                self.stdout = None
                self.stderr = None
                self.exited = asyncio.Event()

            async def wait(self) -> int:
                await self.exited.wait()
                return self.returncode or 0

            def terminate(self) -> None:
                self.returncode = 0
                self.exited.set()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "snapshot/ds5bridge-runtime"
            executable.parent.mkdir()
            executable.write_bytes(b"runtime")
            fake = FakeProcess()
            payload = SimpleNamespace(
                version="test",
                materialize_binary=lambda _: executable,
                descriptor=lambda _: {"sha256": "1" * 64},
            )
            process = RuntimeProcess(payload, root / "run", root / "state")  # type: ignore[arg-type]
            process._proc_start_ticks = lambda _: 123  # type: ignore[method-assign]
            process.request = AsyncMock(return_value={"state": "no_controller"})  # type: ignore[method-assign]

            with patch(
                "ds5bridge_steamos.runtime.asyncio.create_subprocess_exec",
                new=AsyncMock(return_value=fake),
            ) as create_process:
                await process.start()
                await process.stop()

            self.assertEqual(create_process.await_args.args[0], str(executable))
            self.assertFalse(process.receipt_path.exists())

    async def test_control_client_checks_protocol_and_returns_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            socket = root / "runtime/control.sock"
            socket.parent.mkdir(parents=True)

            async def handle(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
            ) -> None:
                request = json.loads(await reader.readline())
                writer.write(
                    (
                        json.dumps(
                            {
                                "version": PROTOCOL_VERSION,
                                "id": request["id"],
                                "result": {"state": "no_controller"},
                            }
                        )
                        + "\n"
                    ).encode()
                )
                await writer.drain()
                writer.close()

            server = await asyncio.start_unix_server(handle, socket)
            process = RuntimeProcess(
                SimpleNamespace(version="test"),  # type: ignore[arg-type]
                root,
                root / "state",
            )
            try:
                result = await process.request("status")
            finally:
                server.close()
                await server.wait_closed()

            self.assertEqual(result["state"], "no_controller")

    async def test_frontend_cannot_forward_an_arbitrary_runtime_method(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            process = RuntimeProcess(
                SimpleNamespace(version="test"),  # type: ignore[arg-type]
                root,
                root / "state",
            )
            process.running = True

            with self.assertRaisesRegex(PluginError, "不允许调用"):
                await process.control("run.shell", {})

    async def test_receipt_can_own_an_older_runtime_after_plugin_update(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old_digest = "1" * 64
            current_digest = "2" * 64
            process = RuntimeProcess(
                SimpleNamespace(
                    version="new",
                    descriptor=lambda _: {"sha256": current_digest},
                ),  # type: ignore[arg-type]
                root,
                root / "state",
            )
            process.receipt_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "pid": 1234,
                        "start_ticks": 5678,
                        "executable_sha256": old_digest,
                    }
                ),
                encoding="utf-8",
            )
            process._proc_start_ticks = lambda _: 5678  # type: ignore[method-assign]

            with patch("ds5bridge_steamos.runtime.sha256_file", return_value=old_digest):
                self.assertEqual(process._owned_receipt_pid(), 1234)

    async def test_reload_preserves_receipt_for_the_next_instance(self) -> None:
        class SlowProcess:
            pid = 1234
            returncode = None

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            process = RuntimeProcess(
                SimpleNamespace(version="test"),  # type: ignore[arg-type]
                root,
                root / "state",
            )
            process.process = SlowProcess()  # type: ignore[assignment]
            process.running = True
            process.receipt_path.write_text("{}", encoding="utf-8")

            with patch("ds5bridge_steamos.runtime.os.kill"):
                await process.stop_for_reload()

            self.assertTrue(process.receipt_path.exists())
            self.assertFalse(process.running)

    async def test_reload_does_not_wait_for_observer_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            process = RuntimeProcess(
                SimpleNamespace(version="test"),  # type: ignore[arg-type]
                root,
                root / "state",
            )
            cancellation_started = asyncio.Event()
            release = asyncio.Event()

            async def slow_observer() -> None:
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancellation_started.set()
                    await release.wait()

            observer = asyncio.create_task(slow_observer())
            await asyncio.sleep(0)
            process.monitor_task = observer

            await asyncio.wait_for(process.stop_for_reload(), timeout=0.1)
            await asyncio.wait_for(cancellation_started.wait(), timeout=0.1)

            self.assertIsNone(process.monitor_task)
            release.set()
            await observer


if __name__ == "__main__":
    unittest.main()
