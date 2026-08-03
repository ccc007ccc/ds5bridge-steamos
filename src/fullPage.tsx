import {
  DialogBody,
  DialogButton,
  DialogControlsSection,
  DialogControlsSectionHeader,
  Field,
  Focusable,
  Navigation,
  SidebarNavigation,
  SteamSpinner,
} from "@decky/ui";
import { FaGithub, FaInfoCircle, FaListAlt, FaMicrochip, FaTrash, FaVolumeUp } from "react-icons/fa";

import packageManifest from "../package.json";
import { moduleStateLabel, shortRevision } from "./format";
import { ActionContent, confirmDelete, primaryAction } from "./moduleActions";
import { TaskLog, TaskSummary } from "./taskView";
import { AudioHapticsPage } from "./runtimePages";
import type { Snapshot } from "./types";
import { useSnapshot } from "./useSnapshot";

export const FULL_PAGE_ROUTE = "/ds5bridge";
export const FULL_PAGE_AUDIO_ROUTE = `${FULL_PAGE_ROUTE}/audio`;
export const FULL_PAGE_MODULE_ROUTE = `${FULL_PAGE_ROUTE}/modules`;
const FULL_PAGE_TASK_ROUTE = `${FULL_PAGE_ROUTE}/tasks`;
const FULL_PAGE_ABOUT_ROUTE = `${FULL_PAGE_ROUTE}/about`;
const PLUGIN_VERSION = packageManifest.version;
const SOURCE_REPOSITORIES = [
  ["SteamOS 插件", "https://github.com/ccc007ccc/ds5bridge-steamos"],
  ["Runtime", "https://github.com/ccc007ccc/ds5bridge-runtime"],
  ["内核模块", "https://github.com/ccc007ccc/ds5bridge-kernel"],
] as const;

function Notice({ message, code }: { message: string; code?: string | null }) {
  return (
    <div
      style={{
        background: "rgba(242,109,120,.09)",
        borderLeft: "3px solid #f26d78",
        borderRadius: "4px",
        marginBottom: "16px",
        overflowWrap: "anywhere",
        padding: "10px 12px",
      }}
    >
      {message}
      {code ? <div style={{ color: "var(--gpSystemLightestGrey)", marginTop: "6px" }}>{code}</div> : null}
    </div>
  );
}

function ModulePage({
  snapshot,
  requestError,
  busy,
  invoke,
}: {
  snapshot: Snapshot;
  requestError: string | null;
  busy: boolean;
  invoke: ReturnType<typeof useSnapshot>["invoke"];
}) {
  const action = primaryAction(snapshot.module);
  const backendError = snapshot.error ?? snapshot.integration.error ?? snapshot.integration.runtime.error ?? snapshot.module.error;
  const valueStyle = { color: "var(--gpSystemLightestGrey)", fontFamily: "monospace", overflowWrap: "anywhere" as const };
  return (
    <DialogBody>
      {backendError ? <Notice code={backendError.code} message={backendError.message} /> : null}
      {requestError ? <Notice message={requestError} /> : null}
      <DialogControlsSection>
        <DialogControlsSectionHeader>模块状态</DialogControlsSectionHeader>
        <Field label="状态"><span style={valueStyle}>{moduleStateLabel(snapshot.module)}</span></Field>
        <Field label="SteamOS 内核"><span style={valueStyle}>{snapshot.platform?.kernel_release ?? "不可用"}</span></Field>
        <Field label="模块源码"><span style={valueStyle}>{shortRevision(snapshot.module.source_revision)}</span></Field>
        {snapshot.module.update_available ? (
          <Field label="新版源码"><span style={valueStyle}>{shortRevision(snapshot.module.desired_source_revision)}</span></Field>
        ) : null}
      </DialogControlsSection>
      <DialogControlsSection>
        <DialogControlsSectionHeader>模块维护</DialogControlsSectionHeader>
        <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
          {action ? (
            <DialogButton
              disabled={busy || Boolean(snapshot.error)}
              onClick={() => void invoke(action.route)}
              style={{ minWidth: "240px" }}
            >
              <ActionContent icon={action.icon} label={action.label} />
            </DialogButton>
          ) : null}
          {snapshot.module.installed ? (
            <DialogButton
              disabled={busy}
              onClick={() => {
                void confirmDelete().then((confirmed) => {
                  if (confirmed) void invoke("delete_modules");
                });
              }}
              style={{ minWidth: "240px" }}
            >
              <ActionContent danger icon={<FaTrash aria-hidden="true" />} label="删除模块文件" />
            </DialogButton>
          ) : null}
        </Focusable>
      </DialogControlsSection>
      {snapshot.task.status !== "idle" ? (
        <DialogControlsSection>
          <DialogControlsSectionHeader>最近任务</DialogControlsSectionHeader>
          <TaskSummary task={snapshot.task} />
        </DialogControlsSection>
      ) : null}
    </DialogBody>
  );
}

