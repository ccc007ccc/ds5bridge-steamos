from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.integration import (
    BridgeIntegration,
    HOOK_MARKER,
    IntegrationPaths,
    UDEV_RULE,
    WIREPLUMBER_PROFILE_SCRIPT,
    WIREPLUMBER_PROFILE_SCRIPT_V1,
    WIREPLUMBER_RULE,
    WIREPLUMBER_RULE_V1,
    WIREPLUMBER_RULE_V2,
    WIREPLUMBER_RULE_V3,
    _pipewire_audio_state,
)
from ds5bridge_steamos.platform import CommandPaths
from ds5bridge_steamos.runner import CommandResult
from ds5bridge_steamos.runtime import sha256_file


class FakeRunner:
    def __init__(
        self,
        bluetooth_pid: int = 4242,
        *,
        maps_path: Path | None = None,
        hook_path: Path | None = None,
        dropin_path: Path | None = None,
        pipewire_graphs: list[list[dict[str, object]]] | None = None,
    ) -> None:
        self.bluetooth_pid = bluetooth_pid
        self.maps_path = maps_path
        self.hook_path = hook_path
        self.dropin_path = dropin_path
        self.pipewire_graphs = list(pipewire_graphs or [])
        self.calls: list[list[str]] = []

    async def run(
        self,
        arguments: list[str],
        **_: object,
    ) -> CommandResult:
        self.calls.append(arguments)
        if arguments[-1] == "/test/pw_dump":
            if not self.pipewire_graphs:
                raise AssertionError("unexpected pw-dump call")
            graph = self.pipewire_graphs[0]
            if len(self.pipewire_graphs) > 1:
                self.pipewire_graphs.pop(0)
            return CommandResult(json.dumps(graph), "")
        if "show" in arguments and "MainPID" in " ".join(arguments):
            return CommandResult(f"{self.bluetooth_pid}\n", "")
        if "show" in arguments and "Environment" in " ".join(arguments):
            if self.dropin_path is not None and self.dropin_path.exists():
                return CommandResult("DS5BRIDGE_RUNTIME_DIR=/test/runtime\n", "")
            return CommandResult("", "")
        if "restart" in arguments and self.maps_path is not None:
            value = ""
            if (
                self.dropin_path is not None
                and self.dropin_path.exists()
                and self.hook_path is not None
                and self.hook_path.exists()
            ):
                inode = self.hook_path.stat().st_ino
                value = f"7f000000-7f001000 r--p 0 00:00 {inode} {self.hook_path}\n"
            self.maps_path.write_text(value, encoding="utf-8")
        return CommandResult("", "", 0)


class FakeLifecycle:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def load(self, _: Path, __: dict[str, object]) -> None:
        self.events.append("load")

    async def unload_managed(self) -> None:
        self.events.append("unload")


class FakeStore:
    def __init__(self, bundle: Path) -> None:
        self.bundle = bundle

    def active(self) -> tuple[Path, dict[str, object]]:
        return self.bundle, {"kernel_release": "test-kernel"}


class FakeRuntime:
    def __init__(self, fail_start: bool = False, fail_stop: bool = False) -> None:
        self.running = False
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.events: list[str] = []
        self.status: dict[str, object] | None = None

    async def start(self) -> dict[str, object]:
        self.events.append("start")
        if self.fail_start:
            raise PluginError("runtime_start_failed", "runtime failed")
        self.running = True
        self.status = {"state": "no_controller"}
        return self.status

    async def stop(self) -> None:
        self.events.append("stop")
        if self.fail_stop:
            raise PluginError("runtime_stop_failed", "runtime stop failed")
        self.running = False
        self.status = None

    async def stop_for_reload(self) -> None:
        self.stop_for_reload_now()

    def stop_for_reload_now(self) -> None:
        self.events.append("reload_stop")
        self.running = False

    async def request(self, _: str) -> dict[str, object]:
        self.events.append("status")
        self.status = {"state": "no_controller"}
        return self.status

    async def control(self, _: str, __: dict[str, object]) -> dict[str, object]:
        return {}

    def snapshot(self) -> dict[str, object]:
        return {
            "state": "running" if self.running else "stopped",
            "version": "test",
            "protocol_version": 20,
            "pid": None,
            "status": None,
            "telemetry": None,
            "error": None,
            "log": [],
        }


