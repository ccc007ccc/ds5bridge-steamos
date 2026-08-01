import {
  DialogBody,
  DialogButton,
  DialogControlsSection,
  DialogControlsSectionHeader,
  Field,
  Focusable,
  SidebarNavigation,
  SteamSpinner,
} from "@decky/ui";
import { FaGamepad, FaListAlt, FaMicrochip, FaMicrophone, FaTrash, FaVolumeUp } from "react-icons/fa";

import { moduleStateLabel, shortRevision } from "./format";
import { ActionContent, confirmDelete, primaryAction } from "./moduleActions";
import { TaskLog, TaskSummary } from "./taskView";
import { AudioPage, ControllerPage, MicrophonePage } from "./runtimePages";
import type { Snapshot } from "./types";
import { useSnapshot } from "./useSnapshot";

export const FULL_PAGE_ROUTE = "/ds5bridge";
export const FULL_PAGE_CONTROLLER_ROUTE = `${FULL_PAGE_ROUTE}/controller`;
const FULL_PAGE_AUDIO_ROUTE = `${FULL_PAGE_ROUTE}/audio`;
const FULL_PAGE_MICROPHONE_ROUTE = `${FULL_PAGE_ROUTE}/microphone`;
export const FULL_PAGE_MODULE_ROUTE = `${FULL_PAGE_ROUTE}/modules`;
const FULL_PAGE_TASK_ROUTE = `${FULL_PAGE_ROUTE}/tasks`;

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
        <Field label="开发阶段"><span style={valueStyle}>Stage 7</span></Field>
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
          content: <ControllerPage busy={busy} control={state.control} requestError={state.requestError} snapshot={state.snapshot} />,
          icon: <FaGamepad />,
          route: FULL_PAGE_CONTROLLER_ROUTE,
          title: "手柄",
        },
        {
          content: <AudioPage busy={busy} control={state.control} requestError={state.requestError} snapshot={state.snapshot} />,
          icon: <FaVolumeUp />,
          route: FULL_PAGE_AUDIO_ROUTE,
          title: "音频",
        },
        {
          content: <MicrophonePage busy={busy} control={state.control} requestError={state.requestError} snapshot={state.snapshot} />,
          icon: <FaMicrophone />,
          route: FULL_PAGE_MICROPHONE_ROUTE,
          title: "麦克风",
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
      ]}
      showTitle
      title="DS5Bridge 高级功能"
    />
  );
}
