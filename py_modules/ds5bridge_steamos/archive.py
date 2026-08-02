from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from typing import Callable

from .errors import PluginError
from .storage import ensure_directory


def _safe_name(name: str) -> PurePosixPath:
    value = PurePosixPath(name)
    if value.is_absolute() or not value.parts or ".." in value.parts or "\x00" in name:
        raise PluginError("invalid_archive", f"archive 包含不安全路径：{name}")
    return value


def _extract(
    archive: tarfile.TarFile,
    output: Path,
    *,
    include: Callable[[PurePosixPath], bool],
    maximum_entries: int,
    maximum_bytes: int,
) -> None:
    ensure_directory(output)
    entries = 0
    total = 0
    for member in archive:
        entries += 1
        if entries > maximum_entries:
            raise PluginError("invalid_archive", "archive 文件数量超过限制")
        name = _safe_name(member.name)
        if member.issym() or member.islnk() or member.isdev() or member.isfifo():
            raise PluginError("invalid_archive", f"archive 包含链接或特殊文件：{member.name}")
        if not include(name):
            continue
        destination = output.joinpath(*name.parts)
        try:
            destination.relative_to(output)
        except ValueError as error:
            raise PluginError("invalid_archive", f"archive 路径越界：{member.name}") from error
        if member.isdir():
            destination.mkdir(parents=True, exist_ok=True, mode=0o700)
            continue
        if not member.isfile() or member.size < 0:
            raise PluginError("invalid_archive", f"archive 条目类型无效：{member.name}")
        total += member.size
        if total > maximum_bytes:
            raise PluginError("invalid_archive", "archive 解压大小超过限制")
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = archive.extractfile(member)
        if source is None:
            raise PluginError("invalid_archive", f"无法读取 archive 条目：{member.name}")
        try:
            with destination.open("xb") as target:
                copied = shutil.copyfileobj(source, target, length=1024 * 1024)
                del copied
                target.flush()
                os.fsync(target.fileno())
        finally:
            source.close()
        if destination.stat().st_size != member.size:
            raise PluginError("invalid_archive", f"archive 条目大小不匹配：{member.name}")
        os.chmod(destination, 0o600)


def extract_zstd_source(archive_path: Path, output: Path, zstd: Path = Path("/usr/bin/zstd")) -> Path:
    process = subprocess.Popen(
        [str(zstd), "--decompress", "--stdout", str(archive_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
    )
    if process.stdout is None:
        raise PluginError("source_extract_failed", "无法启动源码解压")
    try:
        with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            _extract(
                archive,
                output,
                include=lambda name: len(name.parts) >= 2
                and name.parts[0] == "ds5bridge-kernel"
                and (
                    name.parts[1] == "kernel"
                    or name.parts
                    == (
                        "ds5bridge-kernel",
                        "tools",
                        "kernel-builder",
                        "build-module.sh",
                    )
                ),
                maximum_entries=10_000,
                maximum_bytes=64 * 1024 * 1024,
            )
    except PluginError:
        process.kill()
        process.wait()
        raise
    except (OSError, tarfile.TarError) as error:
        process.kill()
        process.wait()
        raise PluginError("source_extract_failed", "固定内核源码解压失败", str(error)) from error
    stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
    if process.wait(timeout=30) != 0:
        raise PluginError("source_extract_failed", "固定内核源码解压失败", stderr[-4096:])
    source_root = output / "ds5bridge-kernel"
    required = [
        source_root / "kernel/Kbuild",
        source_root / "kernel/Makefile",
        source_root / "kernel/bundle.json",
        source_root / "kernel/src/main.c",
        source_root / "tools/kernel-builder/build-module.sh",
    ]
    if not all(path.is_file() and not path.is_symlink() for path in required):
        raise PluginError("source_extract_failed", "固定内核源码缺少必要文件")
    return source_root


def extract_fixed_tar(
    archive_path: Path,
    output: Path,
    allowed: set[str],
    *,
    maximum_bytes: int,
) -> None:
    try:
        with tarfile.open(archive_path, mode="r:") as archive:
            _extract(
                archive,
                output,
                include=lambda name: str(name) in allowed,
                maximum_entries=len(allowed),
                maximum_bytes=maximum_bytes,
            )
    except (OSError, tarfile.TarError) as error:
        raise PluginError("invalid_archive", f"无法解压任务产物：{archive_path.name}", str(error)) from error
    found = {path.name for path in output.iterdir() if path.is_file()}
    if found != allowed:
        raise PluginError("invalid_archive", "任务产物附件集合不完整")
