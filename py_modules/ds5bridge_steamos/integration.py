from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import PluginError
from .modules import ModuleLifecycle, ModuleStore
from .platform import CommandPaths, HostFacts
from .runner import CommandRunner
from .runtime import (
    RuntimePayload,
    RuntimeProcess,
    remove_execution_snapshots,
    sha256_file,
)
from .storage import atomic_write_json, ensure_directory, read_json

ENABLE_STAGES = (
    "migrate_legacy",
    "load_modules",
    "install_policies",
    "enable_hook",
    "restart_bluetooth",
    "start_runtime",
    "verify_runtime",
    "verify_audio",
)

DISABLE_STAGES = (
    "stop_runtime",
    "disable_hook",
    "restart_bluetooth",
    "unload_modules",
)

OWNER = {"schema": 1, "product": "ds5bridge-steamos"}
HOOK_MARKER = "# DS5Bridge SteamOS managed hook v1\n"
UDEV_MARKER = "# DS5Bridge SteamOS managed audio rule v1\n"
WIREPLUMBER_MARKER = "# DS5Bridge SteamOS managed WirePlumber rule v4\n"
WIREPLUMBER_MARKER_V2 = "# DS5Bridge SteamOS managed WirePlumber rule v2\n"
WIREPLUMBER_MARKER_V3 = "# DS5Bridge SteamOS managed WirePlumber rule v3\n"
WIREPLUMBER_SCRIPT_MARKER = "-- DS5Bridge SteamOS managed profile policy v2\n"
PIPEWIRE_DEVICE_MARKER = "usb-ds5bridge-v"
PIPEWIRE_SETTLE_SECONDS = 2.0
PIPEWIRE_RECOVERY_SECONDS = 2.0
PIPEWIRE_HEALTH_INTERVAL_SECONDS = 5.0

UDEV_RULE = (
    UDEV_MARKER
    + 'SUBSYSTEM=="sound", KERNEL=="card[0-9]*", ATTR{id}=="DS5BridgeInt", '
    + 'ENV{ACP_IGNORE}="1", ENV{PULSE_IGNORE}="1"\n'
)

WIREPLUMBER_RULE_V1 = "# DS5Bridge SteamOS managed WirePlumber rule v1\n" + """monitor.alsa.rules = [
  {
    matches = [
      {
        node.name = "~alsa_output.*"
        alsa.long_card_name = "~.*usb-ds5bridge-v.*"
        api.alsa.pcm.stream = "playback"
        device.profile.name = "~HiFi: (Speaker|Headphones): sink"
      }
    ]
    actions = {
      update-props = {
        device.bus = "ds5bridge-route"
        sysfs.path = ""
      }
    }
  }
]
"""

_WIREPLUMBER_COMPONENTS = """wireplumber.components = [
  {
    name = ds5bridge-profile.lua
    type = script/lua
    provides = hooks.device.profile.ds5bridge
  }
]

wireplumber.profiles = {
  main = {
    hooks.device.profile.ds5bridge = required
  }
}
"""

_WIREPLUMBER_IDENTITY_OVERRIDE = """
monitor.alsa.rules = [
  {
    matches = [
      {
        node.name = "~alsa_output.*"
        alsa.long_card_name = "~.*usb-ds5bridge-v.*"
        api.alsa.pcm.stream = "playback"
        device.profile.name = "~HiFi: (Speaker|Headphones): sink"
      }
    ]
    actions = {
      update-props = {
        device.bus = "ds5bridge-route"
        sysfs.path = "@DS5BRIDGE_ROUTE_SYSFS_PATH@"
      }
    }
  }
]
"""

WIREPLUMBER_RULE = WIREPLUMBER_MARKER + _WIREPLUMBER_COMPONENTS
WIREPLUMBER_RULE_V2 = (
    WIREPLUMBER_MARKER_V2
    + _WIREPLUMBER_COMPONENTS
    + _WIREPLUMBER_IDENTITY_OVERRIDE.replace("@DS5BRIDGE_ROUTE_SYSFS_PATH@", "")
)
WIREPLUMBER_RULE_V3 = (
    WIREPLUMBER_MARKER_V3
    + _WIREPLUMBER_COMPONENTS
    + _WIREPLUMBER_IDENTITY_OVERRIDE.replace(
        "@DS5BRIDGE_ROUTE_SYSFS_PATH@", "/devices/virtual/ds5bridge-route"
    )
)

