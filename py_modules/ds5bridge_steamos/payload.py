from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import PluginError
from .platform import HostFacts

_HEX_40 = re.compile(r"^[a-f0-9]{40}$")
_HEX_64 = re.compile(r"^[a-f0-9]{64}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9._+-]+$")
_GITHUB_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TAG = re.compile(r"^[A-Za-z0-9._+-]+$")


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PluginError("invalid_payload", f"无法读取固定 payload：{path.name}", str(error)) from error
    if not isinstance(value, dict):
        raise PluginError("invalid_payload", f"固定 payload 格式无效：{path.name}")
    return value


def _require_file(path: Path, size: int | None, digest: str) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise PluginError("missing_payload", f"缺少固定 payload：{path.name}", str(error)) from error
    if (
        not stat.S_ISREG(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or (size is not None and metadata.st_size != size)
    ):
        raise PluginError("invalid_payload", f"固定 payload 文件不安全：{path.name}")
    if sha256_file(path) != digest:
        raise PluginError("invalid_payload", f"固定 payload 校验失败：{path.name}")


@dataclass(frozen=True)
class ResolvedTarget:
    id: str
    lock_sha256: str
    architecture: str
    kernel_release: str
    kernel_package: str
    kernel_version: str
    headers_package: str
    headers_version: str
    repository_suffix: str
    source_revision: str
    source_date_epoch: int
    builder_image: str
    builder_context_sha256: str
    builder_base_image: str
    builder_release_tag: str


@dataclass(frozen=True)
class KernelPayload:
    root: Path
    pin: dict[str, Any]
    source_archive: Path
    builder_archive: Path

    @classmethod
    def load(cls, plugin_dir: Path, runtime_dir: Path) -> "KernelPayload":
        pin_path = plugin_dir / "config/kernel-source.json"
        pin = _json(pin_path)
        payload_root = plugin_dir / "payload/kernel"
        source = pin.get("source")
        builder = pin.get("builder")
        source_descriptor = source.get("archive") if isinstance(source, dict) else None
        builder_descriptor = builder.get("archive") if isinstance(builder, dict) else None
        if not isinstance(source_descriptor, dict) or not isinstance(builder_descriptor, dict):
            raise PluginError("invalid_payload", "kernel payload 配置格式无效")
        source_file = source_descriptor.get("file")
        builder_file = builder_descriptor.get("file")
        if not isinstance(source_file, str) or not isinstance(builder_file, str):
            raise PluginError("invalid_payload", "kernel payload 文件名无效")
        source_archive = payload_root / source_file
        builder_archive = runtime_dir / "cache/builder" / builder_file
        instance = cls(payload_root, pin, source_archive, builder_archive)
        instance.validate()
        _require_file(
            source_archive,
            source_descriptor["size"],
            source_descriptor["sha256"],
        )
        return instance

    def validate(self) -> None:
        source = self.pin.get("source")
        builder = self.pin.get("builder")
        if (
            self.pin.get("schema") != 2
            or set(self.pin) != {"schema", "source", "builder"}
            or not isinstance(source, dict)
            or not isinstance(builder, dict)
        ):
            raise PluginError("invalid_payload", "kernel payload 配置格式无效")
        source_archive = source.get("archive")
        builder_archive = builder.get("archive")
        if (
            set(source) != {"repository", "revision", "date_epoch", "archive"}
            or not _matches(_GITHUB_REPOSITORY, source.get("repository"))
            or not _matches(_HEX_40, source.get("revision"))
            or not isinstance(source.get("date_epoch"), int)
            or isinstance(source.get("date_epoch"), bool)
            or source["date_epoch"] <= 0
            or not isinstance(source_archive, dict)
            or set(source_archive) != {"file", "format", "root", "sha256", "size"}
            or source_archive.get("file") != "ds5bridge-kernel-source.tar.zst"
            or source_archive.get("format") != "tar.zst"
            or source_archive.get("root") != "ds5bridge-kernel"
            or not _matches(_HEX_64, source_archive.get("sha256"))
            or not isinstance(source_archive.get("size"), int)
            or isinstance(source_archive.get("size"), bool)
            or source_archive["size"] <= 0
        ):
            raise PluginError("invalid_payload", "固定内核源码配置无效")
        if (
            set(builder)
            != {
                "repository",
                "tag",
                "architecture",
                "image",
                "base_image",
                "context_sha256",
                "archive",
            }
            or not _matches(_GITHUB_REPOSITORY, builder.get("repository"))
            or not _matches(_TAG, builder.get("tag"))
            or builder.get("architecture") != "x86_64"
            or not isinstance(builder.get("image"), str)
            or not builder["image"].startswith("localhost/ds5bridge-steamos-builder:")
            or not isinstance(builder.get("base_image"), str)
            or re.fullmatch(r"[^\s]+@sha256:[a-f0-9]{64}", builder["base_image"]) is None
            or not _matches(_HEX_64, builder.get("context_sha256"))
            or not isinstance(builder_archive, dict)
            or set(builder_archive) != {"file", "format", "sha256", "size"}
            or builder_archive.get("file")
            != "ds5bridge-steamos-builder-x86_64.oci.tar.zst"
            or builder_archive.get("format") != "oci-archive.zst"
            or not _matches(_HEX_64, builder_archive.get("sha256"))
            or not isinstance(builder_archive.get("size"), int)
            or isinstance(builder_archive.get("size"), bool)
            or builder_archive["size"] <= 0
        ):
            raise PluginError("invalid_payload", "SteamOS 编译环境配置无效")
        if not _matches(_FILE_NAME, source_archive["file"]) or not _matches(
            _FILE_NAME, builder_archive["file"]
        ):
            raise PluginError("invalid_payload", "kernel payload 文件名无效")

    @property
    def builder_url(self) -> str:
        builder = self.pin["builder"]
        repository = builder["repository"]
        tag = builder["tag"]
        file = builder["archive"]["file"]
        return f"https://github.com/{repository}/releases/download/{tag}/{file}"

    def resolve(self, host: HostFacts) -> ResolvedTarget:
        source = self.pin["source"]
        builder = self.pin["builder"]
        values = {
            "source_revision": source["revision"],
            "source_archive": source["archive"]["sha256"],
            "architecture": host.architecture,
            "kernel_package": host.kernel_package,
            "kernel_version": host.kernel_version,
            "kernel_release": host.kernel_release,
            "headers_package": host.headers_package,
            "headers_version": host.headers_version,
            "input_kind": "steamos_archive",
            "input_value": host.repository_suffix,
            "builder_repository": builder["repository"],
            "builder_tag": builder["tag"],
            "builder_image": builder["image"],
            "builder_archive": builder["archive"]["sha256"],
            "base_image": builder["base_image"],
            "builder_context": builder["context_sha256"],
        }
        encoded = "".join(sorted(f"{key}\0{value}\n" for key, value in values.items())).encode()
        lock_sha256 = hashlib.sha256(encoded).hexdigest()
        return ResolvedTarget(
            id=f"local-{host.architecture}-{lock_sha256[:16]}",
            lock_sha256=lock_sha256,
            architecture=host.architecture,
            kernel_release=host.kernel_release,
            kernel_package=host.kernel_package,
            kernel_version=host.kernel_version,
            headers_package=host.headers_package,
            headers_version=host.headers_version,
            repository_suffix=host.repository_suffix,
            source_revision=source["revision"],
            source_date_epoch=source["date_epoch"],
            builder_image=builder["image"],
            builder_context_sha256=builder["context_sha256"],
            builder_base_image=builder["base_image"],
            builder_release_tag=builder["tag"],
        )
