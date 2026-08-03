import type { ModuleSnapshot, TaskSnapshot } from "./types";

const STAGES: Record<string, string> = {
  preflight: "检查 SteamOS 与当前内核",
  pause_runtime: "暂停当前运行环境",
  verify_payload: "校验插件捆绑的内核源码",
  download_builder: "准备编译环境",
  verify_builder: "校验编译环境",
  load_builder: "载入 rootless Podman 环境",
  download_headers: "获取当前内核 headers",
  extract_source: "展开固定内核源码",
  compile_first: "第一次离线编译",
  compile_second: "第二次离线编译",
  compare_outputs: "比较两次构建结果",
  validate_bundle: "校验模块与 manifest",
  store_bundle: "保存已验证模块",
  unload_previous: "卸载上一版本模块",
  load_new_modules: "加载新模块",
  commit_state: "提交活动模块状态",
  unload_after_build: "保持模块关闭",
  unload_modules: "卸载受管模块",
  delete_bundles: "删除模块文件",
  cleanup: "清理临时工作区",
  resume_runtime: "恢复运行环境",
  migrate_legacy: "迁移旧版运行环境",
  load_modules: "加载内核模块",
  install_policies: "准备音频系统策略",
  enable_hook: "启用 BlueZ hook",
  restart_bluetooth: "重启蓝牙服务",
  start_runtime: "启动 runtime",
  verify_runtime: "核对 runtime 状态",
  verify_audio: "核对音频路由",
  stop_runtime: "停止 runtime",
  disable_hook: "关闭 BlueZ hook",
  stop_bridge: "停止 DS5Bridge",
};

export function stageLabel(stage: string | null): string {
  if (!stage) return "等待任务";
  return STAGES[stage] ?? stage;
}

export function formatBytes(value: number | null): string {
  if (value === null || !Number.isFinite(value) || value < 0) return "—";
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
  return `${(value / 1024 / 1024).toFixed(1)} MiB`;
}

export function formatElapsed(startedAt: string | null, now = Date.now()): string {
  if (!startedAt) return "—";
  const started = Date.parse(startedAt);
  if (!Number.isFinite(started)) return "—";
  const total = Math.max(0, Math.floor((now - started) / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return minutes > 0 ? `${minutes} 分 ${seconds} 秒` : `${seconds} 秒`;
}

export function taskPercent(task: TaskSnapshot): number {
  if (task.status === "succeeded") return 100;
  if (task.stage_total <= 0) return 0;
  const completed = Math.max(0, task.stage_index - 1);
  return Math.min(100, Math.round((completed / task.stage_total) * 100));
}

export function taskElapsedEnd(task: TaskSnapshot, now = Date.now()): number {
  if (task.status === "running") return now;
  const updated = Date.parse(task.updated_at);
  return Number.isFinite(updated) ? updated : now;
}

export function moduleStateLabel(module: ModuleSnapshot): string {
  const update = module.update_available ? "；有新版源码" : "";
  switch (module.state) {
    case "missing":
      return "尚未构建";
    case "kernel_mismatch":
      return "需要为当前内核重新构建";
    case "ready":
      return `已构建，尚未加载${update}`;
    case "loaded":
      return `已加载${update}`;
    case "error":
      return "状态异常";
    default:
      return "后端不可用";
  }
}

export function shortRevision(value: string | null | undefined): string {
  return value ? value.slice(0, 12) : "—";
}
