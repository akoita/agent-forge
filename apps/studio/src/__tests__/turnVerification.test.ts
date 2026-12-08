import { describe, expect, it } from "vitest";
import { turnVerification } from "../utils/verification";

const check = (passed: boolean) => ({
  verification: { command: "pytest -q", passed, exitCode: passed ? 0 : 1, reason: "" },
});

describe("turnVerification (#453)", () => {
  it("is unchecked when the turn ran no check, even if it ended normally", () => {
    expect(turnVerification({ verification: null }, null, "end_turn").status).toBe("unchecked");
    expect(turnVerification(null, null, "end_turn").status).toBe("unchecked");
  });

  it("passes or fails only from the turn's own check", () => {
    expect(turnVerification(check(true), null, "end_turn")).toEqual({ status: "passed", detail: "pytest -q passed" });
    expect(turnVerification(check(false), null, "end_turn")).toEqual({ status: "failed", detail: "pytest -q failed" });
  });

  it("fails on a run error or a turn that did not end normally", () => {
    expect(turnVerification(check(true), "Rate limited", "end_turn")).toEqual({ status: "failed", detail: "Rate limited" });
    expect(turnVerification(null, null, "cancelled")).toEqual({ status: "failed", detail: "Turn ended (cancelled)" });
  });
});