def pipewire_graph(*, healthy: bool) -> list[dict[str, object]]:
    graph: list[dict[str, object]] = [
        {
            "id": 40,
            "type": "PipeWire:Interface:Device",
            "info": {
                "props": {
                    "alsa.long_card_name": "DualSense Wireless Controller at usb-ds5bridge-v",
                    "api.alsa.card": 4,
                    "device.bus-path": "platform-ds5bridge-vhci-hcd.0-usb-0:1:1.0",
                    "device.name": "alsa_card.usb-DualSense-00",
                },
                "params": {
                    "Profile": [
                        {
                            "name": "HiFi (Mic, Speaker, SpeakerHaptic)",
                        }
                    ]
                },
            },
        }
    ]
    if healthy:
        graph.extend(
            [
                {
                    "id": 41,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "state": "suspended",
                        "error": None,
                        "props": {
                            "device.id": 40,
                            "media.class": "Audio/Sink/Internal",
                            "api.alsa.pcm.stream": "playback",
                        },
                    },
                },
                {
                    "id": 42,
                    "type": "PipeWire:Interface:Link",
                    "info": {
                        "state": "paused",
                        "error": None,
                        "props": {"link.input.node": 41},
                    },
                },
            ]
        )
    return graph


class FakePayload:
    version = "test"

    def __init__(self, root: Path) -> None:
        self.hook = root / "payload-hook.so"
        self.hook.write_bytes(b"hook")
        self._digest = sha256_file(self.hook)

    def validate(self) -> None:
        return

    def descriptor(self, relative: str) -> dict[str, object]:
        if relative != "lib/libds5bridge_bluez_hook.so":
            raise AssertionError(relative)
        return {"sha256": self._digest}


