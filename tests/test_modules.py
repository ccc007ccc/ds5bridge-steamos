from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.modules import MODULE_NAMES, ModuleLifecycle, ModuleStore
from ds5bridge_steamos.platform import CommandPaths
from ds5bridge_steamos.runner import CommandResult


class FakeRunner:
    def __init__(self, sys_module_root: Path, receipt: dict) -> None:
        self.root = sys_module_root
        self.receipt = receipt

    async def run(self, arguments: list[str], **_: object) -> CommandResult:
        command = Path(arguments[0]).name
        if command == "insmod":
            name = Path(arguments[1]).stem
            module = next(value for value in self.receipt["modules"] if value["name"] == name)
            root = self.root / name
            (root / "parameters").mkdir(parents=True)
            (root / "version").write_text(module["version"], encoding="ascii")
            (root / "parameters/abi_version").write_text(str(module["abi"]), encoding="ascii")
        elif command == "rmmod":
            root = self.root / arguments[1]
            for child in sorted(root.rglob("*"), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            root.rmdir()
        return CommandResult("", "")


class RollbackRunner(FakeRunner):
    def __init__(self, sys_module_root: Path, candidate: Path) -> None:
        super().__init__(sys_module_root, {})
        self.candidate = candidate
        self.failed = False

    async def run(self, arguments: list[str], **_: object) -> CommandResult:
        command = Path(arguments[0]).name
        if command == "insmod":
            path = Path(arguments[1])
            data = json.loads((path.parent / "receipt.json").read_text(encoding="utf-8"))
            if path.parent == self.candidate and path.stem == "ds5bridge_gadget" and not self.failed:
                self.failed = True
                raise PluginError("load_failed", "candidate load failed")
            self.receipt = data
        return await super().run(arguments)


def receipt(kernel_release: str) -> dict:
    modules = []
    for name, version, abi in (
        ("ds5bridge_vhci", "0.10.2", 4),
        ("ds5bridge_gadget", "0.1.0", 1),
    ):
        modules.append(
            {
                "name": name,
                "file": f"{name}.ko",
                "sha256": "",
                "size": 1,
                "version": version,
                "abi": abi,
                "implementation_stage": 7 if name.endswith("vhci") else 0,
                "vermagic": f"{kernel_release} test",
                "kernel_dependencies": [],
            }
        )
    return {
        "schema": 1,
        "kind": "ds5bridge_steamos_bundle",
        "kernel_release": kernel_release,
        "source_revision": "a" * 40,
        "implementation_stage": 7,
        "load_order": list(MODULE_NAMES),
        "modules": modules,
    }


class ModuleLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_activation_loads_candidate_and_commits_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            store = ModuleStore(runtime)
            bundle = runtime / "modules/test/bundle"
            bundle.mkdir(parents=True)
            data = receipt(os.uname().release)
            for module in data["modules"]:
                path = bundle / module["file"]
                path.write_bytes(b"x")
                module["sha256"] = hashlib.sha256(b"x").hexdigest()
            (bundle / "receipt.json").write_text(json.dumps(data), encoding="utf-8")
            sys_modules = Path(temporary) / "sys-module"
            sys_modules.mkdir()
            runner = FakeRunner(sys_modules, data)
            lifecycle = ModuleLifecycle(store, runner, CommandPaths(), sys_modules)  # type: ignore[arg-type]
            await lifecycle.activate(bundle, data)
            self.assertEqual(store.state()["status"], "active")
            self.assertTrue(all((sys_modules / name).is_dir() for name in MODULE_NAMES))

    async def test_delete_unloads_owned_modules_and_removes_bundles(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            store = ModuleStore(runtime)
            bundle = runtime / "modules/test/bundle"
            bundle.mkdir(parents=True)
            data = receipt(os.uname().release)
            for module in data["modules"]:
                path = bundle / module["file"]
                path.write_bytes(b"x")
                module["sha256"] = hashlib.sha256(b"x").hexdigest()
            (bundle / "receipt.json").write_text(json.dumps(data), encoding="utf-8")
            store.commit_activation(bundle)
            sys_modules = Path(temporary) / "sys-module"
            sys_modules.mkdir()
            runner = FakeRunner(sys_modules, data)
            lifecycle = ModuleLifecycle(store, runner, CommandPaths(), sys_modules)  # type: ignore[arg-type]
            await lifecycle.load(bundle, data)
            await lifecycle.delete_modules()
            self.assertFalse(store.modules_root.exists())
            self.assertFalse(any(sys_modules.iterdir()))

    async def test_failed_update_restores_the_previous_loaded_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "runtime"
            runtime.mkdir()
            store = ModuleStore(runtime)
            old = runtime / "modules/test/old"
            candidate = runtime / "modules/test/candidate"
            old.mkdir(parents=True)
            candidate.mkdir()
            old_receipt = receipt(os.uname().release)
            candidate_receipt = receipt(os.uname().release)
            for module in candidate_receipt["modules"]:
                module["version"] = f"{module['version']}-new"
            for bundle, data in ((old, old_receipt), (candidate, candidate_receipt)):
                for module in data["modules"]:
                    path = bundle / module["file"]
                    path.write_bytes(bundle.name.encode())
                    module["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                (bundle / "receipt.json").write_text(json.dumps(data), encoding="utf-8")
            store.commit_activation(old)
            sys_modules = Path(temporary) / "sys-module"
            sys_modules.mkdir()
            runner = RollbackRunner(sys_modules, candidate)
            lifecycle = ModuleLifecycle(store, runner, CommandPaths(), sys_modules)  # type: ignore[arg-type]
            await lifecycle.load(old, old_receipt)

            with self.assertRaisesRegex(PluginError, "candidate load failed"):
                await lifecycle.activate(candidate, candidate_receipt)

            active = store.active()
            self.assertIsNotNone(active)
            self.assertEqual(active[0], old)  # type: ignore[index]
            for module in old_receipt["modules"]:
                version = (sys_modules / module["name"] / "version").read_text(encoding="ascii")
                self.assertEqual(version, module["version"])


if __name__ == "__main__":
    unittest.main()
