import {
  ButtonItem,
  ConfirmModal,
  Field,
  Focusable,
  PanelSection,
  PanelSectionRow,
  SteamSpinner,
  showModal,
} from "@decky/ui";
import type { ReactElement } from "react";
import { useEffect, useState } from "react";
import { FaDownload, FaPlay, FaSyncAlt, FaTrash } from "react-icons/fa";

import {
  formatBytes,
  formatElapsed,
  moduleStateLabel,
  shortRevision,
  stageLabel,
  taskPercent,
} from "./format";
import type { ModuleSnapshot, Snapshot, TaskSnapshot } from "./types";
import { installStyles } from "./styles";
import { useSnapshot } from "./useSnapshot";

function confirmDelete(): Promise<boolean> {
  return new Promise((resolve) => {
    let modal: ReturnType<typeof showModal> | undefined;
    const close = (value: boolean) => {
      resolve(value);
      modal?.Close();
    };
    modal = showModal(
      <ConfirmModal
        strTitle="删除模块文件"
        strDescription="将先卸载由 DS5Bridge 管理的模块，再删除所有已构建 bundle。编译环境缓存会保留，之后可直接重新构建。"
        strOKButtonText="删除"
        strCancelButtonText="取消"
        bDestructiveWarning
        onOK={() => close(true)}
        onCancel={() => close(false)}
      />,
      undefined,
      { strTitle: "删除模块文件", bNeverPopOut: true },
    );
  });
}

function useNow(running: boolean): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!running) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);
  return now;
}

function TaskView({ task }: { task: TaskSnapshot }) {
  const [logsOpen, setLogsOpen] = useState(false);
  const running = task.status === "running";
  const now = useNow(running);
  if (task.status === "idle") return null;
  const statusTone = task.status === "failed" || task.status === "interrupted"
    ? "error"
    : task.status === "succeeded"
      ? "success"
      : "normal";
  const stage = stageLabel(task.stage);
  const percent = taskPercent(task);
  const headline = task.status === "succeeded"
    ? "操作已完成"
    : task.status === "failed"
      ? `失败于：${stage}`
      : task.status === "interrupted"
        ? `中断于：${stage}`
        : stage;
  const count = task.stage_total > 0
    ? `${task.status === "succeeded" ? task.stage_total : task.stage_index}/${task.stage_total}`
    : null;
  const message = task.status === "succeeded"
    ? task.kind === "delete_modules" ? "模块文件已删除" : "模块已构建并加载"
    : task.message;
  return (
    <PanelSection title="任务进度">
      <PanelSectionRow>
        <div className="ds5s-progress" role="status">
          <div className="ds5s-task-heading">
            <span className="ds5s-task-stage">{headline}</span>
            {count ? <span className="ds5s-task-count">{count}</span> : null}
          </div>
          <div
            aria-label={headline}
            aria-valuemax={100}
            aria-valuemin={0}
            aria-valuenow={percent}
            className="ds5s-progress-track"
            role="progressbar"
          >
            <div
              className={`ds5s-progress-fill${statusTone === "error" ? " ds5s-progress-fill--error" : statusTone === "success" ? " ds5s-progress-fill--success" : ""}`}
              style={{ width: `${percent}%` }}
            />
          </div>
          <div className="ds5s-task-meta">
            <span>{percent}%</span>
            <span>已耗时 {formatElapsed(task.started_at, now)}</span>
          </div>
          <div className={`ds5s-notice${statusTone === "error" ? " ds5s-notice--error" : statusTone === "success" ? " ds5s-notice--success" : ""}`}>
            {message}
            {task.error_code ? <div className="ds5s-helper">错误代码：{task.error_code}</div> : null}
          </div>
          {task.bytes_done !== null && task.bytes_total !== null ? (
            <div className="ds5s-helper">
              已下载 {formatBytes(task.bytes_done)} / {formatBytes(task.bytes_total)}
            </div>
          ) : null}
          {task.log.length > 0 ? (
            <>
              <ButtonItem
                bottomSeparator="none"
                layout="below"
                onClick={() => setLogsOpen((value) => !value)}
              >
                {logsOpen ? "收起日志" : `展开日志（${task.log.length}）`}
              </ButtonItem>
              {logsOpen ? (
                <Focusable className="ds5s-log" tabIndex={0}>
                  {task.log.map((line, index) => (
                    <div className="ds5s-log-line" key={`${line.at}-${index}`}>
                      [{stageLabel(line.stage)}] {line.message}
                    </div>
                  ))}
                </Focusable>
              ) : null}
            </>
          ) : null}
        </div>
      </PanelSectionRow>
    </PanelSection>
  );
}