def fixture(
    root: Path,
    *,
    fail_start: bool = False,
    fail_stop: bool = False,
) -> tuple[BridgeIntegration, FakeRunner, FakeLifecycle, FakeRuntime]:
    paths = IntegrationPaths(
        run_root=root / "run/ds5bridge-steamos",
        state_root=root / "var/lib/ds5bridge-steamos",
        systemd_dropin=root / "run/systemd/bluetooth.service.d/90-ds5bridge-steamos.conf",
        udev_rule=root / "run/udev/90-ds5bridge-steamos.rules",
        wireplumber_rule=root / "etc/wireplumber/90-ds5bridge-steamos.conf",
        wireplumber_script=root / "home/deck/.local/share/wireplumber/scripts/ds5bridge-profile.lua",
        legacy_wireplumber_script=root / "etc/wireplumber/scripts/ds5bridge-profile.lua",
        legacy_service=root / "etc/systemd/ds5bridge.service",
        legacy_hook=root / "etc/systemd/bluetooth.service.d/50-ds5bridge-hook.conf",
        legacy_wireplumber=root / "etc/wireplumber/90-ds5bridge-usb-audio.conf",
        proc_root=root / "proc",
    )
    hook_path = paths.run_root / "hook/libds5bridge_bluez_hook.so"
    maps = paths.proc_root / "4242/maps"
    maps.parent.mkdir(parents=True)
    maps.write_text(f"7f000000-7f001000 r--p 0 00:00 0 {hook_path}\n", encoding="utf-8")
    pcm_status = paths.proc_root / "asound/card4/pcm0p/sub0/status"
    pcm_status.parent.mkdir(parents=True)
    pcm_status.write_text("closed\n", encoding="ascii")
    commands = CommandPaths(**{
        name: Path(f"/test/{name}") for name in CommandPaths.__dataclass_fields__
    })
    host = SimpleNamespace(
        kernel_release="test-kernel",
        commands=commands,
        build_uid=1000,
        build_gid=1000,
        build_home="/home/deck",
        runtime_dir="/run/user/1000",
    )
    runner = FakeRunner(
        maps_path=maps,
        hook_path=hook_path,
        dropin_path=paths.systemd_dropin,
    )
    lifecycle = FakeLifecycle()
    bundle = root / "bundle"
    bundle.mkdir()
    integration = BridgeIntegration(
        host,
        FakePayload(root),  # type: ignore[arg-type]
        FakeStore(bundle),  # type: ignore[arg-type]
        lifecycle,  # type: ignore[arg-type]
        runner,  # type: ignore[arg-type]
        paths,
    )
    runtime = FakeRuntime(fail_start, fail_stop)
    integration.runtime = runtime  # type: ignore[assignment]
    return integration, runner, lifecycle, runtime


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def test_pipewire_audio_state_requires_the_internal_playback_link(self) -> None:
        broken = _pipewire_audio_state(pipewire_graph(healthy=False))
        ready = _pipewire_audio_state(pipewire_graph(healthy=True))

        self.assertIsNotNone(broken)
        self.assertFalse(broken.healthy)  # type: ignore[union-attr]
        self.assertIsNotNone(ready)
        self.assertTrue(ready.healthy)  # type: ignore[union-attr]

    async def test_healthy_pipewire_audio_is_left_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, _ = fixture(Path(temporary))
            runner.pipewire_graphs = [pipewire_graph(healthy=True)]

            await integration._ensure_pipewire_audio()

            self.assertFalse(
                any("set-card-profile" in call for call in runner.calls)
            )

    async def test_broken_pipewire_audio_rebuilds_only_its_current_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, _ = fixture(Path(temporary))
            runner.pipewire_graphs = [
                pipewire_graph(healthy=False),
                pipewire_graph(healthy=True),
            ]

            with patch("ds5bridge_steamos.integration.PIPEWIRE_SETTLE_SECONDS", 0.0):
                await integration._ensure_pipewire_audio()

            profile_calls = [
                call
                for call in runner.calls
                if "set-card-profile" in call
            ]
            self.assertEqual(
                [call[-2:] for call in profile_calls],
                [
                    ["alsa_card.usb-DualSense-00", "off"],
                    [
                        "alsa_card.usb-DualSense-00",
                        "HiFi (Mic, Speaker, SpeakerHaptic)",
                    ],
                ],
            )

    async def test_busy_pcm_defers_profile_rebuild_until_the_game_releases_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, _ = fixture(Path(temporary))
            pcm_status = integration.paths.proc_root / "asound/card4/pcm0p/sub0/status"
            pcm_status.write_text("state: RUNNING\nowner_pid: 1234\n", encoding="ascii")
            runner.pipewire_graphs = [pipewire_graph(healthy=False)]

            with patch("ds5bridge_steamos.integration.PIPEWIRE_SETTLE_SECONDS", 0.0):
                self.assertFalse(await integration._ensure_pipewire_audio())

            self.assertFalse(any("set-card-profile" in call for call in runner.calls))

            pcm_status.write_text("closed\n", encoding="ascii")
            runner.pipewire_graphs = [
                pipewire_graph(healthy=False),
                pipewire_graph(healthy=True),
            ]
            with patch("ds5bridge_steamos.integration.PIPEWIRE_SETTLE_SECONDS", 0.0):
                self.assertTrue(await integration._ensure_pipewire_audio())

            self.assertEqual(
                len([call for call in runner.calls if "set-card-profile" in call]),
                2,
            )

    async def test_new_bridge_session_checks_pipewire_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, runtime = fixture(Path(temporary))
            runner.pipewire_graphs = [pipewire_graph(healthy=True)]
            integration.state = "running"
            runtime.running = True
            runtime.status = {"state": "bridged", "real_mac": "00:11:22:33:44:55"}

            with patch(
                "ds5bridge_steamos.integration.PIPEWIRE_HEALTH_INTERVAL_SECONDS",
                3600.0,
            ):
                integration._notify()
                task = integration._audio_recovery_task
                self.assertIsNotNone(task)
                for _ in range(20):
                    if any(call[-1] == "/test/pw_dump" for call in runner.calls):
                        break
                    await asyncio.sleep(0)
                runtime.status = {"state": "no_controller"}
                integration._notify()
                await asyncio.gather(task, return_exceptions=True)  # type: ignore[arg-type]

            self.assertTrue(any(call[-1] == "/test/pw_dump" for call in runner.calls))
            self.assertIsNone(integration._audio_recovery_task)

    async def test_same_bridge_session_recovers_a_late_audio_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, runtime = fixture(Path(temporary))
            runner.pipewire_graphs = [
                pipewire_graph(healthy=True),
                pipewire_graph(healthy=False),
                pipewire_graph(healthy=True),
            ]
            integration.state = "running"
            runtime.running = True
            runtime.status = {"state": "bridged", "real_mac": "00:11:22:33:44:55"}

            with (
                patch(
                    "ds5bridge_steamos.integration.PIPEWIRE_HEALTH_INTERVAL_SECONDS",
                    0.001,
                ),
                patch("ds5bridge_steamos.integration.PIPEWIRE_SETTLE_SECONDS", 0.0),
            ):
                integration._notify()
                task = integration._audio_recovery_task
                self.assertIsNotNone(task)
                for _ in range(100):
                    profile_calls = [
                        call for call in runner.calls if "set-card-profile" in call
                    ]
                    if len(profile_calls) == 2:
                        break
                    await asyncio.sleep(0.001)
                runtime.status = {"state": "no_controller"}
                integration._notify()
                await asyncio.gather(task, return_exceptions=True)  # type: ignore[arg-type]

            self.assertEqual(len(profile_calls), 2)
            self.assertIsNone(integration._audio_recovery_task)

    async def test_enable_and_disable_own_the_whole_runtime_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, lifecycle, runtime = fixture(Path(temporary))

            await integration.enable()

            self.assertEqual(integration.state, "running")
            self.assertEqual(lifecycle.events, ["load"])
            self.assertEqual(runtime.events, ["start", "status"])
            self.assertTrue(integration.paths.systemd_dropin.is_file())
            self.assertEqual(integration.paths.udev_rule.read_text(), UDEV_RULE)
            self.assertEqual(integration.paths.wireplumber_rule.read_text(), WIREPLUMBER_RULE)
            self.assertNotIn("monitor.alsa.rules", WIREPLUMBER_RULE)
            self.assertNotIn("device.bus", WIREPLUMBER_RULE)
            self.assertNotIn("sysfs.path", WIREPLUMBER_RULE)
            self.assertEqual(
                integration.paths.wireplumber_script.read_text(),
                WIREPLUMBER_PROFILE_SCRIPT,
            )
            self.assertTrue(any("restart" in call for call in runner.calls))

            await integration.disable()

            self.assertEqual(integration.state, "disabled")
            self.assertEqual(lifecycle.events, ["load", "unload"])
            self.assertFalse(integration.paths.systemd_dropin.exists())
            self.assertFalse(integration.paths.udev_rule.exists())
            self.assertTrue(integration.paths.wireplumber_rule.exists())
            self.assertTrue(integration.paths.wireplumber_script.exists())

    async def test_enable_upgrades_the_owned_wireplumber_v1_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration.paths.wireplumber_rule.parent.mkdir(parents=True)
            integration.paths.wireplumber_rule.write_text(WIREPLUMBER_RULE_V1)

            await integration.enable()

            self.assertEqual(integration.paths.wireplumber_rule.read_text(), WIREPLUMBER_RULE)
            self.assertEqual(
                integration.paths.wireplumber_script.read_text(),
                WIREPLUMBER_PROFILE_SCRIPT,
            )

    async def test_enable_reverts_the_experimental_wireplumber_v3_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration.paths.wireplumber_rule.parent.mkdir(parents=True)
            integration.paths.wireplumber_rule.write_text(WIREPLUMBER_RULE_V3)

            await integration.enable()

            self.assertEqual(integration.paths.wireplumber_rule.read_text(), WIREPLUMBER_RULE)

    async def test_enable_upgrades_the_owned_wireplumber_v2_rule(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration.paths.wireplumber_rule.parent.mkdir(parents=True)
            integration.paths.wireplumber_rule.write_text(WIREPLUMBER_RULE_V2)

            await integration.enable()

            self.assertEqual(integration.paths.wireplumber_rule.read_text(), WIREPLUMBER_RULE)

    async def test_enable_moves_the_profile_script_out_of_the_config_tree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration.paths.legacy_wireplumber_script.parent.mkdir(parents=True)
            integration.paths.legacy_wireplumber_script.write_text(
                WIREPLUMBER_PROFILE_SCRIPT_V1
            )

            await integration.enable()

            self.assertFalse(integration.paths.legacy_wireplumber_script.exists())
            self.assertEqual(
                integration.paths.wireplumber_script.read_text(),
                WIREPLUMBER_PROFILE_SCRIPT,
            )

    async def test_enable_upgrades_the_owned_profile_script(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration.paths.wireplumber_script.parent.mkdir(parents=True)
            integration.paths.wireplumber_script.write_text(
                WIREPLUMBER_PROFILE_SCRIPT_V1
            )

            await integration.enable()

            self.assertEqual(
                integration.paths.wireplumber_script.read_text(),
                WIREPLUMBER_PROFILE_SCRIPT,
            )

    async def test_failed_runtime_start_rolls_back_hook_and_modules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, lifecycle, _ = fixture(Path(temporary), fail_start=True)

            with self.assertRaisesRegex(PluginError, "runtime failed"):
                await integration.enable()

            self.assertEqual(integration.state, "error")
            self.assertEqual(lifecycle.events, ["load", "unload"])
            self.assertFalse(integration.paths.systemd_dropin.exists())
            self.assertFalse((integration.paths.run_root / "hook").exists())

    async def test_runtime_stop_failure_still_restores_bluez_and_unloads_modules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, lifecycle, runtime = fixture(Path(temporary), fail_stop=True)

            await integration.enable()
            with self.assertRaises(PluginError) as raised:
                await integration.disable()

            self.assertIn("runtime stop failed", raised.exception.detail or "")
            self.assertEqual(runtime.events, ["start", "status", "stop"])
            self.assertEqual(lifecycle.events, ["load", "unload"])
            self.assertFalse(integration.paths.systemd_dropin.exists())
            self.assertFalse((integration.paths.run_root / "hook").exists())
            self.assertEqual(integration.state, "error")

    async def test_known_legacy_service_and_hook_are_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, _ = fixture(Path(temporary))
            integration.paths.legacy_service.parent.mkdir(parents=True, exist_ok=True)
            integration.paths.legacy_service.write_text(
                "# DS5Bridge managed file v1\n"
                "[Service]\n"
                "ExecStart=/var/lib/ds5bridge/current/bin/ds5bridged --quiet\n",
                encoding="utf-8",
            )
            integration.paths.legacy_hook.parent.mkdir(parents=True, exist_ok=True)
            integration.paths.legacy_hook.write_text(
                "# DS5Bridge managed file v1\n"
                "[Service]\n"
                "Environment=LD_PRELOAD=/var/lib/ds5bridge/current/lib/libds5_uhid_hook.so\n",
                encoding="utf-8",
            )

            await integration.enable()

            self.assertTrue(integration.legacy_detected)
            self.assertFalse(integration.paths.legacy_service.exists())
            self.assertFalse(integration.paths.legacy_hook.exists())
            self.assertTrue(
                any(call[-3:] == ["--now", "ds5bridge.service"] or "disable" in call for call in runner.calls)
            )
            self.assertTrue(integration.paths.systemd_dropin.read_text().startswith(HOOK_MARKER))

    async def test_update_atomically_replaces_an_owned_older_hook(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration._ensure_owned_roots()
            hook = integration.paths.run_root / "hook/libds5bridge_bluez_hook.so"
            hook.parent.mkdir(mode=0o755)
            hook.write_bytes(b"older-hook")
            hook.chmod(0o444)

            changed = integration._install_hook_files()

            self.assertTrue(changed)
            self.assertEqual(hook.read_bytes(), b"hook")
            self.assertEqual(hook.stat().st_mode & 0o777, 0o444)

    async def test_reload_reuses_the_current_hook_without_restarting_bluetooth(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, _, runtime = fixture(Path(temporary))
            await integration.enable()
            runner.calls.clear()
            integration.state = "disabled"
            runtime.running = False

            await integration.enable()

            bluetooth_restarts = [
                call
                for call in runner.calls
                if call[-2:] == ["restart", "bluetooth.service"]
            ]
            self.assertEqual(bluetooth_restarts, [])

    async def test_reload_stops_only_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, runner, lifecycle, runtime = fixture(Path(temporary))

            await integration.prepare_reload()

            self.assertEqual(runtime.events, ["reload_stop"])
            self.assertEqual(lifecycle.events, [])
            self.assertEqual(runner.calls, [])

    async def test_uninstall_removes_verified_runtime_execution_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            integration, _, _, _ = fixture(Path(temporary))
            integration._ensure_owned_roots()
            execution_root = integration.paths.run_root / "executables"
            execution_root.mkdir(mode=0o700)
            staged = execution_root / "staged"
            staged.write_bytes(b"runtime snapshot")
            digest = sha256_file(staged)
            snapshot = execution_root / f"ds5bridge-runtime-{digest}"
            staged.rename(snapshot)
            snapshot.chmod(0o500)

            await integration.remove_persistent_integration()

            self.assertFalse(integration.paths.run_root.exists())
            self.assertFalse(integration.paths.state_root.exists())
            self.assertFalse(integration.paths.wireplumber_rule.exists())
            self.assertFalse(integration.paths.wireplumber_script.exists())


if __name__ == "__main__":
    unittest.main()
