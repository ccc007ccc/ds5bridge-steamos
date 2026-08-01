from __future__ import annotations

import asyncio
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.runtime import PROTOCOL_VERSION, RuntimePayload, RuntimeProcess


class RuntimePayloadTests(unittest.TestCase):
    def test_pinned_runtime_payload_matches_release_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "payload/runtime/bin/ds5bridge-runtime"
            hook = root / "payload/runtime/lib/libds5bridge_bluez_hook.so"
            contract = root / "payload/runtime/contracts/control-api.v1.json"
            for path in (binary, hook, contract):
                path.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(b"#!/bin/sh\n")
            binary.chmod(0o755)
            hook.write_bytes(b"hook")
            methods = [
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
            contract.write_text(
                json.dumps(
                    {
                        "protocol_version": PROTOCOL_VERSION,
                        "methods": [{"name": method} for method in methods],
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

            payload = RuntimePayload.load(root)

            self.assertEqual(payload.version, "0.2.0-alpha.1")
            self.assertTrue(payload.binary.is_file())
            self.assertTrue(payload.hook.is_file())


class RuntimeControlTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_reload_timeout_preserves_receipt_for_the_next_instance(self) -> None:
        class SlowProcess:
            pid = 1234
            returncode = None

            async def wait(self) -> int:
                await asyncio.Future()
                return 0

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

            with (
                patch("ds5bridge_steamos.runtime.os.kill"),
                patch("ds5bridge_steamos.runtime.RELOAD_STOP_TIMEOUT_SECONDS", 0.01),
            ):
                await process.stop_for_reload()

            self.assertTrue(process.receipt_path.exists())
            self.assertFalse(process.running)


if __name__ == "__main__":
    unittest.main()
