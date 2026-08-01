from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import PluginError
from .payload import KernelPayload, ResolvedTarget
from .platform import CommandPaths, HostFacts
from .runner import CommandRunner
from .storage import atomic_write_json, ensure_directory, read_json, remove_owned_tree

ARTIFACT_FILES = {
    "SHA256SUMS",
    "ds5bridge_gadget.ko",
    "ds5bridge_gadget.ko.zst",
    "ds5bridge_vhci.ko",
    "ds5bridge_vhci.ko.zst",
    "manifest.json",
}
CHECKSUM_FILES = ARTIFACT_FILES - {"SHA256SUMS"}
MODULE_NAMES = ("ds5bridge_vhci", "ds5bridge_gadget")
_CHECKSUM = re.compile(r"^([a-f0-9]{64})  ([A-Za-z0-9._+-]+)$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compare_outputs(first: Path, second: Path) -> None:
    for name in sorted(ARTIFACT_FILES):
        left = first / name
        right = second / name
        if not left.is_file() or not right.is_file() or left.read_bytes() != right.read_bytes():
            raise PluginError("build_not_reproducible", f"两次构建产物不一致：{name}")


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise PluginError("invalid_bundle", "模块 manifest 无效", str(error)) from error
    if not isinstance(value, dict):
        raise PluginError("invalid_bundle", "模块 manifest 根节点无效")
    return value


def _verify_checksums(output: Path) -> None:
    try:
        lines = (output / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError) as error:
        raise PluginError("invalid_bundle", "无法读取模块校验和", str(error)) from error
    values: dict[str, str] = {}
    for line in lines:
        match = _CHECKSUM.fullmatch(line)
        if not match or match.group(2) in values:
            raise PluginError("invalid_bundle", "模块校验和格式无效")
        values[match.group(2)] = match.group(1)
    if set(values) != CHECKSUM_FILES:
        raise PluginError("invalid_bundle", "模块校验和附件集合无效")
    for name, digest in values.items():
        path = output / name
        if not path.is_file() or path.is_symlink() or _sha256(path) != digest:
            raise PluginError("invalid_bundle", f"模块文件校验失败：{name}")


class BundleValidator:
    def __init__(self, runner: CommandRunner, modinfo: Path) -> None:
        self.runner = runner
        self.modinfo = modinfo

    async def _modinfo(self, field: str, module: Path) -> str:
        result = await self.runner.run(
            [str(self.modinfo), "-F", field, str(module)],
            timeout=15,
        )
        return result.stdout.strip()

    async def validate(
        self,
        output: Path,
        target: ResolvedTarget,
        payload: KernelPayload,
        headers_receipt: dict[str, Any],
        builder_image_id: str,
    ) -> dict[str, Any]:
        found = {path.name for path in output.iterdir() if path.is_file()}
        if found != ARTIFACT_FILES or any(path.is_symlink() for path in output.iterdir()):
            raise PluginError("invalid_bundle", "模块附件集合无效")
        _verify_checksums(output)
        manifest = _load_manifest(output / "manifest.json")
        target_manifest = manifest.get("target", {})
        source = manifest.get("source", {})
        builder = manifest.get("builder", {})
        if (
            manifest.get("schema") != 2
            or target_manifest.get("id") != target.id
            or target_manifest.get("architecture") != target.architecture
            or target_manifest.get("kernel_release") != target.kernel_release
            or target_manifest.get("lock_sha256") != target.lock_sha256
            or target_manifest.get("kernel")
            != {"package": target.kernel_package, "version": target.kernel_version}
            or target_manifest.get("headers")
            != {
                "package": target.headers_package,
                "version": target.headers_version,
                "sha256": headers_receipt.get("sha256"),
            }
            or source.get("revision") != target.source_revision
            or source.get("date_epoch") != target.source_date_epoch
            or source.get("dirty") is not False
            or builder.get("base_image") != target.builder_base_image
            or builder.get("context_sha256") != target.builder_context_sha256
        ):
            raise PluginError("invalid_bundle", "模块 manifest 与当前构建目标不匹配")
        bundle = manifest.get("bundle", {})
        modules = bundle.get("modules")
        if (
            bundle.get("name") != "ds5bridge-native-usb"
            or bundle.get("implementation_stage") != 7
            or bundle.get("load_order") != list(MODULE_NAMES)
            or not isinstance(modules, list)
            or [module.get("name") for module in modules] != list(MODULE_NAMES)
        ):
            raise PluginError("invalid_bundle", "模块 bundle 合同无效")
        checked_modules: list[dict[str, Any]] = []
        for module in modules:
            name = module["name"]
            path = output / module.get("uncompressed_file", "")
            compressed = output / module.get("file", "")
            if (
                path.name != f"{name}.ko"
                or compressed.name != f"{name}.ko.zst"
                or path.stat().st_size != module.get("uncompressed_size")
                or compressed.stat().st_size != module.get("size")
                or _sha256(path) != module.get("uncompressed_sha256")
                or _sha256(compressed) != module.get("sha256")
            ):
                raise PluginError("invalid_bundle", f"模块 manifest 文件信息无效：{name}")
            actual = {
                "name": await self._modinfo("name", path),
                "version": await self._modinfo("version", path),
                "abi": await self._modinfo("ds5bridge_abi", path),
                "stage": await self._modinfo("ds5bridge_stage", path),
                "vermagic": await self._modinfo("vermagic", path),
            }
            expected = {
                "name": name,
                "version": str(module.get("version")),
                "abi": str(module.get("abi")),
                "stage": str(module.get("implementation_stage")),
                "vermagic": str(module.get("vermagic")).strip(),
            }
            mismatches = [
                f"{field}: expected={expected[field]!r} actual={actual[field]!r}"
                for field in expected
                if actual[field] != expected[field]
            ]
            if not actual["vermagic"].startswith(f"{target.kernel_release} "):
                mismatches.append(
                    f"vermagic does not start with current kernel {target.kernel_release!r}"
                )
            if mismatches:
                raise PluginError(
                    "invalid_bundle",
                    f"模块 ELF 元数据无效：{name}",
                    "; ".join(mismatches),
                )
            checked_modules.append(
                {
                    "name": name,
                    "file": path.name,
                    "sha256": module["uncompressed_sha256"],
                    "size": module["uncompressed_size"],
                    "version": module["version"],
                    "abi": module["abi"],
                    "implementation_stage": module["implementation_stage"],
                    "vermagic": actual["vermagic"],
                    "kernel_dependencies": list(module.get("kernel_dependencies", [])),
                }
            )
        return {
            "schema": 1,
            "kind": "ds5bridge_steamos_bundle",
            "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "target_id": target.id,
            "target_lock_sha256": target.lock_sha256,
            "architecture": target.architecture,
            "kernel_release": target.kernel_release,
            "kernel_package": target.kernel_package,
            "kernel_version": target.kernel_version,
            "headers": dict(headers_receipt),
            "source_revision": target.source_revision,
            "builder_release_tag": target.builder_release_tag,
            "builder_image": target.builder_image,
            "builder_image_id": builder_image_id,
            "builder_context_sha256": target.builder_context_sha256,
            "implementation_stage": bundle["implementation_stage"],
            "load_order": list(MODULE_NAMES),
            "modules": checked_modules,
        }


class ModuleStore:
    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = runtime_root
        self.modules_root = runtime_root / "modules"
        self.state_path = runtime_root / "state.json"

    def state(self) -> dict[str, Any]:
        value = read_json(self.state_path, default={"schema": 1, "status": "empty"})
        if not isinstance(value, dict) or value.get("schema") != 1:
            raise PluginError("invalid_state", "模块状态格式无效")
        return value

    def bundle(self, relative: str | None) -> tuple[Path, dict[str, Any]] | None:
        if relative is None:
            return None
        path = self.runtime_root / relative
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self.modules_root.resolve(strict=True))
        except (OSError, ValueError) as error:
            raise PluginError("invalid_state", "模块收据路径无效", str(error)) from error
        if path.is_symlink() or not path.is_dir():
            raise PluginError("invalid_state", "模块收据目录不安全")
        receipt = read_json(path / "receipt.json")
        if not isinstance(receipt, dict) or receipt.get("kind") != "ds5bridge_steamos_bundle":
            raise PluginError("invalid_state", "模块收据无效")
        return path, receipt

    def active(self) -> tuple[Path, dict[str, Any]] | None:
        state = self.state()
        if state.get("status") == "active":
            return self.bundle(state.get("active_bundle"))
        if state.get("status") == "activating":
            return self.bundle(state.get("candidate_bundle"))
        return None

    def publish(self, output: Path, receipt: dict[str, Any], task_id: str) -> Path:
        ensure_directory(self.runtime_root)
        ensure_directory(self.modules_root)
        kernel_root = self.modules_root / receipt["kernel_release"]
        ensure_directory(kernel_root)
        name = f"{receipt['source_revision'][:12]}-{receipt['target_id'].rsplit('-', 1)[-1]}"
        final = kernel_root / name
        if final.exists():
            current = read_json(final / "receipt.json")
            current_identity = dict(current) if isinstance(current, dict) else {}
            receipt_identity = dict(receipt)
            current_identity.pop("created_at", None)
            receipt_identity.pop("created_at", None)
            if current_identity == receipt_identity:
                return final
            raise PluginError("bundle_collision", "模块版本目录已存在但收据不匹配")
        candidate = kernel_root / f".candidate-{task_id}"
        ensure_directory(candidate)
        try:
            for file_name in sorted(ARTIFACT_FILES):
                source = output / file_name
                target = candidate / file_name
                with source.open("rb") as source_handle, target.open("xb") as target_handle:
                    shutil.copyfileobj(source_handle, target_handle, length=1024 * 1024)
                    target_handle.flush()
                    os.fsync(target_handle.fileno())
                os.chmod(target, 0o400)
            atomic_write_json(candidate / "receipt.json", receipt, mode=0o400)
            os.chmod(candidate, 0o500)
            os.replace(candidate, final)
            directory_fd = os.open(kernel_root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except BaseException:
            if candidate.exists():
                os.chmod(candidate, 0o700)
                remove_owned_tree(self.runtime_root, candidate)
            raise
        return final

    def relative(self, path: Path) -> str:
        return str(path.relative_to(self.runtime_root))

    def begin_activation(self, candidate: Path, previous: Path | None) -> None:
        atomic_write_json(
            self.state_path,
            {
                "schema": 1,
                "status": "activating",
                "candidate_bundle": self.relative(candidate),
                "previous_bundle": None if previous is None else self.relative(previous),
            },
        )

    def commit_activation(self, candidate: Path) -> None:
        atomic_write_json(
            self.state_path,
            {"schema": 1, "status": "active", "active_bundle": self.relative(candidate)},
        )

    def rollback_activation(self, previous: Path | None) -> None:
        if previous is None:
            atomic_write_json(self.state_path, {"schema": 1, "status": "empty"})
        else:
            self.commit_activation(previous)

    def delete_bundle(self, path: Path) -> None:
        if path.exists():
            remove_owned_tree(self.runtime_root, path)

    def delete_all(self) -> None:
        if self.modules_root.exists():
            remove_owned_tree(self.runtime_root, self.modules_root)
        try:
            self.state_path.unlink()
        except FileNotFoundError:
            pass


class ModuleLifecycle:
    def __init__(
        self,
        store: ModuleStore,
        runner: CommandRunner,
        commands: CommandPaths,
        sys_module_root: Path = Path("/sys/module"),
    ) -> None:
        self.store = store
        self.runner = runner
        self.commands = commands
        self.sys_module_root = sys_module_root

    def _module_receipt(self, receipt: dict[str, Any], name: str) -> dict[str, Any]:
        matches = [module for module in receipt.get("modules", []) if module.get("name") == name]
        if len(matches) != 1:
            raise PluginError("invalid_state", f"模块收据缺少 {name}")
        return matches[0]

    def _loaded(self, name: str) -> bool:
        return (self.sys_module_root / name).is_dir()

    def _verify_loaded(self, receipt: dict[str, Any], name: str) -> None:
        module = self._module_receipt(receipt, name)
        root = self.sys_module_root / name
        try:
            version = (root / "version").read_text(encoding="ascii").strip()
            abi = (root / "parameters/abi_version").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError) as error:
            raise PluginError("module_conflict", f"无法确认已加载模块归属：{name}", str(error)) from error
        if version != module["version"] or abi != str(module["abi"]):
            raise PluginError("module_conflict", f"发现外来或版本不同的同名模块：{name}")

    def loaded_state(self, receipt: dict[str, Any]) -> bool:
        values = [self._loaded(name) for name in receipt["load_order"]]
        if any(values) and not all(values):
            raise PluginError("module_partial", "DS5Bridge 模块只加载了一部分")
        if all(values):
            for name in receipt["load_order"]:
                self._verify_loaded(receipt, name)
            return True
        return False

    async def unload(self, receipt: dict[str, Any]) -> None:
        for name in reversed(receipt["load_order"]):
            if not self._loaded(name):
                continue
            self._verify_loaded(receipt, name)
            await self.runner.run([str(self.commands.rmmod), name], timeout=30)

    async def load(self, bundle: Path, receipt: dict[str, Any]) -> None:
        if receipt["kernel_release"] != os.uname().release:
            raise PluginError("kernel_changed", "模块不匹配当前完整内核版本")
        if any(self._loaded(name) for name in receipt["load_order"]):
            if self.loaded_state(receipt):
                return
        dependencies: list[str] = []
        for module in receipt["modules"]:
            for dependency in module.get("kernel_dependencies", []):
                if dependency not in dependencies:
                    dependencies.append(dependency)
        for dependency in dependencies:
            await self.runner.run([str(self.commands.modprobe), dependency], timeout=30)
        loaded: list[str] = []
        try:
            for name in receipt["load_order"]:
                module = self._module_receipt(receipt, name)
                path = bundle / module["file"]
                if _sha256(path) != module["sha256"]:
                    raise PluginError("invalid_bundle", f"加载前模块哈希改变：{name}")
                await self.runner.run([str(self.commands.insmod), str(path)], timeout=30)
                loaded.append(name)
                self._verify_loaded(receipt, name)
        except BaseException:
            for name in reversed(loaded):
                try:
                    await self.runner.run([str(self.commands.rmmod), name], timeout=30)
                except PluginError:
                    pass
            raise

    async def activate(
        self,
        candidate: Path,
        receipt: dict[str, Any],
        *,
        before_unload: Callable[[], None] | None = None,
        before_load: Callable[[], None] | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> None:
        old = self.store.active()
        previous_path = old[0] if old is not None else None
        previous_receipt = old[1] if old is not None else None
        self.store.begin_activation(candidate, previous_path)
        try:
            if previous_receipt is not None and self.loaded_state(previous_receipt):
                if before_unload is not None:
                    before_unload()
                await self.unload(previous_receipt)
            if before_load is not None:
                before_load()
            await self.load(candidate, receipt)
        except BaseException:
            try:
                if any(self._loaded(name) for name in receipt["load_order"]):
                    await self.unload(receipt)
                if previous_path is not None and previous_receipt is not None:
                    await self.load(previous_path, previous_receipt)
            finally:
                self.store.rollback_activation(previous_path)
            raise
        if before_commit is not None:
            before_commit()
        self.store.commit_activation(candidate)
        if previous_path is not None and previous_path != candidate:
            self.store.delete_bundle(previous_path)

    async def recover_activation(self) -> None:
        state = self.store.state()
        if state.get("status") != "activating":
            return
        candidate = self.store.bundle(state.get("candidate_bundle"))
        previous = self.store.bundle(state.get("previous_bundle"))
        if candidate is None:
            raise PluginError("invalid_state", "中断事务缺少候选模块")
        candidate_path, candidate_receipt = candidate
        previous_path = previous[0] if previous is not None else None
        previous_receipt = previous[1] if previous is not None else None
        try:
            if any(self._loaded(name) for name in candidate_receipt["load_order"]):
                if self.loaded_state(candidate_receipt):
                    self.store.commit_activation(candidate_path)
                    if previous_path is not None and previous_path != candidate_path:
                        self.store.delete_bundle(previous_path)
                    return
            await self.load(candidate_path, candidate_receipt)
            self.store.commit_activation(candidate_path)
            if previous_path is not None and previous_path != candidate_path:
                self.store.delete_bundle(previous_path)
        except BaseException:
            if previous_path is not None and previous_receipt is not None:
                if any(self._loaded(name) for name in candidate_receipt["load_order"]):
                    try:
                        await self.unload(candidate_receipt)
                    except PluginError:
                        pass
                await self.load(previous_path, previous_receipt)
            self.store.rollback_activation(previous_path)
            raise

    async def unload_managed(self) -> None:
        active = self.store.active()
        if active is not None:
            path, receipt = active
            del path
            if any(self._loaded(name) for name in receipt["load_order"]):
                await self.unload(receipt)
        else:
            for name in MODULE_NAMES:
                if self._loaded(name):
                    raise PluginError("module_conflict", "存在无法证明归属的 DS5Bridge 模块")

    def delete_bundles(self) -> None:
        self.store.delete_all()

    async def delete_modules(self) -> None:
        await self.unload_managed()
        self.delete_bundles()

    def snapshot(self, host: HostFacts) -> dict[str, Any]:
        active = self.store.active()
        if active is None:
            return {
                "state": "missing",
                "installed": False,
                "loaded": False,
                "source_revision": None,
            }
        path, receipt = active
        if receipt["kernel_release"] != host.kernel_release:
            return {
                "state": "kernel_mismatch",
                "installed": True,
                "loaded": False,
                "source_revision": receipt["source_revision"],
                "kernel_release": receipt["kernel_release"],
            }
        loaded = self.loaded_state(receipt)
        return {
            "state": "loaded" if loaded else "ready",
            "installed": True,
            "loaded": loaded,
            "source_revision": receipt["source_revision"],
            "kernel_release": receipt["kernel_release"],
            "implementation_stage": receipt["implementation_stage"],
            "path": self.store.relative(path),
        }
