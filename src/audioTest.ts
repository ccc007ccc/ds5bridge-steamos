import type { RuntimeAudioStatus } from "./types";

export type AudioTestMode = RuntimeAudioStatus["test_mode"];
export type ActiveAudioTestMode = Exclude<AudioTestMode, "off">;
export type AudioTestRequestMode = ActiveAudioTestMode | "stop";

export function nextAudioTestMode(
  current: AudioTestMode,
  requested: ActiveAudioTestMode,
): AudioTestRequestMode {
  return current === requested ? "stop" : requested;
}

export function audioTestButtonLabel(
  current: AudioTestMode,
  requested: ActiveAudioTestMode,
): string {
  if (current === requested) return "停止播放";
  return requested === "speaker" ? "播放提示音" : "播放震动";
}

export function audioTestNeedsStop(mode: AudioTestMode): boolean {
  return mode !== "off";
}
