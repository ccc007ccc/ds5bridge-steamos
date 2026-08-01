import { ConfirmModal, showModal } from "@decky/ui";
import type { ReactElement } from "react";
import { FaDownload, FaSyncAlt } from "react-icons/fa";

import type { ModuleSnapshot } from "./types";

export interface PrimaryAction {
  label: string;
  route: "start_local_build";
  icon: ReactElement;
}

export function primaryAction(module: ModuleSnapshot): PrimaryAction | null {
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
        label: module.update_available ? "构建并更新模块" : "重新构建模块",
        route: "start_local_build",
        icon: <FaSyncAlt aria-hidden="true" />,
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

export function ActionContent({
  icon,
  label,
  danger = false,
}: {
  icon: ReactElement;
  label: string;
  danger?: boolean;
}) {
  return (
    <div
      style={{
        alignItems: "center",
        color: danger ? "#ff9aa2" : undefined,
        display: "flex",
        gap: "8px",
        justifyContent: "center",
        width: "100%",
      }}
    >
      {icon}
      <span>{label}</span>
    </div>
  );
}

export function confirmDelete(): Promise<boolean> {
  return new Promise((resolve) => {
    let modal: ReturnType<typeof showModal> | undefined;
    const close = (value: boolean) => {
      resolve(value);
      modal?.Close();
    };
    modal = showModal(
      <ConfirmModal
        strTitle="删除模块文件"
        strDescription="将先停止 runtime 与 BlueZ hook、卸载受管模块，再删除所有已构建 bundle。编译环境缓存会保留，之后可直接重新构建。"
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