function TaskPage({ snapshot }: { snapshot: Snapshot }) {
  return (
    <DialogBody>
      <DialogControlsSection>
        <DialogControlsSectionHeader>任务状态</DialogControlsSectionHeader>
        {snapshot.task.status === "idle" ? (
          <Field label="任务">暂无任务</Field>
        ) : (
          <TaskSummary task={snapshot.task} />
        )}
      </DialogControlsSection>
      {snapshot.task.log.length > 0 ? (
        <DialogControlsSection>
          <DialogControlsSectionHeader>任务日志</DialogControlsSectionHeader>
          <TaskLog task={snapshot.task} />
        </DialogControlsSection>
      ) : null}
    </DialogBody>
  );
}

function AboutPage({ snapshot }: { snapshot: Snapshot }) {
  const valueStyle = { color: "var(--gpSystemLightestGrey)", fontFamily: "monospace" };
  const moduleRevision = snapshot.module.source_revision ?? snapshot.module.desired_source_revision;
  return (
    <DialogBody>
      <DialogControlsSection>
        <DialogControlsSectionHeader>版本</DialogControlsSectionHeader>
        <Field label="SteamOS 插件"><span style={valueStyle}>{PLUGIN_VERSION}</span></Field>
        <Field label="Runtime"><span style={valueStyle}>{snapshot.integration.runtime.version ?? "未运行"}</span></Field>
        <Field label="内核模块源码"><span style={valueStyle}>{shortRevision(moduleRevision)}</span></Field>
      </DialogControlsSection>
      <DialogControlsSection>
        <DialogControlsSectionHeader>源代码</DialogControlsSectionHeader>
        <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
          {SOURCE_REPOSITORIES.map(([label, url]) => (
            <DialogButton key={url} onClick={() => Navigation.NavigateToExternalWeb(url)} style={{ minWidth: "240px" }}>
              <ActionContent icon={<FaGithub aria-hidden="true" />} label={label} />
            </DialogButton>
          ))}
        </Focusable>
      </DialogControlsSection>
    </DialogBody>
  );
}

export function FullPage() {
  const state = useSnapshot();
  if (!state.snapshot) {
    return (
      <DialogBody>
        <SteamSpinner background="transparent" /> 正在读取状态…
        {state.requestError ? <Notice message={state.requestError} /> : null}
      </DialogBody>
    );
  }

  const busy = state.pending || state.snapshot.task.status === "running";
  return (
    <SidebarNavigation
      pages={[
        {
          content: <AudioHapticsPage busy={busy} control={state.control} requestError={state.requestError} snapshot={state.snapshot} />,
          icon: <FaVolumeUp />,
          route: FULL_PAGE_AUDIO_ROUTE,
          title: "音频与触觉",
        },
        {
          content: (
            <ModulePage
              busy={busy}
              invoke={state.invoke}
              requestError={state.requestError}
              snapshot={state.snapshot}
            />
          ),
          icon: <FaMicrochip />,
          route: FULL_PAGE_MODULE_ROUTE,
          title: "模块",
        },
        {
          content: <TaskPage snapshot={state.snapshot} />,
          icon: <FaListAlt />,
          route: FULL_PAGE_TASK_ROUTE,
          title: "任务日志",
        },
        {
          content: <AboutPage snapshot={state.snapshot} />,
          icon: <FaInfoCircle />,
          route: FULL_PAGE_ABOUT_ROUTE,
          title: "关于",
        },
      ]}
      showTitle
      title="DS5Bridge 高级功能"
    />
  );
}
