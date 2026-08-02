import { describe, expect, it } from "vitest";

import {
  audioTestButtonLabel,
  audioTestNeedsStop,
  nextAudioTestMode,
} from "../../src/audioTest";

describe("audio test controls", () => {
  it("starts, switches and stops exactly one path", () => {
    expect(nextAudioTestMode("off", "speaker")).toBe("speaker");
    expect(nextAudioTestMode("speaker", "haptics")).toBe("haptics");
    expect(nextAudioTestMode("haptics", "haptics")).toBe("stop");
  });

  it("uses the active button as the stop command", () => {
    expect(audioTestButtonLabel("off", "speaker")).toBe("播放提示音");
    expect(audioTestButtonLabel("speaker", "speaker")).toBe("停止播放");
    expect(audioTestButtonLabel("speaker", "haptics")).toBe("播放震动");
  });

  it("stops only when leaving with a test active", () => {
    expect(audioTestNeedsStop("off")).toBe(false);
    expect(audioTestNeedsStop("speaker")).toBe(true);
    expect(audioTestNeedsStop("haptics")).toBe(true);
  });
});