interface PrimaryAction {
  label: string;
  route: "start_local_build" | "load_modules";
  icon: ReactElement;
}

function primaryAction(module: ModuleSnapshot): PrimaryAction | null {
  switch (module.state) {
    case "missing":
      return {
        label: "本地构建并启用",
        route: "start_local_build",
        icon: <FaDownload aria-hidden="true" />,
      };
    case "kernel_mismatch":
      return {
        label: "为当前内核重新构建",
        route: "start_local_build",
        icon: <FaSyncAlt aria-hidden="true" />,
      };
    case "ready":
      return {
        label: "加载模块",
        route: "load_modules",
        icon: <FaPlay aria-hidden="true" />,
      };
    case "loaded":
      return {
        label: module.update_available ? "构建并更新模块" : "重新构建并更新",
        route: "start_local_build",
        icon: <FaSyncAlt aria-hidden="true" />,
      };
    default:
      return null;
  }
}

function StatusView({ snapshot }: { snapshot: Snapshot }) {
  const platform = snapshot.platform;
  const module = snapshot.module;
  return (
    <PanelSection title="当前状态">
      <PanelSectionRow>
        <Field label="SteamOS 内核">
          <span className="ds5s-value">{platform?.kernel_release ?? "不可用"}</span>
        </Field>
        <Field label="模块状态">
          <span className="ds5s-value">{moduleStateLabel(module)}</span>
        </Field>
        <Field label="模块源码">
          <span className="ds5s-value">{shortRevision(module.source_revision)}</span>
        </Field>
        <Field label="开发阶段">
          <span className="ds5s-value">Stage 7</span>
        </Field>
      </PanelSectionRow>
    </PanelSection>
  );
}

export function Panel() {
  useEffect(() => installStyles(), []);
  const { snapshot, requestError, pending, invoke } = useSnapshot();
  if (!snapshot) {
    return (
      <div className="ds5s-root">
        <PanelSection>
          <PanelSectionRow>
            <SteamSpinner background="transparent" /> 正在读取模块状态…
            {requestError ? <div className="ds5s-notice ds5s-notice--error">{requestError}</div> : null}
          </PanelSectionRow>
        </PanelSection>
      </div>
    );
  }
  const busy = pending || snapshot.task.status === "running";
  const action = primaryAction(snapshot.module);
  const backendError = snapshot.error ?? snapshot.module.error;
  return (
    <div className="ds5s-root">
      <StatusView snapshot={snapshot} />
      {backendError ? (
        <div className="ds5s-notice ds5s-notice--error">
          {backendError.message}
          <div className="ds5s-helper">{backendError.code}</div>
        </div>
      ) : null}
      {requestError ? <div className="ds5s-notice ds5s-notice--error">{requestError}</div> : null}
      <TaskView task={snapshot.task} />
      <PanelSection title="模块操作">
        <PanelSectionRow>
          {action ? (
            <ButtonItem
              bottomSeparator="none"
              disabled={busy || Boolean(snapshot.error)}
              layout="below"
              onClick={() => void invoke(action.route)}
            >
              <span className="ds5s-button-content">
                {action.icon}
                <span>{action.label}</span>
              </span>
            </ButtonItem>
          ) : null}
          {snapshot.module.installed ? (
            <ButtonItem
              bottomSeparator="none"
              disabled={busy}
              layout="below"
              onClick={() => {
                void confirmDelete().then((confirmed) => {
                  if (confirmed) void invoke("delete_modules");
                });
              }}
            >
              <span className="ds5s-button-content ds5s-danger">
                <FaTrash aria-hidden="true" />
                <span>删除模块文件</span>
              </span>
            </ButtonItem>
          ) : null}
        </PanelSectionRow>
      </PanelSection>
    </div>
  );
}