WIREPLUMBER_PROFILE_SCRIPT_V1 = "-- DS5Bridge SteamOS managed profile policy v1\n" + """cutils = require ("common-utils")
log = Log.open_topic ("s-ds5bridge")

SimpleEventHook {
  name = "device/find-ds5bridge-profile",
  after = "device/find-stored-profile",
  before = "device/find-preferred-profile",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "select-profile" },
    },
  },
  execute = function (event)
    local device = event:get_subject ()
    local long_name = device.properties["alsa.long_card_name"] or ""
    if not string.find (long_name, "usb-ds5bridge-v", 1, true) then
      return
    end

    local headphones = nil
    local speaker = nil
    for param in device:iterate_params ("EnumProfile") do
      local profile = cutils.parseParam (param, "EnumProfile")
      if profile and profile.available == "yes" then
        if string.find (profile.name, "Headphones", 1, true) then
          headphones = profile
          break
        elseif not speaker and string.find (profile.name, "Speaker", 1, true) then
          speaker = profile
        end
      end
    end

    local selected = headphones or speaker
    if selected then
      log:info (device, "DS5Bridge selected profile '" .. selected.name .. "'")
      event:set_data ("selected-profile", selected)
    end
  end
}:register ()
"""

WIREPLUMBER_PROFILE_SCRIPT = WIREPLUMBER_SCRIPT_MARKER + """cutils = require ("common-utils")
log = Log.open_topic ("s-ds5bridge")

SimpleEventHook {
  name = "device/find-ds5bridge-profile",
  after = "device/find-stored-profile",
  before = "device/find-preferred-profile",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "select-profile" },
    },
  },
  execute = function (event)
    local device = event:get_subject ()
    local long_name = device.properties["alsa.long_card_name"] or ""
    if not string.find (long_name, "usb-ds5bridge-v", 1, true) then
      return
    end

    local headset = nil
    local headphones = nil
    local speaker = nil
    for param in device:iterate_params ("EnumProfile") do
      local profile = cutils.parseParam (param, "EnumProfile")
      if profile and profile.available == "yes" then
        if string.find (profile.name, "Headphones", 1, true) then
          if string.find (profile.name, "Headset", 1, true) then
            headset = profile
          elseif not headphones then
            headphones = profile
          end
        elseif not speaker and string.find (profile.name, "Speaker", 1, true) then
          speaker = profile
        end
      end
    end

    local selected = headset or headphones or speaker
    if selected then
      log:info (device, "DS5Bridge selected profile '" .. selected.name .. "'")
      event:set_data ("selected-profile", selected)
    end
  end
}:register ()
"""


@dataclass(frozen=True)
class PipeWireAudioState:
    card_name: str
    profile_name: str
    alsa_card: int
    healthy: bool


def _pipewire_audio_state(graph: Any) -> PipeWireAudioState | None:
    if not isinstance(graph, list):
        raise PluginError("pipewire_invalid_state", "PipeWire 返回的设备状态无效")

    devices: list[dict[str, Any]] = []
    for item in graph:
        if not isinstance(item, dict) or item.get("type") != "PipeWire:Interface:Device":
            continue
        info = item.get("info")
        props = info.get("props") if isinstance(info, dict) else None
        if not isinstance(props, dict):
            continue
        long_name = props.get("alsa.long_card_name")
        bus_path = props.get("device.bus-path")
        if (
            isinstance(long_name, str)
            and PIPEWIRE_DEVICE_MARKER in long_name
            and isinstance(bus_path, str)
            and bus_path.startswith("platform-ds5bridge-vhci-hcd.")
        ):
            devices.append(item)
    if not devices:
        return None
    if len(devices) != 1:
        raise PluginError("pipewire_ambiguous_device", "PipeWire 中存在多个 DS5Bridge 音频设备")

    device = devices[0]
    device_id = device.get("id")
    info = device.get("info")
    props = info.get("props") if isinstance(info, dict) else None
    params = info.get("params") if isinstance(info, dict) else None
    if not isinstance(device_id, int) or not isinstance(props, dict) or not isinstance(params, dict):
        raise PluginError("pipewire_invalid_state", "DS5Bridge 音频设备状态不完整")
    card_name = props.get("device.name")
    alsa_card = props.get("api.alsa.card")
    profiles = params.get("Profile")
    profile = profiles[0] if isinstance(profiles, list) and len(profiles) == 1 else None
    profile_name = profile.get("name") if isinstance(profile, dict) else None
    if (
        not isinstance(card_name, str)
        or not card_name.startswith("alsa_card.usb-")
        or len(card_name) > 256
        or "\x00" in card_name
        or not isinstance(alsa_card, int)
        or isinstance(alsa_card, bool)
        or not 0 <= alsa_card <= 4095
        or not isinstance(profile_name, str)
        or len(profile_name) > 256
        or "\x00" in profile_name
    ):
        raise PluginError("pipewire_invalid_state", "DS5Bridge 音频 profile 状态无效")

    internal_ids: set[int] = set()
    for item in graph:
        if not isinstance(item, dict) or item.get("type") != "PipeWire:Interface:Node":
            continue
        node_info = item.get("info")
        node_props = node_info.get("props") if isinstance(node_info, dict) else None
        if not isinstance(node_info, dict) or not isinstance(node_props, dict):
            continue
        if (
            node_props.get("device.id") == device_id
            and node_props.get("media.class") == "Audio/Sink/Internal"
            and node_props.get("api.alsa.pcm.stream") == "playback"
            and node_info.get("state") != "error"
            and node_info.get("error") is None
            and isinstance(item.get("id"), int)
        ):
            internal_ids.add(item["id"])

    linked = False
    for item in graph:
        if not isinstance(item, dict) or item.get("type") != "PipeWire:Interface:Link":
            continue
        link_info = item.get("info")
        link_props = link_info.get("props") if isinstance(link_info, dict) else None
        if (
            isinstance(link_info, dict)
            and isinstance(link_props, dict)
            and link_props.get("link.input.node") in internal_ids
            and link_info.get("state") != "error"
            and link_info.get("error") is None
        ):
            linked = True
            break

    return PipeWireAudioState(
        card_name=card_name,
        profile_name=profile_name,
        alsa_card=alsa_card,
        healthy=profile_name != "off" and bool(internal_ids) and linked,
    )


