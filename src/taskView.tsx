import { Focusable, ProgressBar } from "@decky/ui";
import { useEffect, useState } from "react";

import {
  formatBytes,
  formatElapsed,
  stageLabel,
  taskElapsedEnd,
  taskPercent,
} from "./format";
import type { TaskSnapshot } from "./types";

function useNow(running: boolean): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);
  return now;
}

export function TaskSummary({ task }: { task: TaskSnapshot }) {
  const running = task.status === "running";
  const now = useNow(running);
  if (task.status === "idle") return null;

  const failed = task.status === "failed" || task.status === "interrupted";
  const succeeded = task.status === "succeeded";
  const stage = stageLabel(task.stage);
  const percent = taskPercent(task);
  const headline = succeeded
    ? "操作已完成"
    : task.status === "failed"
      ? `失败于：${stage}`
      : task.status === "interrupted"
        ? `中断于：${stage}`
        : stage;
  const count = task.stage_total > 0
    ? `${succeeded ? task.stage_total : task.stage_index}/${task.stage_total}`
    : null;
  const message = succeeded
    ? task.kind === "delete_modules" ? "模块文件已删除" : "模块已构建并加载"
    : task.message;
  const borderColor = failed ? "#f26d78" : succeeded ? "#67c587" : "#e9b44c";
  const background = failed
    ? "rgba(242,109,120,.09)"
    : succeeded
      ? "rgba(103,197,135,.09)"
      : "rgba(233,180,76,.09)";

  return (
    <div role="status" style={{ minWidth: 0, overflow: "hidden", width: "100%" }}>
      <div style={{ alignItems: "flex-start", display: "flex", gap: "8px", marginBottom: "8px" }}>
        <span style={{ flex: "1 1 auto", fontSize: "14px", lineHeight: "19px", overflowWrap: "anywhere" }}>
          {headline}
        </span>
        {count ? (
          <span style={{ color: "rgba(255,255,255,.64)", flex: "0 0 auto", font: "12px/19px monospace" }}>
            {count}
          </span>
        ) : null}
      </div>
      <ProgressBar focusable={false} nProgress={percent} nTransitionSec={running ? 0.2 : 0} />
      <div
        style={{
          color: "rgba(255,255,255,.64)",
          display: "flex",
          flexWrap: "wrap",
          fontSize: "12px",
          gap: "4px 12px",
          justifyContent: "space-between",
          lineHeight: "17px",
          margin: "6px 0 8px",
          width: "100%",
        }}
      >
        <span>{percent}%</span>
        <span>已耗时 {formatElapsed(task.started_at, taskElapsedEnd(task, now))}</span>
      </div>
      <div
        style={{
          background,
          borderLeft: `3px solid ${borderColor}`,
          borderRadius: "4px",
          fontSize: "12px",
          lineHeight: "17px",
          margin: "8px 0",
          overflowWrap: "anywhere",
          padding: "8px 10px",
        }}
      >
        {message}
        {task.error_code ? (
          <div style={{ color: "rgba(255,255,255,.64)", marginTop: "6px" }}>
            错误代码：{task.error_code}
          </div>
        ) : null}
      </div>
      {task.bytes_done !== null && task.bytes_total !== null ? (
        <div style={{ color: "rgba(255,255,255,.64)", fontSize: "12px", lineHeight: "17px" }}>
          已下载 {formatBytes(task.bytes_done)} / {formatBytes(task.bytes_total)}
        </div>
      ) : null}
    </div>
  );
}

export function TaskLog({ task }: { task: TaskSnapshot }) {
  if (task.log.length === 0) return null;
  return (
    <Focusable
      style={{
        background: "rgba(0,0,0,.28)",
        borderRadius: "4px",
        maxHeight: "360px",
        overflow: "auto",
        padding: "8px",
      }}
      tabIndex={0}
    >
      {task.log.map((line, index) => (
        <div
          key={`${line.at}-${index}`}
          style={{
            color: "rgba(255,255,255,.72)",
            font: "11px/15px monospace",
            marginBottom: "6px",
            overflowWrap: "anywhere",
            whiteSpace: "pre-wrap",
          }}
        >
          [{stageLabel(line.stage)}] {line.message}
        </div>
      ))}
    </Focusable>
  );
}
