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
    plan: dict[str, Any]
    builder: dict[str, Any]
    source_archive: Path
    builder_archive: Path

    @classmethod
    def load(cls, plugin_dir: Path, runtime_dir: Path) -> "KernelPayload":
        pin_path = plugin_dir / "config/kernel-source.json"
        pin = _json(pin_path)
        payload_root = plugin_dir / "payload/kernel"
        plan_path = payload_root / pin["source"]["plan_file"]
        source_archive = payload_root / pin["source"]["archive_file"]
        descriptor_path = payload_root / pin["builder"]["descriptor_file"]
        _require_file(plan_path, None, pin["source"]["plan_sha256"])
        _require_file(source_archive, pin["source"]["archive_size"], pin["source"]["archive_sha256"])
        _require_file(descriptor_path, None, pin["builder"]["descriptor_sha256"])
        plan = _json(plan_path)
        builder = _json(descriptor_path)
        builder_archive = runtime_dir / "cache/builder" / pin["builder"]["archive_file"]
        instance = cls(payload_root, pin, plan, builder, source_archive, builder_archive)
        instance.validate()
        return instance

    def validate(self) -> None:
        source = self.pin.get("source", {})
        builder_pin = self.pin.get("builder", {})
        if self.pin.get("schema") != 1 or not _HEX_40.fullmatch(source.get("revision", "")):
            raise PluginError("invalid_payload", "kernel pin 格式无效")
        if self.plan.get("schema") != 3 or self.plan.get("repository") != self.pin.get("repository"):
            raise PluginError("invalid_payload", "local-build plan 格式无效")
        if self.plan.get("release_tag") != source.get("release_tag"):
            raise PluginError("invalid_payload", "源码 release 不匹配")
        plan_source = self.plan.get("source", {})
        archive = plan_source.get("archive", {})
        if (
            plan_source.get("revision") != source.get("revision")
            or archive.get("file") != source.get("archive_file")
            or archive.get("sha256") != source.get("archive_sha256")
            or archive.get("size") != source.get("archive_size")
        ):
            raise PluginError("invalid_payload", "源码 archive 与 plan 不匹配")
        if (
            self.builder.get("schema") != 1
            or self.builder.get("repository") != self.pin.get("repository")
            or not _HEX_40.fullmatch(self.builder.get("source_revision", ""))
        ):
            raise PluginError("invalid_payload", "builder descriptor 格式无效")
        for key in (
            "release_tag",
            "image",
            "context_sha256",
        ):
            if self.builder.get(key) != builder_pin.get(key):
                raise PluginError("invalid_payload", f"builder {key} 不匹配")
        descriptor_archive = self.builder.get("archive", {})
        pin_keys = {
            "file": "archive_file",
            "sha256": "archive_sha256",
            "size": "archive_size",
            "uncompressed_sha256": "uncompressed_sha256",
            "uncompressed_size": "uncompressed_size",
        }
        for key, pin_key in pin_keys.items():
            if descriptor_archive.get(key) != builder_pin.get(pin_key):
                raise PluginError("invalid_payload", f"builder archive {key} 不匹配")
        matches = [
            value
            for value in self.plan.get("builders", [])
            if value.get("provider") == "steamos" and value.get("architecture") == "x86_64"
        ]
        if len(matches) != 1 or matches[0] != {key: value for key, value in self.builder.items() if key not in {"schema", "repository", "source_revision"}}:
            raise PluginError("invalid_payload", "plan 中的 SteamOS builder 不匹配")

    @property
    def builder_url(self) -> str:
        repository = self.pin["repository"]
        tag = self.pin["builder"]["release_tag"]
        file = self.pin["builder"]["archive_file"]
        return f"https://github.com/{repository}/releases/download/{tag}/{file}"

    def resolve(self, host: HostFacts) -> ResolvedTarget:
        source = self.plan["source"]
        builder = self.plan["builders"][0]
        values = {
            "source_revision": source["revision"],
            "architecture": host.architecture,
            "kernel_package": host.kernel_package,
            "kernel_version": host.kernel_version,
            "kernel_release": host.kernel_release,
            "headers_package": host.headers_package,
            "headers_version": host.headers_version,
            "headers_sha256": "dynamic",
            "input_kind": "steamos_archive",
            "input_value": host.repository_suffix,
            "builder_provider": builder["provider"],
            "builder_release": builder["release_tag"],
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
            builder_release_tag=builder["release_tag"],
        )