@dataclass(frozen=True)
class IntegrationPaths:
    run_root: Path = Path("/run/ds5bridge-steamos")
    state_root: Path = Path("/var/lib/ds5bridge-steamos")
    systemd_dropin: Path = Path(
        "/run/systemd/system/bluetooth.service.d/90-ds5bridge-steamos.conf"
    )
    udev_rule: Path = Path("/run/udev/rules.d/90-ds5bridge-steamos.rules")
    wireplumber_rule: Path = Path(
        "/etc/xdg/wireplumber/wireplumber.conf.d/90-ds5bridge-steamos.conf"
    )
    wireplumber_script: Path = Path(
        "/home/deck/.local/share/wireplumber/scripts/ds5bridge-profile.lua"
    )
    legacy_wireplumber_script: Path = Path(
        "/etc/xdg/wireplumber/scripts/ds5bridge-profile.lua"
    )
    legacy_service: Path = Path("/etc/systemd/system/ds5bridge.service")
    legacy_hook: Path = Path(
        "/etc/systemd/system/bluetooth.service.d/50-ds5bridge-hook.conf"
    )
    legacy_wireplumber: Path = Path(
        "/etc/xdg/wireplumber/wireplumber.conf.d/90-ds5bridge-usb-audio.conf"
    )
    proc_root: Path = Path("/proc")

    @classmethod
    def for_user_home(cls, user_home: str) -> IntegrationPaths:
        return cls(
            wireplumber_script=(
                Path(user_home)
                / ".local/share/wireplumber/scripts/ds5bridge-profile.lua"
            )
        )


def _secure_directory(path: Path, mode: int = 0o700) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_mode & 0o022
    ):
        raise PluginError("unsafe_integration_path", f"系统集成目录不安全：{path}")
    os.chmod(path, mode)


def _write_exact(
    path: Path,
    value: str,
    mode: int = 0o644,
    *,
    previous: tuple[str, ...] = (),
) -> bool:
    encoded = value.encode("utf-8")
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        metadata = None
    if metadata is not None:
        if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise PluginError("integration_conflict", f"系统集成路径被其他对象占用：{path}")
        try:
            current = path.read_bytes()
        except OSError as error:
            raise PluginError("integration_conflict", f"无法读取系统集成文件：{path}", str(error)) from error
        if current == encoded:
            return False
        if current not in {item.encode("utf-8") for item in previous}:
            raise PluginError("integration_conflict", f"系统集成文件与 DS5Bridge 收据不匹配：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or stat.S_ISLNK(parent.st_mode):
        raise PluginError("unsafe_integration_path", f"系统集成父目录不安全：{path.parent}")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return True


def _remove_exact(path: Path, expected: str | tuple[str, ...]) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PluginError("integration_conflict", f"拒绝删除未知系统对象：{path}")
    try:
        value = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise PluginError("integration_conflict", f"无法核对系统集成文件：{path}", str(error)) from error
    accepted = (expected,) if isinstance(expected, str) else expected
    if value not in accepted:
        raise PluginError("integration_conflict", f"拒绝删除不属于 DS5Bridge 的文件：{path}")
    path.unlink()
    return True


def _hook_dropin(paths: IntegrationPaths) -> str:
    hook = paths.run_root / "hook/libds5bridge_bluez_hook.so"
    runtime_dir = paths.run_root / "runtime"
    return (
        HOOK_MARKER
        + "[Service]\n"
        + f'Environment="LD_PRELOAD={hook}"\n'
        + f'Environment="DS5BRIDGE_RUNTIME_DIR={runtime_dir}"\n'
    )


def _validate_managed_hook(paths: IntegrationPaths, path: Path) -> None:
    if read_json(paths.run_root / "owner.json", default=None) != OWNER:
        raise PluginError("integration_conflict", "DS5Bridge 临时目录归属标记无效")
    try:
        metadata = path.lstat()
    except OSError as error:
        raise PluginError("integration_conflict", "无法核对临时 BlueZ hook", str(error)) from error
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_nlink != 1
        or metadata.st_mode & 0o022
    ):
        raise PluginError("integration_conflict", "临时 BlueZ hook 归属或权限无效")


