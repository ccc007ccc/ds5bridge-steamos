from __future__ import annotations

import os
import pwd
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .errors import PluginError

_SAFE_NAME = re.compile(r"^[A-Za-z0-9._+-]{1,256}$")
_SAFE_RELEASE = re.compile(r"^[A-Za-z0-9._+-]{1,256}$")
_REPOSITORY = re.compile(r"^\[(jupiter|holo|core|extra|multilib)-([A-Za-z0-9._-]+)]$")


@dataclass(frozen=True)
class CommandPaths:
    pacman: Path = Path("/usr/bin/pacman")
    podman: Path = Path("/usr/bin/podman")
    pactl: Path = Path("/usr/bin/pactl")
    pw_dump: Path = Path("/usr/bin/pw-dump")
    setpriv: Path = Path("/usr/bin/setpriv")
    modprobe: Path = Path("/usr/bin/modprobe")
    modinfo: Path = Path("/usr/bin/modinfo")
    insmod: Path = Path("/usr/bin/insmod")
    rmmod: Path = Path("/usr/bin/rmmod")
    systemctl: Path = Path("/usr/bin/systemctl")
    udevadm: Path = Path("/usr/bin/udevadm")
    zstd: Path = Path("/usr/bin/zstd")


@dataclass(frozen=True)
class ProbePaths:
    os_release: Path = Path("/etc/os-release")
    kernel_release: Path = Path("/proc/sys/kernel/osrelease")
    modules_root: Path = Path("/usr/lib/modules")
    pacman_conf: Path = Path("/etc/pacman.conf")
    user_runtime_root: Path = Path("/run/user")
    commands: CommandPaths = CommandPaths()


@dataclass(frozen=True)
class HostFacts:
    architecture: str
    kernel_release: str
    kernel_package: str
    kernel_version: str
    headers_package: str
    headers_version: str
    repository_suffix: str
    build_user: str
    build_uid: int
    build_gid: int
    build_home: str
    runtime_dir: str
    commands: CommandPaths


def _trusted_file(path: Path, trusted_uid: int, maximum: int = 64 * 1024) -> Path:
    try:
        original = path.lstat()
        resolved = path.resolve(strict=True)
        metadata = resolved.stat()
    except OSError as error:
        raise PluginError("platform_probe_failed", f"无法读取系统文件：{path}", str(error)) from error
    if stat.S_ISLNK(original.st_mode) and original.st_uid != trusted_uid:
        raise PluginError("unsafe_platform_file", f"系统链接可被非特权用户修改：{path}")
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != trusted_uid
        or metadata.st_mode & 0o022
        or metadata.st_size > maximum
    ):
        raise PluginError("unsafe_platform_file", f"系统文件不可信：{path}")
    return resolved


def _trusted_executable(path: Path, trusted_uid: int) -> None:
    resolved = _trusted_file(path, trusted_uid, maximum=128 * 1024 * 1024)
    if not os.access(resolved, os.X_OK):
        raise PluginError("missing_tool", f"缺少可执行工具：{path}")


def _read(path: Path, trusted_uid: int, maximum: int = 64 * 1024) -> str:
    resolved = _trusted_file(path, trusted_uid, maximum)
    try:
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise PluginError("platform_probe_failed", f"无法读取系统文件：{path}", str(error)) from error


def parse_os_release(value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for source in value.splitlines():
        line = source.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise PluginError("unsupported_system", "os-release 格式无效")
        key, encoded = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key) or key in result:
            raise PluginError("unsupported_system", "os-release 包含无效字段")
        if len(encoded) >= 2 and encoded[0] == encoded[-1] and encoded[0] in "\"'":
            encoded = encoded[1:-1]
        if "\x00" in encoded or len(encoded) > 4096:
            raise PluginError("unsupported_system", "os-release 字段无效")
        result[key] = encoded
    return result


def parse_repository_suffix(value: str) -> str:
    suffixes: set[str] = set()
    repositories: set[str] = set()
    for source in value.splitlines():
        line = source.strip()
        match = _REPOSITORY.fullmatch(line)
        if match:
            repositories.add(match.group(1))
            suffixes.add(match.group(2))
    if len(suffixes) != 1 or "jupiter" not in repositories:
        raise PluginError("unsupported_steamos_repository", "无法确定当前 SteamOS 软件源")
    return next(iter(suffixes))


def _default_run(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
    )


def probe_host(
    decky_user: str,
    decky_user_home: str,
    *,
    paths: ProbePaths = ProbePaths(),
    architecture: str | None = None,
    trusted_uid: int = 0,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] = _default_run,
) -> HostFacts:
    fields = parse_os_release(_read(paths.os_release, trusted_uid))
    if fields.get("ID", "").lower() != "steamos":
        raise PluginError("unsupported_system", "当前系统不是 SteamOS")
    machine = architecture or os.uname().machine
    if machine != "x86_64":
        raise PluginError("unsupported_architecture", f"暂不支持架构：{machine}")
    kernel_release = _read(paths.kernel_release, trusted_uid, 4096).strip()
    if not _SAFE_RELEASE.fullmatch(kernel_release):
        raise PluginError("invalid_kernel_release", "当前内核版本格式无效")
    pkgbase_path = paths.modules_root / kernel_release / "pkgbase"
    kernel_package = _read(pkgbase_path, trusted_uid, 4096).strip()
    if not _SAFE_NAME.fullmatch(kernel_package):
        raise PluginError("invalid_kernel_package", "当前内核包名称无效")
    repository_suffix = parse_repository_suffix(_read(paths.pacman_conf, trusted_uid))
    for executable in vars(paths.commands).values():
        _trusted_executable(executable, trusted_uid)
    result = run([str(paths.commands.pacman), "-Q", kernel_package])
    fields = result.stdout.strip().split()
    if result.returncode != 0 or len(fields) != 2 or fields[0] != kernel_package:
        raise PluginError("kernel_package_missing", "无法查询当前 SteamOS 内核包", result.stderr.strip())
    kernel_version = fields[1]
    if not _SAFE_NAME.fullmatch(kernel_version):
        raise PluginError("invalid_kernel_version", "当前内核包版本无效")
    try:
        account = pwd.getpwnam(decky_user)
    except KeyError as error:
        raise PluginError("invalid_decky_user", "Decky 桌面用户不存在") from error
    if Path(account.pw_dir).resolve() != Path(decky_user_home).resolve():
        raise PluginError("invalid_decky_user", "Decky 用户主目录不匹配")
    runtime_dir = paths.user_runtime_root / str(account.pw_uid)
    try:
        runtime_metadata = runtime_dir.stat()
    except OSError as error:
        raise PluginError("missing_user_runtime", "Decky 用户运行目录不可用", str(error)) from error
    if not stat.S_ISDIR(runtime_metadata.st_mode) or runtime_metadata.st_uid != account.pw_uid:
        raise PluginError("missing_user_runtime", "Decky 用户运行目录不安全")
    return HostFacts(
        architecture=machine,
        kernel_release=kernel_release,
        kernel_package=kernel_package,
        kernel_version=kernel_version,
        headers_package=f"{kernel_package}-headers",
        headers_version=kernel_version,
        repository_suffix=repository_suffix,
        build_user=account.pw_name,
        build_uid=account.pw_uid,
        build_gid=account.pw_gid,
        build_home=account.pw_dir,
        runtime_dir=str(runtime_dir),
        commands=paths.commands,
    )
