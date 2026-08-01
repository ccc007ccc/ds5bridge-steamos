import {
  ButtonItem,
  ConfirmModal,
  Field,
  Focusable,
  PanelSection,
  PanelSectionRow,
  ProgressBarWithInfo,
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
  const stageText = task.stage_total > 0
    ? `${stage} · ${task.stage_index}/${task.stage_total}`
    : stage;
  return (
    <PanelSection title="任务进度">
      <PanelSectionRow>
        <div className="ds5s-progress" role="status">
          <ProgressBarWithInfo
            bottomSeparator="none"
            focusable={false}
            nProgress={taskPercent(task)}
            sOperationText={stageText}
            sTimeRemaining={`已耗时 ${formatElapsed(task.started_at, now)}`}
          />
          <div className={`ds5s-notice${statusTone === "error" ? " ds5s-notice--error" : statusTone === "success" ? " ds5s-notice--success" : ""}`}>
            {task.message}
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
                label={logsOpen ? "收起日志" : `展开日志（${task.log.length}）`}
                onClick={() => setLogsOpen((value) => !value)}
              />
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
  description: string;
  route: "start_local_build" | "load_modules";
  icon: ReactElement;
}

function primaryAction(module: ModuleSnapshot): PrimaryAction | null {
  switch (module.state) {
    case "missing":
      return {
        label: "本地构建并启用",
        description: "首次需要下载约 832 MiB 的 SteamOS 编译环境；之后会复用缓存。",
        route: "start_local_build",
        icon: <FaDownload aria-hidden="true" />,
      };
    case "kernel_mismatch":
      return {
        label: "为当前内核重新构建",
        description: "保留旧模块，先构建并验证新版本，成功后再切换。",
        route: "start_local_build",
        icon: <FaSyncAlt aria-hidden="true" />,
      };
    case "ready":
      return {
        label: "加载模块",
        description: "加载已经为当前完整内核验证过的模块。",
        route: "load_modules",
        icon: <FaPlay aria-hidden="true" />,
      };
    case "loaded":
      return {
        label: module.update_available ? "构建并更新模块" : "重新构建并更新",
        description: "新模块完整构建并验证成功后才替换当前版本，失败会保留旧版本。",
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
        <div className="ds5s-notice">
          当前为 Stage 7 开发测试版。普通本地构建只执行自动校验，不要求用户运行项目资格测试。
        </div>
      </PanelSectionRow>
    </PanelSection>
  );
}

export function Panel() {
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
              label={action.label}
              description={action.description}
              icon={action.icon}
              disabled={busy || Boolean(snapshot.error)}
              onClick={() => void invoke(action.route)}
            />
          ) : null}
          {snapshot.module.installed ? (
            <ButtonItem
              label={<span className="ds5s-danger">删除模块文件</span>}
              description="卸载受管模块并删除所有 bundle；保留编译环境缓存。"
              icon={<FaTrash aria-hidden="true" />}
              disabled={busy}
              onClick={() => {
                void confirmDelete().then((confirmed) => {
                  if (confirmed) void invoke("delete_modules");
                });
              }}
            />
          ) : null}
          {!action && !snapshot.module.installed && !backendError ? (
            <div className="ds5s-helper">当前没有可执行的模块操作。</div>
          ) : null}
        </PanelSectionRow>
      </PanelSection>
    </div>
  );
}