def _remove_managed_hook(paths: IntegrationPaths) -> bool:
    hook = paths.run_root / "hook/libds5bridge_bluez_hook.so"
    try:
        hook.lstat()
    except FileNotFoundError:
        return False
    _validate_managed_hook(paths, hook)
    hook.unlink()
    hook.parent.rmdir()
    return True


async def restore_native_bluetooth(
    runner: CommandRunner,
    commands: CommandPaths,
    paths: IntegrationPaths = IntegrationPaths(),
) -> None:
    """Remove only owned interception state and prove BlueZ is native again."""

    environment_before = await runner.run(
        [
            str(commands.systemctl),
            "show",
            "--property=Environment",
            "--value",
            "bluetooth.service",
        ],
        timeout=30,
        check=False,
    )
    hook_loaded = (
        str(paths.run_root) in environment_before.stdout
        or "DS5BRIDGE_RUNTIME_DIR=" in environment_before.stdout
    )
    dropin_removed = _remove_exact(paths.systemd_dropin, _hook_dropin(paths))
    udev_removed = _remove_exact(paths.udev_rule, UDEV_RULE)

    if udev_removed:
        await runner.run(
            [str(commands.udevadm), "control", "--reload"],
            timeout=30,
        )

    if dropin_removed or hook_loaded:
        await runner.run([str(commands.systemctl), "daemon-reload"], timeout=30)
        await runner.run(
            [str(commands.systemctl), "restart", "bluetooth.service"],
            timeout=30,
        )
        await runner.run(
            [str(commands.systemctl), "is-active", "--quiet", "bluetooth.service"],
            timeout=30,
        )
        environment = await runner.run(
            [
                str(commands.systemctl),
                "show",
                "--property=Environment",
                "--value",
                "bluetooth.service",
            ],
            timeout=30,
        )
        if (
            str(paths.run_root) in environment.stdout
            or "DS5BRIDGE_RUNTIME_DIR=" in environment.stdout
        ):
            raise PluginError("bluez_restore_failed", "BlueZ 重启后仍保留 DS5Bridge hook 环境")
        pid_result = await runner.run(
            [
                str(commands.systemctl),
                "show",
                "--property=MainPID",
                "--value",
                "bluetooth.service",
            ],
            timeout=30,
        )
        try:
            pid = int(pid_result.stdout.strip())
        except ValueError as error:
            raise PluginError(
                "bluez_restore_failed",
                "无法核对恢复后的 BlueZ 进程",
                pid_result.stdout.strip(),
            ) from error
        try:
            maps = (paths.proc_root / str(pid) / "maps").read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise PluginError("bluez_restore_failed", "无法核对恢复后的 BlueZ 映射", str(error)) from error
        if str(paths.run_root / "hook/libds5bridge_bluez_hook.so") in maps:
            raise PluginError("bluez_restore_failed", "恢复后的 BlueZ 仍加载 DS5Bridge hook")

    _remove_managed_hook(paths)


