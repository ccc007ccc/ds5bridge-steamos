from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from .archive import extract_fixed_tar, extract_zstd_source
from .download import ensure_download
from .errors import PluginError
from .modules import ARTIFACT_FILES, BundleValidator, ModuleLifecycle, ModuleStore, compare_outputs
from .payload import KernelPayload, ResolvedTarget, sha256_file
from .platform import HostFacts
from .runner import CommandRunner
from .storage import ensure_directory, freeze_tree, remove_owned_tree, thaw_tree
from .task import TaskStore

BUILD_STAGES = (
    "preflight",
    "verify_payload",
    "download_builder",
    "verify_builder",
    "load_builder",
    "download_headers",
    "extract_source",
    "compile_first",
    "compile_second",
    "compare_outputs",
    "validate_bundle",
    "store_bundle",
    "unload_previous",
    "load_new_modules",
    "commit_state",
    "cleanup",
)

HEADER_FILES = {"ds5bridge-steamos-headers.pkg.tar.zst", "headers.json"}
MINIMUM_FREE_BYTES = 4 * 1024 * 1024 * 1024
BUILDER_IMAGE_LABEL = "org.ds5bridge.local-build-provider=steamos"
BUILDER_IMAGE_REFERENCE = "localhost/ds5bridge-steamos-builder:*"


def normalize_image_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    digest = value.removeprefix("sha256:")
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        return None
    return f"sha256:{digest}"


