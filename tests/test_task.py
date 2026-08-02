from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
from ds5bridge_steamos.storage import atomic_write_json
from ds5bridge_steamos.task import MAX_LOG_LINES, TaskStore, sanitize_log


class TaskStoreTests(unittest.TestCase):
    def test_task_persists_progress_and_recovers_as_interrupted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "task.json"
            store = TaskStore(path)
            task_id = store.begin("build_install", ["preflight", "compile"], "开始")
            store.stage("compile", "编译")
            store.progress(5, 10)
            reloaded = TaskStore(path)
            self.assertEqual(reloaded.snapshot["id"], task_id)
            self.assertTrue(reloaded.interrupt_if_running())
            self.assertEqual(TaskStore(path).snapshot["status"], "interrupted")

    def test_task_rejects_concurrent_work_and_bounds_logs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = TaskStore(Path(temporary) / "task.json")
            store.begin("build_install", ["preflight"], "开始")
            with self.assertRaises(PluginError):
                store.begin("delete", ["preflight"], "删除")
            for index in range(MAX_LOG_LINES + 20):
                store.log(f"line {index}")
            self.assertEqual(len(store.snapshot["log"]), MAX_LOG_LINES)

    def test_success_always_finishes_the_declared_stage_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = TaskStore(Path(temporary) / "task.json")
            store.begin("enable_bridge", ["prepare", "start", "verify"], "开始")

            store.succeed("完成")

            self.assertEqual(store.snapshot["status"], "succeeded")
            self.assertEqual(store.snapshot["stage"], "verify")
            self.assertEqual(store.snapshot["stage_index"], 3)
            self.assertEqual(store.snapshot["stage_total"], 3)

    def test_load_repairs_an_incomplete_success_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "task.json"
            snapshot = TaskStore.idle()
            snapshot.update(
                status="succeeded",
                stage="prepare",
                stage_index=1,
                stage_total=3,
                stages=["prepare", "start", "verify"],
            )
            atomic_write_json(path, snapshot)

            store = TaskStore(path)

            self.assertEqual(store.snapshot["stage"], "verify")
            self.assertEqual(store.snapshot["stage_index"], 3)

    def test_log_sanitizer_removes_query_and_environment_values(self) -> None:
        value = sanitize_log("GET https://example.test/a?token=secret API_TOKEN=secret")
        self.assertNotIn("secret", value)
        self.assertIn("<redacted>", value)

    def test_old_enable_result_is_migrated_away_from_live_controller_claim(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "task.json"
            legacy = TaskStore.idle()
            legacy.update(
                kind="enable_bridge",
                status="succeeded",
                message="DS5Bridge 已启用，正在等待或桥接手柄",
            )
            atomic_write_json(path, legacy)

            store = TaskStore(path)

            self.assertEqual(store.snapshot["message"], "DS5Bridge 已启用")
            self.assertEqual(TaskStore(path).snapshot["message"], "DS5Bridge 已启用")


if __name__ == "__main__":
    unittest.main()
