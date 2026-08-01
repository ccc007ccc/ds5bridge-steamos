from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ds5bridge_steamos.errors import PluginError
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

    def test_log_sanitizer_removes_query_and_environment_values(self) -> None:
        value = sanitize_log("GET https://example.test/a?token=secret API_TOKEN=secret")
        self.assertNotIn("secret", value)
        self.assertIn("<redacted>", value)


if __name__ == "__main__":
    unittest.main()
