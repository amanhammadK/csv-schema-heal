import { describe, it, expect } from "vitest";

describe("agent", () => {
  it("module exports are accessible", async () => {
    const mod = await import("../src/core.js");
    expect(mod).toBeDefined();
  });
});
