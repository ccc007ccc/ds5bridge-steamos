import { describe, expect, it, vi } from "vitest";

vi.mock("@decky/ui", () => ({
  ConfirmModal: () => null,
  showModal: () => ({ Close: () => undefined }),
}));

import { primaryAction } from "../../src/moduleActions";
import type { ModuleSnapshot } from "../../src/types";

const loaded: ModuleSnapshot = {
  state: "loaded",
  installed: true,
  loaded: true,
  source_revision: "a".repeat(40),
};

describe("module actions", () => {
  it("distinguishes an optional rebuild from a source update", () => {
    expect(primaryAction(loaded)?.label).toBe("重新构建并更新");
    expect(primaryAction({ ...loaded, update_available: true })?.label)
      .toBe("构建并更新模块");
  });
});