class BridgeIntegration:
    def __init__(
        self,
        host: HostFacts,
        payload: RuntimePayload,
        store: ModuleStore,
        lifecycle: ModuleLifecycle,
        runner: CommandRunner,
        paths: IntegrationPaths | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.host = host
        self.payload = payload
        self.store = store
        self.lifecycle = lifecycle
        self.runner = runner
        self.paths = paths or IntegrationPaths.for_user_home(host.build_home)
        self.on_change = on_change
        self.runtime = RuntimeProcess(
            payload,
            self.paths.run_root,
            self.paths.state_root / "runtime",
            self._notify,
        )
        self.state = "disabled"
        self.error: dict[str, Any] | None = None
        self.legacy_detected = False
        self._audio_recovery_task: asyncio.Task[None] | None = None

    @property
    def commands(self) -> CommandPaths:
        return self.host.commands

    def _notify(self) -> None:
        self._schedule_audio_recovery()
        if self.on_change is not None:
            self.on_change()

    def _schedule_audio_recovery(self) -> None:
        if not self._audio_bridge_is_active():
            self._cancel_audio_recovery_now()
            return
        if self._audio_recovery_task is not None:
            return
        try:
            self._audio_recovery_task = asyncio.create_task(
                self._run_audio_recovery()
            )
        except RuntimeError:
            pass

    def _audio_bridge_is_active(self) -> bool:
        status = self.runtime.status
        return (
            self.state == "running"
            and self.runtime.running
            and isinstance(status, dict)
            and status.get("state") == "bridged"
        )

    def _cancel_audio_recovery_now(self) -> None:
        task = self._audio_recovery_task
        if task is None:
            return
        self._audio_recovery_task = None
        task.cancel()
        task.add_done_callback(
            lambda completed: None
            if completed.cancelled()
            else completed.exception()
        )

    async def _run_audio_recovery(self) -> None:
        task = asyncio.current_task()
        try:
            while self._audio_bridge_is_active():
                changed = False
                try:
                    ready = await self._ensure_pipewire_audio()
                    if (
                        ready
                        and self.error is not None
                        and self.error.get("code") == "pipewire_audio_unavailable"
                    ):
                        self.error = None
                        changed = True
                except PluginError as error:
                    value = PluginError(
                        "pipewire_audio_unavailable",
                        "DualSense 音频节点未能自动恢复",
                        str(error),
                    ).as_dict()
                    if self.error != value:
                        self.error = value
                        changed = True
                if changed and self.on_change is not None:
                    self.on_change()
                await asyncio.sleep(PIPEWIRE_HEALTH_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        finally:
            if self._audio_recovery_task is task:
                self._audio_recovery_task = None

    def snapshot(self, desired_enabled: bool) -> dict[str, Any]:
        hook_configured = False
        try:
            hook_configured = self.paths.systemd_dropin.read_text(encoding="utf-8") == self._hook_dropin()
        except (OSError, UnicodeError):
            pass
        return {
            "desired_enabled": desired_enabled,
            "state": self.state,
            "hook_configured": hook_configured,
            "runtime": self.runtime.snapshot(),
            "legacy_detected": self.legacy_detected,
            "error": self.error,
        }

    def _stage(
        self,
        callback: Callable[[str, str], None] | None,
        name: str,
        message: str,
    ) -> None:
        if callback is not None:
            callback(name, message)

    def _hook_dropin(self) -> str:
        return _hook_dropin(self.paths)

    def _ensure_owned_roots(self) -> None:
        for root in (self.paths.run_root, self.paths.state_root):
            _secure_directory(root)
            marker_path = root / "owner.json"
            marker = read_json(marker_path, default=None)
            if marker is None:
                atomic_write_json(marker_path, OWNER)
            elif marker != OWNER:
                raise PluginError("integration_conflict", f"DS5Bridge 目录归属标记无效：{root}")

    async def _systemctl(self, *arguments: str, check: bool = True) -> str:
        result = await self.runner.run(
            [str(self.commands.systemctl), *arguments],
            timeout=30,
            check=check,
        )
        return result.stdout.strip()

    async def _user_session_run(
        self,
        arguments: list[str],
        *,
        timeout: float = 30,
    ) -> str:
        result = await self.runner.run(
            [
                str(self.commands.setpriv),
                "--reuid",
                str(self.host.build_uid),
                "--regid",
                str(self.host.build_gid),
                "--clear-groups",
                "--",
                *arguments,
            ],
            environment={
                "HOME": self.host.build_home,
                "XDG_RUNTIME_DIR": self.host.runtime_dir,
                "DBUS_SESSION_BUS_ADDRESS": f"unix:path={self.host.runtime_dir}/bus",
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
            },
            timeout=timeout,
        )
        return result.stdout

    async def _wireplumber_systemctl(self, *arguments: str) -> None:
        await self._user_session_run(
            [str(self.commands.systemctl), "--user", *arguments]
        )

    async def _restart_wireplumber(self) -> None:
        await self._wireplumber_systemctl("restart", "wireplumber.service")
        # A required Lua component can fail just after systemd reports the
        # service as started. Give it one scheduler turn, then prove it stayed up.
        await asyncio.sleep(0.25)
        await self._wireplumber_systemctl(
            "is-active", "--quiet", "wireplumber.service"
        )

    async def _pipewire_audio_state(self) -> PipeWireAudioState | None:
        value = await self._user_session_run(
            [str(self.commands.pw_dump)],
            timeout=10,
        )
        try:
            graph = json.loads(value)
        except (UnicodeError, json.JSONDecodeError) as error:
            raise PluginError(
                "pipewire_invalid_state",
                "无法解析 PipeWire 设备状态",
                str(error),
            ) from error
        return _pipewire_audio_state(graph)

    async def _wait_for_pipewire_audio(
        self,
        seconds: float,
    ) -> PipeWireAudioState | None:
        deadline = asyncio.get_running_loop().time() + seconds
        latest: PipeWireAudioState | None = None
        while True:
            latest = await self._pipewire_audio_state()
            if latest is not None and latest.healthy:
                return latest
            if asyncio.get_running_loop().time() >= deadline:
                return latest
            await asyncio.sleep(0.2)

    def _alsa_playback_busy(self, alsa_card: int) -> bool:
        card = self.paths.proc_root / "asound" / f"card{alsa_card}"
        statuses = sorted(card.glob("pcm*p/sub*/status"))
        if not statuses:
            raise PluginError(
                "alsa_playback_state_missing",
                "无法确认 DualSense 原始音频端点是否空闲",
            )
        for status in statuses:
            try:
                value = status.read_text(encoding="ascii").strip()
            except (OSError, UnicodeError) as error:
                raise PluginError(
                    "alsa_playback_state_missing",
                    "无法读取 DualSense 原始音频端点状态",
                    str(error),
                ) from error
            if value != "closed":
                return True
        return False

    async def _ensure_pipewire_audio(self) -> bool:
        state = await self._wait_for_pipewire_audio(PIPEWIRE_SETTLE_SECONDS)
        if state is None:
            raise PluginError(
                "pipewire_audio_missing",
                "PipeWire 没有发现 DS5Bridge 虚拟声卡",
            )
        if state.healthy:
            return True
        if state.profile_name == "off":
            raise PluginError(
                "pipewire_profile_missing",
                "DS5Bridge 虚拟声卡没有可恢复的活动 profile",
            )
        if self._alsa_playback_busy(state.alsa_card):
            return False
        await self._user_session_run(
            [
                str(self.commands.pactl),
                "set-card-profile",
                state.card_name,
                "off",
            ]
        )
        await self._user_session_run(
            [
                str(self.commands.pactl),
                "set-card-profile",
                state.card_name,
                state.profile_name,
            ]
        )
        recovered = await self._wait_for_pipewire_audio(PIPEWIRE_RECOVERY_SECONDS)
        if recovered is None or not recovered.healthy:
            raise PluginError(
                "pipewire_audio_recovery_failed",
                "重建 profile 后 PipeWire 音频链接仍不可用",
            )
        return True

    async def _reload_udev(self) -> None:
        await self.runner.run(
            [str(self.commands.udevadm), "control", "--reload"],
            timeout=30,
        )

    async def _migrate_legacy(self) -> None:
        service_exists = self.paths.legacy_service.exists()
        if service_exists:
            value = self.paths.legacy_service.read_text(encoding="utf-8")
            if (
                not value.startswith("# DS5Bridge managed file v1\n")
                or "ExecStart=/var/lib/ds5bridge/current/bin/ds5bridged --quiet" not in value
            ):
                raise PluginError("legacy_integration_conflict", "旧版 DS5Bridge 服务不属于可迁移版本")
            self.legacy_detected = True
            await self._systemctl("disable", "--now", "ds5bridge.service")
            self.paths.legacy_service.unlink()
        if self.paths.legacy_hook.exists():
            value = self.paths.legacy_hook.read_text(encoding="utf-8")
            expected = (
                "# DS5Bridge managed file v1\n"
                "[Service]\n"
                "Environment=LD_PRELOAD=/var/lib/ds5bridge/current/lib/libds5_uhid_hook.so\n"
            )
            if value != expected:
                raise PluginError("legacy_integration_conflict", "旧版 BlueZ hook 不属于可迁移版本")
            self.legacy_detected = True
            self.paths.legacy_hook.unlink()
        if self.paths.legacy_wireplumber.exists():
            value = self.paths.legacy_wireplumber.read_text(encoding="utf-8")
            if not value.startswith("# DS5Bridge managed file v1\n"):
                raise PluginError("legacy_integration_conflict", "旧版 WirePlumber 规则不属于可迁移版本")
            self.legacy_detected = True
            self.paths.legacy_wireplumber.unlink()

    async def legacy_active(self) -> bool:
        if not self.paths.legacy_service.exists():
            return False
        result = await self.runner.run(
            [str(self.commands.systemctl), "is-active", "--quiet", "ds5bridge.service"],
            timeout=10,
            check=False,
        )
        return result.returncode == 0

    def _install_hook_files(self) -> bool:
        self.payload.validate()
        hook_root = self.paths.run_root / "hook"
        _secure_directory(hook_root, 0o755)
        destination = hook_root / "libds5bridge_bluez_hook.so"
        try:
            destination.lstat()
            destination_exists = True
        except FileNotFoundError:
            destination_exists = False
        if destination_exists:
            self._validate_managed_hook(destination)
            if sha256_file(destination) == self.payload.descriptor(
                "lib/libds5bridge_bluez_hook.so"
            )["sha256"]:
                return _write_exact(
                    self.paths.systemd_dropin, self._hook_dropin()
                )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".libds5bridge_bluez_hook.so.",
            dir=hook_root,
        )
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o444)
            with os.fdopen(descriptor, "wb", closefd=True) as target, self.payload.hook.open(
                "rb"
            ) as source:
                shutil.copyfileobj(source, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        _write_exact(self.paths.systemd_dropin, self._hook_dropin())
        return True

    def _validate_managed_hook(self, path: Path) -> None:
        _validate_managed_hook(self.paths, path)

    def _remove_managed_hook(self) -> bool:
        return _remove_managed_hook(self.paths)

    async def _install_policies(self) -> None:
        udev_changed = _write_exact(self.paths.udev_rule, UDEV_RULE)
        # Lua components are data files, not configuration fragments. WirePlumber
        # searches XDG_DATA_HOME/scripts for them.
        wireplumber_changed = _write_exact(
            self.paths.wireplumber_script,
            WIREPLUMBER_PROFILE_SCRIPT,
            previous=(WIREPLUMBER_PROFILE_SCRIPT_V1,),
        )
        wireplumber_changed |= _write_exact(
            self.paths.wireplumber_rule,
            WIREPLUMBER_RULE,
            previous=(WIREPLUMBER_RULE_V3, WIREPLUMBER_RULE_V2, WIREPLUMBER_RULE_V1),
        )
        if self.paths.legacy_wireplumber_script.exists():
            wireplumber_changed |= _remove_exact(
                self.paths.legacy_wireplumber_script,
                (WIREPLUMBER_PROFILE_SCRIPT, WIREPLUMBER_PROFILE_SCRIPT_V1),
            )
        if udev_changed:
            await self._reload_udev()
        if wireplumber_changed or self.legacy_detected:
            await self._restart_wireplumber()

    async def _bluez_has_current_hook(self) -> bool:
        value = await self._systemctl(
            "show", "--property=MainPID", "--value", "bluetooth.service"
        )
        try:
            pid = int(value)
        except ValueError:
            return False
        hook = self.paths.run_root / "hook/libds5bridge_bluez_hook.so"
        try:
            expected_inode = hook.stat().st_ino
            maps = (self.paths.proc_root / str(pid) / "maps").read_text(
                encoding="utf-8"
            )
        except (OSError, UnicodeError):
            return False
        for line in maps.splitlines():
            fields = line.split(maxsplit=5)
            if len(fields) != 6 or fields[5] != str(hook):
                continue
            try:
                return int(fields[4]) == expected_inode
            except ValueError:
                return False
        return False

    async def _restart_bluetooth(self, *, verify_hook: bool) -> None:
        await self._systemctl("daemon-reload")
        await self._systemctl("restart", "bluetooth.service")
        await self._systemctl("is-active", "--quiet", "bluetooth.service")
        if not verify_hook:
            return
        if not await self._bluez_has_current_hook():
            raise PluginError(
                "bluez_hook_failed", "BlueZ 已重启但没有加载当前版本的 DS5Bridge hook"
            )

    async def enable(
        self,
        stage: Callable[[str, str], None] | None = None,
    ) -> None:
        if self.state == "running" and self.runtime.running:
            return
        self.state = "starting"
        self.error = None
        self._notify()
        try:
            self._ensure_owned_roots()
            self._stage(stage, "migrate_legacy", "迁移旧版后台与 BlueZ hook")
            await self._migrate_legacy()
            active = self.store.active()
            if active is None or active[1].get("kernel_release") != self.host.kernel_release:
                raise PluginError("module_missing", "当前 SteamOS 内核没有可用模块")
            self._stage(stage, "load_modules", "加载 DS5Bridge 内核模块")
            await self.lifecycle.load(*active)
            self._stage(stage, "install_policies", "准备音频与麦克风系统策略")
            await self._install_policies()
            self._stage(stage, "enable_hook", "准备 BlueZ hook")
            hook_changed = self._install_hook_files()
            hook_current = False
            if not hook_changed:
                hook_current = await self._bluez_has_current_hook()
            if hook_changed or not hook_current or self.legacy_detected:
                self._stage(stage, "restart_bluetooth", "重启蓝牙以加载 hook")
                await self._restart_bluetooth(verify_hook=True)
            else:
                self._stage(stage, "restart_bluetooth", "复用已加载的 BlueZ hook")
            self._stage(stage, "start_runtime", "启动 DS5Bridge runtime")
            await self.runtime.start()
            self._stage(stage, "verify_runtime", "核对 runtime 控制接口")
            status = await self.runtime.request("status")
            self._stage(stage, "verify_audio", "核对虚拟声卡与 PipeWire 路由")
            if status.get("state") == "bridged":
                await self._ensure_pipewire_audio()
            self.state = "running"
            self.error = None
            self._notify()
        except Exception as error:
            original = (
                error
                if isinstance(error, PluginError)
                else PluginError(
                    "integration_internal_error",
                    "DS5Bridge 启用遇到内部错误",
                    str(error),
                )
            )
            rollback_errors: list[str] = []
            try:
                await self.runtime.stop()
            except PluginError as rollback:
                rollback_errors.append(f"停止 runtime：{rollback}")
            restart_needed = self.legacy_detected or self.paths.systemd_dropin.exists()
            try:
                _remove_exact(self.paths.systemd_dropin, self._hook_dropin())
                if self.paths.udev_rule.exists():
                    _remove_exact(self.paths.udev_rule, UDEV_RULE)
                    await self._reload_udev()
                self._remove_managed_hook()
                if restart_needed:
                    await self._restart_bluetooth(verify_hook=False)
            except PluginError as rollback:
                rollback_errors.append(f"恢复 BlueZ：{rollback}")
            try:
                await self.lifecycle.unload_managed()
            except PluginError as rollback:
                rollback_errors.append(f"卸载模块：{rollback}")
            detail = original.detail
            if rollback_errors:
                suffix = "；回滚未完全成功：" + " | ".join(rollback_errors)
                detail = (detail + suffix) if detail else suffix.lstrip("；")
            self.error = PluginError(original.code, original.message, detail).as_dict()
            self.state = "error"
            self._notify()
            raise PluginError(original.code, original.message, detail) from error

    async def disable(
        self,
        *,
        unload_modules: bool = True,
        stage: Callable[[str, str], None] | None = None,
    ) -> None:
        self.state = "stopping"
        self.error = None
        self._notify()
        failures: list[str] = []
        try:
            self._stage(stage, "stop_runtime", "停止桥接与 runtime")
            await self.runtime.stop()
        except Exception as error:
            failures.append(f"停止 runtime：{error}")
        try:
            self._stage(stage, "disable_hook", "关闭 BlueZ hook")
            self._stage(stage, "restart_bluetooth", "重启蓝牙并恢复原始行为")
            await restore_native_bluetooth(self.runner, self.commands, self.paths)
        except Exception as error:
            failures.append(f"恢复 BlueZ：{error}")
        if unload_modules:
            try:
                self._stage(stage, "unload_modules", "卸载 DS5Bridge 内核模块")
                await self.lifecycle.unload_managed()
            except Exception as error:
                failures.append(f"卸载模块：{error}")
        if failures:
            error = PluginError(
                "integration_disable_incomplete",
                "DS5Bridge 停止未完全完成",
                " | ".join(failures),
            )
            self.error = error.as_dict()
            self.state = "error"
            self._notify()
            raise error
        self.state = "disabled"
        self.error = None
        self._notify()

    async def prepare_reload(self) -> None:
        self.prepare_reload_now()

    def prepare_reload_now(self) -> None:
        self._cancel_audio_recovery_now()
        self.runtime.stop_for_reload_now()

    async def control(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        result = await self.runtime.control(method, params)
        self._notify()
        return result

    async def remove_persistent_integration(self) -> None:
        wireplumber_changed = False
        if self.paths.wireplumber_rule.exists():
            wireplumber_changed |= _remove_exact(
                self.paths.wireplumber_rule,
                (
                    WIREPLUMBER_RULE,
                    WIREPLUMBER_RULE_V3,
                    WIREPLUMBER_RULE_V2,
                    WIREPLUMBER_RULE_V1,
                ),
            )
        if self.paths.wireplumber_script.exists():
            wireplumber_changed |= _remove_exact(
                self.paths.wireplumber_script,
                (WIREPLUMBER_PROFILE_SCRIPT, WIREPLUMBER_PROFILE_SCRIPT_V1),
            )
        if self.paths.legacy_wireplumber_script.exists():
            wireplumber_changed |= _remove_exact(
                self.paths.legacy_wireplumber_script,
                (WIREPLUMBER_PROFILE_SCRIPT, WIREPLUMBER_PROFILE_SCRIPT_V1),
            )
        if wireplumber_changed:
            await self._restart_wireplumber()
        for root in (self.paths.run_root, self.paths.state_root):
            if not root.exists():
                continue
            marker = read_json(root / "owner.json", default=None)
            if marker != OWNER:
                raise PluginError("integration_conflict", f"拒绝清理归属不明的目录：{root}")
            if root == self.paths.run_root:
                remove_execution_snapshots(root)
            allowed_files = {"owner.json", "runtime-process.json"}
            allowed_runtime_files = {"settings.json", ".control.sock.lock", "native.lock"}
            for child in list(root.iterdir()):
                if child.name in allowed_files and child.is_file() and not child.is_symlink():
                    child.unlink()
                    continue
                if child.name == "runtime" and child.is_dir() and not child.is_symlink():
                    for runtime_child in list(child.iterdir()):
                        if runtime_child.name not in allowed_runtime_files or not runtime_child.is_file():
                            raise PluginError(
                                "integration_conflict",
                                f"拒绝清理未知 runtime 状态：{runtime_child}",
                            )
                        runtime_child.unlink()
                    child.rmdir()
                    continue
                raise PluginError("integration_conflict", f"拒绝清理未知系统状态：{child}")
            root.rmdir()