class LocalBuilder:
    def __init__(
        self,
        runtime_root: Path,
        payload: KernelPayload,
        runner: CommandRunner,
        task: TaskStore,
        store: ModuleStore,
        lifecycle: ModuleLifecycle,
    ) -> None:
        self.runtime_root = runtime_root
        self.payload = payload
        self.runner = runner
        self.task = task
        self.store = store
        self.lifecycle = lifecycle

    def _podman_environment(self, host: HostFacts) -> dict[str, str]:
        return {
            "HOME": host.build_home,
            "XDG_RUNTIME_DIR": host.runtime_dir,
            "USER": host.build_user,
            "LOGNAME": host.build_user,
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }

    def _podman(self, host: HostFacts, *arguments: str) -> list[str]:
        if os.geteuid() == host.build_uid and os.getegid() == host.build_gid:
            return [str(host.commands.podman), *arguments]
        if os.geteuid() != 0:
            raise PluginError("invalid_privilege", "插件后端既不是 root，也不是 Decky 构建用户")
        return [
            str(host.commands.setpriv),
            "--reuid",
            str(host.build_uid),
            "--regid",
            str(host.build_gid),
            "--clear-groups",
            "--",
            str(host.commands.podman),
            *arguments,
        ]

    async def _inspect_builder(self, host: HostFacts) -> tuple[str, dict[str, str]] | None:
        result = await self.runner.run(
            self._podman(host, "image", "inspect", self.payload.pin["builder"]["image"]),
            environment=self._podman_environment(host),
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            return None
        try:
            values = json.loads(result.stdout)
            image = values[0]
            labels = image.get("Labels") or image.get("Config", {}).get("Labels") or {}
            image_id = normalize_image_id(image.get("Id") or image.get("ID"))
        except (IndexError, TypeError, json.JSONDecodeError) as error:
            raise PluginError("invalid_builder_image", "无法解析已缓存的 builder image", str(error)) from error
        expected = self.payload.pin["builder"]
        if (
            image_id is None
            or labels.get("org.ds5bridge.local-build-provider") != "steamos"
            or labels.get("org.ds5bridge.builder-context-sha256") != expected["context_sha256"]
        ):
            raise PluginError("builder_image_conflict", "发现同名但不属于当前版本的 builder image")
        return image_id, labels

    async def _owned_builder_images(self, host: HostFacts) -> list[str]:
        result = await self.runner.run(
            self._podman(
                host,
                "image",
                "list",
                "--filter",
                f"label={BUILDER_IMAGE_LABEL}",
                "--filter",
                f"reference={BUILDER_IMAGE_REFERENCE}",
                "--no-trunc",
                "--format",
                "{{.ID}}",
            ),
            environment=self._podman_environment(host),
            timeout=30,
        )
        images: list[str] = []
        for value in result.stdout.splitlines():
            image_id = normalize_image_id(value.strip())
            if image_id is None:
                raise PluginError("invalid_builder_image", "无法解析受管 builder image 列表")
            if image_id not in images:
                images.append(image_id)
        return images

    async def _remove_owned_builder_images(
        self,
        host: HostFacts,
        *,
        keep: str | None = None,
        strict: bool = True,
    ) -> None:
        for image_id in await self._owned_builder_images(host):
            if image_id == keep:
                continue
            result = await self.runner.run(
                self._podman(host, "image", "rm", image_id),
                environment=self._podman_environment(host),
                timeout=120,
                log=self.task.log,
                check=strict,
            )
            if result.returncode != 0:
                self.task.log("旧 builder image 暂时无法清理")

    async def _load_builder(self, host: HostFacts) -> str:
        inspected = await self._inspect_builder(host)
        if inspected is not None:
            self.task.log("复用已校验的 SteamOS builder image")
            await self._remove_owned_builder_images(host, keep=inspected[0], strict=False)
            return inspected[0]
        archive = self.payload.builder_archive
        with archive.open("rb") as handle:
            await self.runner.run(
                self._podman(host, "load"),
                environment=self._podman_environment(host),
                stdin=handle,
                timeout=900,
                log=self.task.log,
            )
        inspected = await self._inspect_builder(host)
        if inspected is None:
            raise PluginError("builder_load_failed", "builder image 导入后仍不可用")
        await self._remove_owned_builder_images(host, keep=inspected[0], strict=False)
        return inspected[0]

    async def _fetch_headers(
        self,
        host: HostFacts,
        target: ResolvedTarget,
        image_id: str,
        work: Path,
    ) -> tuple[Path, dict[str, Any]]:
        stream = work / "headers.tar"
        with stream.open("xb") as output:
            await self.runner.run(
                self._podman(
                    host,
                    "run",
                    "--rm",
                    "--pull=never",
                    "--read-only",
                    "--cap-drop=all",
                    "--security-opt=no-new-privileges",
                    "--security-opt=label=disable",
                    "--pids-limit=1024",
                    "--memory=3g",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=2g",
                    "--entrypoint",
                    "/usr/local/bin/ds5bridge-steamos-headers",
                    "--env",
                    f"REPOSITORY_SUFFIX={target.repository_suffix}",
                    "--env",
                    f"HEADERS_PACKAGE={target.headers_package}",
                    "--env",
                    f"HEADERS_VERSION={target.headers_version}",
                    "--env",
                    f"KERNEL_RELEASE={target.kernel_release}",
                    image_id,
                ),
                environment=self._podman_environment(host),
                stdout=output,
                timeout=900,
                log=self.task.log,
            )
            output.flush()
            os.fsync(output.fileno())
        headers = work / "headers"
        extract_fixed_tar(stream, headers, HEADER_FILES, maximum_bytes=512 * 1024 * 1024)
        try:
            receipt = json.loads((headers / "headers.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise PluginError("invalid_headers", "SteamOS headers 收据无效", str(error)) from error
        archive = headers / "ds5bridge-steamos-headers.pkg.tar.zst"
        if (
            not isinstance(receipt, dict)
            or receipt.get("schema") != 1
            or receipt.get("package") != target.headers_package
            or receipt.get("version") != target.headers_version
            or receipt.get("kernel_release") != target.kernel_release
            or receipt.get("archive") != archive.name
            or receipt.get("size") != archive.stat().st_size
            or receipt.get("sha256") != sha256_file(archive)
        ):
            raise PluginError("invalid_headers", "SteamOS headers 与当前内核不匹配")
        freeze_tree(headers)
        return headers, receipt

    async def _compile(
        self,
        host: HostFacts,
        target: ResolvedTarget,
        image_id: str,
        source_root: Path,
        headers: Path,
        headers_receipt: dict[str, Any],
        work: Path,
        pass_name: str,
    ) -> Path:
        stream = work / f"artifact-{pass_name}.tar"
        with stream.open("xb") as output:
            await self.runner.run(
                self._podman(
                    host,
                    "run",
                    "--rm",
                    "--pull=never",
                    "--network=none",
                    "--read-only",
                    "--cap-drop=all",
                    "--security-opt=no-new-privileges",
                    "--security-opt=label=disable",
                    "--pids-limit=4096",
                    "--memory=8g",
                    "--tmpfs",
                    "/build:rw,nosuid,nodev,mode=1777,size=4g",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=256m",
                    "--userns=keep-id",
                    "--user",
                    f"{host.build_uid}:{host.build_gid}",
                    "--entrypoint",
                    "/usr/bin/bash",
                    "--volume",
                    f"{source_root}:/src:ro",
                    "--volume",
                    f"{headers}:/headers:ro",
                    "--env",
                    f"TARGET_ID={target.id}",
                    "--env",
                    f"KERNEL_RELEASE={target.kernel_release}",
                    "--env",
                    f"KERNEL_PACKAGE={target.kernel_package}",
                    "--env",
                    f"KERNEL_VERSION={target.kernel_version}",
                    "--env",
                    f"HEADERS_PACKAGE={target.headers_package}",
                    "--env",
                    f"HEADERS_VERSION={target.headers_version}",
                    "--env",
                    f"HEADERS_SHA256={headers_receipt['sha256']}",
                    "--env",
                    f"TARGET_ARCHITECTURE={target.architecture}",
                    "--env",
                    f"TARGET_SHA256={target.lock_sha256}",
                    "--env",
                    f"BUILDER_BASE_IMAGE={target.builder_base_image}",
                    "--env",
                    f"BUILDER_CONTEXT_SHA256={target.builder_context_sha256}",
                    "--env",
                    f"SOURCE_REVISION={target.source_revision}",
                    "--env",
                    f"SOURCE_DATE_EPOCH={target.source_date_epoch}",
                    "--env",
                    "SOURCE_DIRTY=false",
                    "--env",
                    "OUTPUT_ROOT=/build/output",
                    "--env",
                    "DS5BRIDGE_ARTIFACT_STREAM=true",
                    "--env",
                    "MODULE_SIGNING=disabled",
                    "--env",
                    "HEADERS_ARCHIVE=/headers/ds5bridge-steamos-headers.pkg.tar.zst",
                    image_id,
                    "/src/tools/kernel-builder/build-module.sh",
                ),
                environment=self._podman_environment(host),
                stdout=output,
                timeout=900,
                log=self.task.log,
            )
            output.flush()
            os.fsync(output.fileno())
        artifacts = work / f"output-{pass_name}"
        extract_fixed_tar(stream, artifacts, ARTIFACT_FILES, maximum_bytes=256 * 1024 * 1024)
        freeze_tree(artifacts)
        return artifacts

    async def build_and_activate(self, host: HostFacts, task_id: str) -> dict[str, Any]:
        target = self.payload.resolve(host)
        work_root = self.runtime_root / "work"
        ensure_directory(self.runtime_root)
        ensure_directory(work_root)
        os.chmod(work_root, 0o711)
        work = work_root / task_id
        ensure_directory(work)
        os.chmod(work, 0o711)
        published: Path | None = None
        failed_stage: tuple[str, str] | None = None
        try:
            self.task.stage("preflight", "检查 SteamOS、空间和当前内核")
            available = shutil.disk_usage(self.runtime_root).free
            if available < MINIMUM_FREE_BYTES:
                raise PluginError("insufficient_space", "本地构建至少需要 4 GiB 可用空间")

            self.task.stage("verify_payload", "校验插件捆绑的固定内核源码")
            self.payload.validate()
            source_archive = self.payload.pin["source"]["archive"]
            if sha256_file(self.payload.source_archive) != source_archive["sha256"]:
                raise PluginError("invalid_payload", "固定内核源码校验失败")

            builder_archive = self.payload.pin["builder"]["archive"]
            builder_size = builder_archive["size"]
            builder_mib = (builder_size + 1024**2 - 1) // 1024**2
            self.task.stage("download_builder", f"准备 SteamOS 编译环境（首次约 {builder_mib} MiB）")
            downloaded = await ensure_download(
                self.payload.builder_url,
                self.payload.builder_archive,
                builder_archive["size"],
                builder_archive["sha256"],
                lambda done, total: self.task.progress(done, total),
            )
            self.task.log("builder 下载并缓存完成" if downloaded else "复用已校验的 builder 下载缓存")

            self.task.stage("verify_builder", "校验编译环境")
            if sha256_file(self.payload.builder_archive) != builder_archive["sha256"]:
                raise PluginError("invalid_builder", "builder archive 校验失败")

            self.task.stage("load_builder", "载入 rootless Podman 编译环境")
            image_id = await self._load_builder(host)

            self.task.stage("download_headers", "获取当前完整内核对应的 SteamOS headers")
            headers, headers_receipt = await self._fetch_headers(host, target, image_id, work)

            self.task.stage("extract_source", "展开固定内核源码")
            source_root = extract_zstd_source(
                self.payload.source_archive,
                work / "source",
                host.commands.zstd,
            )
            freeze_tree(work / "source")

            self.task.stage("compile_first", "第一次离线编译")
            first = await self._compile(
                host, target, image_id, source_root, headers, headers_receipt, work, "a"
            )

            self.task.stage("compile_second", "第二次离线编译")
            second = await self._compile(
                host, target, image_id, source_root, headers, headers_receipt, work, "b"
            )

            self.task.stage("compare_outputs", "比较两次构建结果")
            compare_outputs(first, second)

            self.task.stage("validate_bundle", "校验模块 ABI、vermagic、哈希和 manifest")
            validator = BundleValidator(self.runner, host.commands.modinfo)
            receipt = await validator.validate(first, target, self.payload, headers_receipt, image_id)

            self.task.stage("store_bundle", "保存已验证模块文件")
            published = self.store.publish(first, receipt, task_id)

            await self.lifecycle.activate(
                published,
                receipt,
                before_unload=lambda: self.task.stage("unload_previous", "卸载上一版本模块"),
                before_load=lambda: self.task.stage(
                    "load_new_modules", "加载新模块并执行基础健康核对"
                ),
                before_commit=lambda: self.task.stage("commit_state", "提交活动模块状态"),
            )
            return self.lifecycle.snapshot(host)
        except BaseException:
            snapshot = self.task.snapshot
            if isinstance(snapshot.get("stage"), str):
                failed_stage = (snapshot["stage"], str(snapshot.get("message", "")))
            if published is not None:
                state = self.store.state()
                active = state.get("active_bundle") if state.get("status") == "active" else None
                if active != self.store.relative(published):
                    self.store.delete_bundle(published)
            raise
        finally:
            self.task.stage("cleanup", "清理本次构建临时环境")
            if work.exists():
                thaw_tree(work)
                remove_owned_tree(self.runtime_root, work)
            if failed_stage is not None:
                self.task.stage(*failed_stage)

    async def remove_builder(self, host: HostFacts) -> None:
        await self._remove_owned_builder_images(host)
        if self.payload.builder_archive.exists():
            self.payload.builder_archive.unlink()
        cache_root = self.runtime_root / "cache"
        if cache_root.exists():
            remove_owned_tree(self.runtime_root, cache_root)
