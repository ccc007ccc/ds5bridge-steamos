import {
  ButtonItem,
  Field,
  Navigation,
  PanelSection,
  PanelSectionRow,
  SteamSpinner,
  ToggleField,
} from "@decky/ui";
import { useState } from "react";
import { FaSlidersH } from "react-icons/fa";

import { FULL_PAGE_CONTROLLER_ROUTE } from "./fullPage";
import { moduleStateLabel, shortRevision } from "./format";
import { ActionContent, primaryAction } from "./moduleActions";
import { TaskLog, TaskSummary } from "./taskView";
import type { Snapshot, TaskSnapshot } from "./types";
import { useSnapshot } from "./useSnapshot";

function Notice({ message, code }: { message: string; code?: string | null }) {
  return (
    <div
      style={{
        background: "rgba(242,109,120,.09)",
        borderLeft: "3px solid #f26d78",
        borderRadius: "4px",
        fontSize: "12px",
        lineHeight: "17px",
        margin: "8px 0",
        overflowWrap: "anywhere",
        padding: "8px 10px",
      }}
    >
      {message}
      {code ? <div style={{ color: "rgba(255,255,255,.64)", marginTop: "6px" }}>{code}</div> : null}
    </div>
  );
}

function TaskPanel({ task }: { task: TaskSnapshot }) {
  const [logsOpen, setLogsOpen] = useState(false);
  if (task.status === "idle") return null;
  return (
    <PanelSection title="任务进度">
      <PanelSectionRow>
        <TaskSummary task={task} />
      </PanelSectionRow>
      {task.log.length > 0 ? (
        <PanelSectionRow>
          <ButtonItem
            bottomSeparator="none"
            layout="below"
            onClick={() => setLogsOpen((value) => !value)}
          >
            {logsOpen ? "收起日志" : `展开日志（${task.log.length}）`}
          </ButtonItem>
        </PanelSectionRow>
      ) : null}
      {logsOpen ? (
        <PanelSectionRow>
          <TaskLog task={task} />
        </PanelSectionRow>
      ) : null}
    </PanelSection>
  );
}

function StatusView({ snapshot }: { snapshot: Snapshot }) {
  const platform = snapshot.platform;
  const module = snapshot.module;
  const status = snapshot.integration.runtime.status;
  const telemetry = snapshot.integration.runtime.telemetry;
  const valueStyle = {
    color: "rgba(255,255,255,.72)",
    fontFamily: "monospace",
    overflowWrap: "anywhere" as const,
    textAlign: "right" as const,
  };
  return (
    <PanelSection title="运行状态">
      <PanelSectionRow>
        <Field label="手柄">
          <span style={valueStyle}>{status?.state === "bridged" ? "正在桥接" : status?.state === "available" ? "已连接" : status?.state === "blocked" ? "已阻止" : "未连接"}</span>
        </Field>
        {status?.state === "bridged" && telemetry?.rate_hz ? (
          <Field label="输入采样率">
            <span style={valueStyle}>{telemetry.rate_hz.toFixed(1)} Hz</span>
          </Field>
        ) : null}
        {status?.state === "bridged" && telemetry && telemetry.link !== "unknown" ? (
          <Field label="蓝牙链路">
            <span style={valueStyle}>{telemetry?.link === "good" ? "良好" : telemetry?.link === "fair" ? "一般" : "较差"}</span>
          </Field>
        ) : null}
        <Field label="内核模块">
          <span style={valueStyle}>{moduleStateLabel(module)}</span>
        </Field>
        <Field label="SteamOS 内核">
          <span style={valueStyle}>{platform?.kernel_release ?? "不可用"}</span>
        </Field>
        <Field label="模块源码">
          <span style={valueStyle}>{shortRevision(module.source_revision)}</span>
        </Field>
      </PanelSectionRow>
    </PanelSection>
  );
}

export function Panel() {
  const { snapshot, requestError, pending, invoke, setEnabled } = useSnapshot();
  if (!snapshot) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <SteamSpinner background="transparent" /> 正在读取状态…
          {requestError ? <Notice message={requestError} /> : null}
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const busy = pending || snapshot.task.status === "running";
  const backendError = snapshot.error ?? snapshot.integration.error ?? snapshot.integration.runtime.error ?? snapshot.module.error;
  const action = primaryAction(snapshot.module);
  const needsInstall = snapshot.module.state === "missing"
    || snapshot.module.state === "kernel_mismatch"
    || snapshot.module.installed === false;
  const installAction = action?.route === "start_local_build" ? action : null;

  return (
    <div style={{ minWidth: 0, paddingBottom: "16px", width: "100%" }}>
      {backendError ? <Notice code={backendError.code} message={backendError.message} /> : null}
      {requestError ? <Notice message={requestError} /> : null}
      {needsInstall ? (
        null
      ) : (
        <>
          <PanelSection title="运行控制">
            <PanelSectionRow>
              <ToggleField
                label="启用 DS5Bridge"
                description={snapshot.integration.state === "starting" ? "正在启动模块、hook 与 runtime" : snapshot.integration.state === "stopping" ? "正在停止 runtime、hook 与模块" : snapshot.integration.state === "running" ? "模块、BlueZ hook 与 runtime 均已启用" : "关闭时会停止 hook 并卸载内核模块"}
                checked={snapshot.integration.desired_enabled}
                disabled={busy || Boolean(snapshot.error)}
                onChange={(checked) => void setEnabled(checked)}
              />
            </PanelSectionRow>
          </PanelSection>
          <StatusView snapshot={snapshot} />
          <PanelSection>
            <PanelSectionRow>
              <ButtonItem
                bottomSeparator="none"
                layout="below"
                onClick={() => {
                  Navigation.Navigate(FULL_PAGE_CONTROLLER_ROUTE);
                  Navigation.CloseSideMenus();
                }}
              >
                <ActionContent icon={<FaSlidersH aria-hidden="true" />} label="高级功能" />
              </ButtonItem>
            </PanelSectionRow>
          </PanelSection>
        </>
      )}
      <TaskPanel task={snapshot.task} />
      {needsInstall && installAction ? (
        <PanelSection title="模块安装">
          <PanelSectionRow>
            <ButtonItem
              bottomSeparator="none"
              disabled={busy || Boolean(snapshot.error)}
              layout="below"
              onClick={() => void invoke(installAction.route)}
            >
              <ActionContent icon={installAction.icon} label={installAction.label} />
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      ) : null}
    </div>
  );
}
