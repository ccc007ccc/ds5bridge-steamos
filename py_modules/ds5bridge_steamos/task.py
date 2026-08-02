from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import PluginError
from .storage import atomic_write_json, read_json

MAX_LOG_LINES = 200
MAX_LOG_LINE_BYTES = 2048
_URL_QUERY = re.compile(r"(https?://[^\s?]+)\?[^\s]+")
_ENV_ASSIGNMENT = re.compile(r"\b[A-Z][A-Z0-9_]{2,}=\S+")


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def sanitize_log(line: str) -> str:
    value = line.replace("\x00", "").replace("\r", "").strip()
    value = _URL_QUERY.sub(r"\1?<redacted>", value)
    value = _ENV_ASSIGNMENT.sub("<environment-redacted>", value)
    encoded = value.encode("utf-8", errors="replace")[:MAX_LOG_LINE_BYTES]
    return encoded.decode("utf-8", errors="ignore")


class TaskStore:
    def __init__(self, path: Path, on_change: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.path = path
        self.on_change = on_change
        self._snapshot = self._load()

    def _load(self) -> dict[str, Any]:
        value = read_json(self.path, default=None)
        if value is None:
            return self.idle()
        if not isinstance(value, dict) or value.get("schema") != 1:
            raise PluginError("invalid_task", "任务状态格式无效")
        value = dict(value)
        changed = False
        if (
            value.get("kind") == "enable_bridge"
            and value.get("status") == "succeeded"
            and value.get("message") == "DS5Bridge 已启用，正在等待或桥接手柄"
        ):
            value["message"] = "DS5Bridge 已启用"
            changed = True
        stages = value.get("stages")
        if (
            value.get("status") == "succeeded"
            and isinstance(stages, list)
            and stages
            and all(isinstance(stage, str) for stage in stages)
            and (value.get("stage") != stages[-1] or value.get("stage_index") != len(stages))
        ):
            value["stage"] = stages[-1]
            value["stage_index"] = len(stages)
            changed = True
        if changed:
            value["updated_at"] = _now()
            atomic_write_json(self.path, value)
        return value

    @staticmethod
    def idle() -> dict[str, Any]:
        return {
            "schema": 1,
            "id": None,
            "kind": None,
            "status": "idle",
            "stage": None,
            "stage_index": 0,
            "stage_total": 0,
            "started_at": None,
            "updated_at": _now(),
            "bytes_done": None,
            "bytes_total": None,
            "message": "",
            "error_code": None,
            "log": [],
        }

    @property
    def snapshot(self) -> dict[str, Any]:
        return dict(self._snapshot, log=list(self._snapshot.get("log", [])))

    @property
    def running(self) -> bool:
        return self._snapshot.get("status") == "running"

    def _save(self) -> None:
        self._snapshot["updated_at"] = _now()
        atomic_write_json(self.path, self._snapshot)
        if self.on_change is not None:
            self.on_change(self.snapshot)

    def begin(self, kind: str, stages: Sequence[str], message: str) -> str:
        if self.running:
            raise PluginError("task_busy", "另一个模块任务正在执行")
        task_id = str(uuid.uuid4())
        self._snapshot = {
            "schema": 1,
            "id": task_id,
            "kind": kind,
            "status": "running",
            "stage": stages[0] if stages else None,
            "stage_index": 1 if stages else 0,
            "stage_total": len(stages),
            "started_at": _now(),
            "updated_at": _now(),
            "bytes_done": None,
            "bytes_total": None,
            "message": message,
            "error_code": None,
            "log": [],
            "stages": list(stages),
        }
        self._save()
        return task_id

    def stage(self, name: str, message: str) -> None:
        if not self.running:
            raise PluginError("task_not_running", "没有正在执行的任务")
        stages = self._snapshot.get("stages", [])
        if name not in stages:
            raise PluginError("invalid_task_stage", f"未知任务阶段：{name}")
        self._snapshot.update(
            stage=name,
            stage_index=stages.index(name) + 1,
            message=message,
            bytes_done=None,
            bytes_total=None,
        )
        self._save()

    def progress(self, done: int, total: int | None, message: str | None = None) -> None:
        if not self.running or done < 0 or (total is not None and (total <= 0 or done > total)):
            raise PluginError("invalid_task_progress", "任务进度无效")
        self._snapshot["bytes_done"] = done
        self._snapshot["bytes_total"] = total
        if message is not None:
            self._snapshot["message"] = message
        self._save()

    def log(self, line: str) -> None:
        if not self.running:
            return
        value = sanitize_log(line)
        if not value:
            return
        lines = list(self._snapshot.get("log", []))
        lines.append({"at": _now(), "stage": self._snapshot.get("stage"), "message": value})
        self._snapshot["log"] = lines[-MAX_LOG_LINES:]
        self._save()

    def succeed(self, message: str) -> None:
        stages = self._snapshot.get("stages", [])
        self._snapshot.update(
            status="succeeded",
            stage=stages[-1] if stages else None,
            stage_index=len(stages),
            message=message,
            bytes_done=None,
            bytes_total=None,
            error_code=None,
        )
        self._save()

    def fail(self, error: PluginError) -> None:
        self.log(error.detail or error.message)
        self._snapshot.update(
            status="failed",
            message=error.message,
            bytes_done=None,
            bytes_total=None,
            error_code=error.code,
        )
        self._save()

    def interrupt_if_running(self) -> bool:
        if not self.running:
            return False
        self._snapshot.update(
            status="interrupted",
            message="上一次任务因 Loader 或系统重启而中断，可以安全重试",
            bytes_done=None,
            bytes_total=None,
            error_code="task_interrupted",
        )
        self._save()
        return True
