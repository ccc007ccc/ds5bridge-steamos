export type TaskStatus = "idle" | "running" | "succeeded" | "failed" | "interrupted";

export interface TaskLogLine {
  at: string;
  stage: string | null;
  message: string;
}

export interface TaskSnapshot {
  schema: 1;
  id: string | null;
  kind: string | null;
  status: TaskStatus;
  stage: string | null;
  stage_index: number;
  stage_total: number;
  started_at: string | null;
  updated_at: string;
  bytes_done: number | null;
  bytes_total: number | null;
  message: string;
  error_code: string | null;
  log: TaskLogLine[];
}

export interface PlatformSnapshot {
  supported: true;
  architecture: string;
  kernel_release: string;
  kernel_package: string;
  kernel_version: string;
}

export interface BackendError {
  code: string;
  message: string;
  detail: string | null;
}

export interface ModuleSnapshot {
  state: "missing" | "kernel_mismatch" | "ready" | "loaded" | "error" | "unavailable";
  installed: boolean | null;
  loaded: boolean;
  source_revision: string | null;
  desired_source_revision?: string;
  update_available?: boolean;
  kernel_release?: string;
  implementation_stage?: number;
  error?: BackendError;
}

export interface Snapshot {
  schema: 1;
  platform: PlatformSnapshot | null;
  module: ModuleSnapshot;
  task: TaskSnapshot;
  channel: "stage7-development";
  error: BackendError | null;
}
