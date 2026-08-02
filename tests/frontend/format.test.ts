import { describe, expect, it } from "vitest";

import { formatElapsed, stageLabel, taskElapsedEnd, taskPercent } from "../../src/format";
import type { TaskSnapshot } from "../../src/types";

function task(overrides: Partial<TaskSnapshot>): TaskSnapshot {
  return {
    schema: 1,
    id: "task",
    kind: "build_install",
    status: "running",
    stage: "compile_first",
    stage_index: 8,
    stage_total: 16,
    started_at: "2026-08-01T00:00:00Z",
    updated_at: "2026-08-01T00:00:00Z",
    bytes_done: null,
    bytes_total: null,
    message: "编译",
    error_code: null,
    log: [],
    ...overrides,
  };
}

describe("task presentation", () => {
  it("uses only completed real stages for progress", () => {
    expect(taskPercent(task({}))).toBe(44);
    expect(taskPercent(task({ status: "succeeded" }))).toBe(100);
  });

  it("keeps stable Chinese labels for backend stages", () => {
    expect(stageLabel("download_headers")).toBe("获取当前内核 headers");
    expect(stageLabel("verify_payload")).toBe("校验插件捆绑的内核源码");
  });

  it("formats elapsed time without estimating completion", () => {
    expect(formatElapsed("2026-08-01T00:00:00Z", Date.parse("2026-08-01T00:01:05Z")))
      .toBe("1 分 5 秒");
  });

  it("stops elapsed time at the terminal task update", () => {
    const finished = task({
      status: "succeeded",
      updated_at: "2026-08-01T00:01:05Z",
    });
    expect(taskElapsedEnd(finished, Date.parse("2026-08-01T02:00:00Z")))
      .toBe(Date.parse("2026-08-01T00:01:05Z"));
    expect(taskElapsedEnd(task({}), Date.parse("2026-08-01T02:00:00Z")))
      .toBe(Date.parse("2026-08-01T02:00:00Z"));
  });
});
