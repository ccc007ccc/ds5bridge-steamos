from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from .errors import PluginError

MAX_JSON_BYTES = 1024 * 1024


def ensure_directory(path: Path, mode: int = 0o700) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"不是安全目录：{path}")
    os.chmod(path, mode)


def read_json(path: Path, *, default: Any = None) -> Any:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return default
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_size > MAX_JSON_BYTES
    ):
        raise PluginError("invalid_state", f"状态文件不安全：{path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PluginError("invalid_state", f"无法读取状态文件：{path}", str(error)) from error


def atomic_write_json(path: Path, value: Any, mode: int = 0o600) -> None:
    ensure_directory(path.parent)
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    if len(encoded) > MAX_JSON_BYTES:
        raise PluginError("state_too_large", f"状态文件超过限制：{path}")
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
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def require_within(root: Path, target: Path) -> Path:
    root_resolved = root.resolve(strict=True)
    target_absolute = Path(os.path.abspath(target))
    try:
        relative = target_absolute.relative_to(root_resolved)
    except ValueError as error:
        raise PluginError("unsafe_path", f"路径不属于插件数据目录：{target}") from error
    if not relative.parts:
        raise PluginError("unsafe_path", f"路径不属于插件数据目录：{target}")
    cursor = root_resolved
    for part in relative.parts:
        cursor = cursor / part
        try:
            metadata = cursor.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(metadata.st_mode):
            raise PluginError("unsafe_path", f"路径包含符号链接：{cursor}")
    return target_absolute


def remove_owned_tree(root: Path, target: Path) -> None:
    resolved = require_within(root, target)
    try:
        metadata = resolved.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"拒绝删除符号链接：{resolved}")
    if stat.S_ISREG(metadata.st_mode):
        resolved.unlink()
        return
    if not stat.S_ISDIR(metadata.st_mode):
        raise PluginError("unsafe_path", f"拒绝删除特殊文件：{resolved}")
    with os.scandir(resolved) as entries:
        children = [Path(entry.path) for entry in entries]
    for child in children:
        child_metadata = child.lstat()
        if stat.S_ISLNK(child_metadata.st_mode):
            raise PluginError("unsafe_path", f"目录包含符号链接：{child}")
        if stat.S_ISDIR(child_metadata.st_mode):
            remove_owned_tree(root, child)
        elif stat.S_ISREG(child_metadata.st_mode):
            child.unlink()
        else:
            raise PluginError("unsafe_path", f"目录包含特殊文件：{child}")
    resolved.rmdir()


def freeze_tree(path: Path, owner_uid: int | None = None, owner_gid: int | None = None) -> None:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"目录树包含符号链接：{path}")
    if stat.S_ISDIR(metadata.st_mode):
        with os.scandir(path) as entries:
            children = [Path(entry.path) for entry in entries]
        for child in children:
            freeze_tree(child, owner_uid, owner_gid)
        if owner_uid is not None:
            os.chown(path, owner_uid, owner_gid if owner_gid is not None else -1)
        os.chmod(path, 0o555)
        return
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise PluginError("unsafe_path", f"目录树包含不安全文件：{path}")
    if owner_uid is not None:
        os.chown(path, owner_uid, owner_gid if owner_gid is not None else -1)
    os.chmod(path, 0o444)


def thaw_directory(path: Path, mode: int = 0o700) -> None:
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"不是安全目录：{path}")
    os.chmod(path, mode)


def thaw_tree(path: Path) -> None:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"目录树包含符号链接：{path}")
    if stat.S_ISDIR(metadata.st_mode):
        os.chmod(path, 0o700)
        with os.scandir(path) as entries:
            children = [Path(entry.path) for entry in entries]
        for child in children:
            thaw_tree(child)
        return
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise PluginError("unsafe_path", f"目录树包含不安全文件：{path}")
    os.chmod(path, 0o600)


def clear_owned_directory(path: Path) -> None:
    """Remove plugin-owned contents while preserving Decky's directory."""

    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise PluginError("unsafe_path", f"不是安全目录：{path}")
    thaw_tree(path)
    with os.scandir(path) as entries:
        children = [Path(entry.path) for entry in entries]
    for child in children:
        remove_owned_tree(path, child)
