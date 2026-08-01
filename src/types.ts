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

export type RuntimeControllerState = "no_controller" | "available" | "bridged" | "blocked";

export interface RuntimeInputStatus {
  poll_mode: "250" | "500" | "realtime";
  poll_mode_choices: Array<"250" | "500" | "realtime">;
}

export interface RuntimeControllerStatus {
  rumble_intensity_adjustment: number;
  haptics_intensity_adjustment: number;
  trigger_intensity_adjustment: number;
  intensity_adjustment_min: number;
  intensity_adjustment_max: number;
  intensity_adjustment_step: number;
  idle_disconnect_minutes: number;
  idle_disconnect_min_minutes: number;
  idle_disconnect_max_minutes: number;
  idle_disconnect_step_minutes: number;
}

export interface RuntimeAudioTrimStatus {
  speaker_mb: number;
  speaker_left_mb: number;
  speaker_right_mb: number;
  haptics_left_mb: number;
  haptics_right_mb: number;
  microphone_mb: number;
  min_mb: number;
  max_mb: number;
  step_mb: number;
}

export interface RuntimeAudioStatus {
  output_route: "auto" | "builtin" | "headset" | "off";
  output_route_choices: Array<"auto" | "builtin" | "headset" | "off">;
  haptics: boolean;
  mic: boolean;
  microphone_source: "auto" | "builtin" | "headset" | "off";
  microphone_source_choices: Array<"auto" | "builtin" | "headset" | "off">;
  speaker_hardware_gain: number;
  speaker_hardware_gain_max: number;
  buffer_len: number;
  buffer_len_min: number;
  buffer_len_max: number;
  interval_us: number;
  interval_us_min: number;
  interval_us_max: number;
  trim: RuntimeAudioTrimStatus;
}

export interface RuntimeStatus {
  state: RuntimeControllerState;
  hidraw?: string;
  real_mac?: string;
  virtual_mac?: string;
  reason?: string;
  uptime_ms?: number;
  input: RuntimeInputStatus;
  controller: RuntimeControllerStatus;
  audio: RuntimeAudioStatus;
}

export interface RuntimeTelemetry {
  rate_hz: number;
  link: "good" | "fair" | "poor" | "unknown";
  stalls_per_second: number;
  gap_p50_ns: number | null;
  gap_p99_ns: number | null;
  gap_max_ns: number;
  bridge_p50_ns: number | null;
  bridge_p99_ns: number | null;
  bridge_max_ns: number;
  reports: number;
  mic_frames: number;
  output_reports: number;
  errors: number;
  speaker_frames: number;
  mic_decoded: number;
  audio_errors: number;
  mic_level: number;
}

export interface RuntimeProcessSnapshot {
  state: "running" | "stopped";
  version: string | null;
  protocol_version: number;
  pid: number | null;
  status: RuntimeStatus | null;
  telemetry: RuntimeTelemetry | null;
  error: BackendError | null;
  log: string[];
}

export interface IntegrationSnapshot {
  desired_enabled: boolean;
  state: "disabled" | "starting" | "running" | "stopping" | "error" | "unavailable";
  hook_configured: boolean;
  runtime: RuntimeProcessSnapshot;
  legacy_detected: boolean;
  error: BackendError | null;
}

export interface Snapshot {
  schema: 1;
  platform: PlatformSnapshot | null;
  module: ModuleSnapshot;
  integration: IntegrationSnapshot;
  task: TaskSnapshot;
  channel: "stage7-development";
  error: BackendError | null;
}
