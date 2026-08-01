#!/usr/bin/env python3
"""Manual SteamOS integration test. It never loads kernel modules."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "py_modules"))

from ds5bridge_steamos.builder import BUILD_STAGES, LocalBuilder  # noqa: E402
from ds5bridge_steamos.errors import PluginError  # noqa: E402
from ds5bridge_steamos.modules import ModuleStore  # noqa: E402
from ds5bridge_steamos.payload import KernelPayload  # noqa: E402
from ds5bridge_steamos.platform import probe_host  # noqa: E402
from ds5bridge_steamos.runner import CommandRunner  # noqa: E402
from ds5bridge_steamos.storage import remove_owned_tree, thaw_tree  # noqa: E402
from ds5bridge_steamos.task import TaskStore  # noqa: E402


class NoLoadLifecycle:
    def __init__(self, store: ModuleStore) -> None:
        self.store = store

    async def activate(self, candidate: Path, receipt: dict, **callbacks: object) -> None:
        for name in ("before_unload", "before_load", "before_commit"):
            callback = callbacks.get(name)
            if callable(callback):
                callback()
        self.store.commit_activation(candidate)

    def snapshot(self, host: object) -> dict:
        active = self.store.active()
        assert active is not None
        return {
            "state": "validated-not-loaded",
            "loaded": False,
            "source_revision": active[1]["source_revision"],
            "kernel_release": active[1]["kernel_release"],
        }


async def run(runtime: Path, keep: bool) -> int:
    host = probe_host(os.environ.get("USER", "deck"), str(Path.home()))
    payload = KernelPayload.load(REPOSITORY_ROOT, runtime)
    runner = CommandRunner()
    task = TaskStore(runtime / "task.json")
    store = ModuleStore(runtime)
    lifecycle = NoLoadLifecycle(store)
    builder = LocalBuilder(runtime, payload, runner, task, store, lifecycle)  # type: ignore[arg-type]
    task_id = task.begin("build_validate", BUILD_STAGES, "开始无加载集成测试")
    try:
        result = await builder.build_and_activate(host, task_id)
        task.succeed("本地构建、双构建比较与模块验证通过；未加载模块")
        print(json.dumps({"result": result, "task": task.snapshot}, ensure_ascii=False, indent=2))
        return 0
    except PluginError as error:
        task.fail(error)
        print(json.dumps(task.snapshot, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    finally:
        if not keep:
            try:
                await builder.remove_builder(host)
            except PluginError as error:
                print(f"builder cleanup failed: {error}", file=sys.stderr)
            if runtime.exists():
                thaw_tree(runtime)
                remove_owned_tree(runtime.parent, runtime)


async def cleanup(runtime: Path) -> int:
    for name in ("ds5bridge_vhci", "ds5bridge_gadget"):
        if (Path("/sys/module") / name).is_dir():
            raise SystemExit("cleanup-only refuses to touch a loaded host module")
    host = probe_host(os.environ.get("USER", "deck"), str(Path.home()))
    payload = KernelPayload.load(REPOSITORY_ROOT, runtime)
    runner = CommandRunner()
    task = TaskStore(runtime / "task.json")
    store = ModuleStore(runtime)
    builder = LocalBuilder(
        runtime,
        payload,
        runner,
        task,
        store,
        NoLoadLifecycle(store),  # type: ignore[arg-type]
    )
    await builder.remove_builder(host)
    if runtime.exists():
        thaw_tree(runtime)
        remove_owned_tree(runtime.parent, runtime)
    print(json.dumps({"cleaned": str(runtime)}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true", help="run the real container build")
    parser.add_argument("--cleanup-only", action="store_true", help="remove the retained test cache")
    parser.add_argument("--keep", action="store_true", help="keep test cache and bundle")
    parser.add_argument("--runtime-dir", type=Path)
    arguments = parser.parse_args()
    if arguments.cleanup_only:
        if arguments.runtime_dir is None or not arguments.runtime_dir.is_dir():
            parser.error("--cleanup-only requires an existing --runtime-dir")
        return asyncio.run(cleanup(arguments.runtime_dir.resolve()))
    if not arguments.execute:
        parser.error("this manual test requires --execute")
    if arguments.runtime_dir is None:
        runtime = Path(tempfile.mkdtemp(prefix="ds5bridge-steamos-build-"))
    else:
        runtime = arguments.runtime_dir.resolve()
        runtime.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(runtime, arguments.keep))


if __name__ == "__main__":
    raise SystemExit(main())
