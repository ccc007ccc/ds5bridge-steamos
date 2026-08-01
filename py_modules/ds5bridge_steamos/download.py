from __future__ import annotations

import asyncio
import hashlib
import os
import ssl
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from .errors import PluginError
from .storage import ensure_directory

SYSTEM_CA_BUNDLES = (
    Path("/etc/ca-certificates/extracted/tls-ca-bundle.pem"),
    Path("/etc/ssl/cert.pem"),
    Path("/etc/ssl/certs/ca-certificates.crt"),
)


def _tls_context(
    candidates: tuple[Path, ...] = SYSTEM_CA_BUNDLES,
    trusted_uid: int = 0,
) -> ssl.SSLContext:
    for candidate in candidates:
        try:
            original = candidate.lstat()
            resolved = candidate.resolve(strict=True)
            metadata = resolved.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise PluginError(
                "tls_ca_invalid",
                "无法读取 SteamOS 系统 CA 证书",
                str(error),
            ) from error
        if stat.S_ISLNK(original.st_mode) and original.st_uid != trusted_uid:
            raise PluginError("tls_ca_invalid", "SteamOS 系统 CA 链接所有者无效")
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != trusted_uid
            or metadata.st_mode & 0o022
            or metadata.st_size <= 0
            or metadata.st_size > 4 * 1024 * 1024
        ):
            raise PluginError("tls_ca_invalid", "SteamOS 系统 CA 证书文件不可信")
        try:
            return ssl.create_default_context(cafile=str(resolved))
        except (OSError, ssl.SSLError) as error:
            raise PluginError("tls_ca_invalid", "无法载入 SteamOS 系统 CA 证书", str(error)) from error
    raise PluginError("tls_ca_missing", "找不到 SteamOS 系统 CA 证书")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(
    url: str,
    destination: Path,
    expected_size: int,
    progress: Callable[[int, int], None],
) -> None:
    partial = destination.with_name(f".{destination.name}.part")
    existing = partial.stat().st_size if partial.is_file() else 0
    if existing > expected_size:
        partial.unlink()
        existing = 0
    context = _tls_context()

    def open_response(offset: int):
        headers = {"User-Agent": "ds5bridge-steamos/1"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=headers)
        return urllib.request.urlopen(request, timeout=120, context=context)

    try:
        response = open_response(existing)
        if existing and getattr(response, "status", None) != 206:
            response.close()
            partial.unlink()
            existing = 0
            response = open_response(0)
        mode = "ab" if existing else "wb"
        done = existing
        last_update = 0.0
        progress(done, expected_size)
        with response, partial.open(mode) as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if done > expected_size:
                    raise PluginError("builder_download_invalid", "builder 下载大小超过固定值")
                now = time.monotonic()
                if now - last_update >= 0.25 or done == expected_size:
                    progress(done, expected_size)
                    last_update = now
            handle.flush()
            os.fsync(handle.fileno())
    except PluginError:
        raise
    except (OSError, urllib.error.URLError) as error:
        raise PluginError("builder_download_failed", "编译环境下载失败，可以保留进度后重试", str(error)) from error


async def ensure_download(
    url: str,
    destination: Path,
    expected_size: int,
    expected_sha256: str,
    progress: Callable[[int, int], None],
) -> bool:
    ensure_directory(destination.parent)
    if destination.is_file() and destination.stat().st_size == expected_size:
        digest = await asyncio.to_thread(_sha256, destination)
        if digest == expected_sha256:
            return False
        destination.unlink()
    loop = asyncio.get_running_loop()

    def report(done: int, total: int) -> None:
        loop.call_soon_threadsafe(progress, done, total)

    await asyncio.to_thread(_download, url, destination, expected_size, report)
    await asyncio.sleep(0)
    if destination.with_name(f".{destination.name}.part").stat().st_size != expected_size:
        raise PluginError("builder_download_invalid", "builder 下载大小不完整")
    partial = destination.with_name(f".{destination.name}.part")
    digest = await asyncio.to_thread(_sha256, partial)
    if digest != expected_sha256:
        partial.unlink()
        raise PluginError("builder_download_invalid", "builder 下载校验失败")
    os.chmod(partial, 0o400)
    os.replace(partial, destination)
    return True
