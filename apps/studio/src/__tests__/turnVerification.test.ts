import { describe, expect, it } from "vitest";
import { turnVerification } from "../utils/verification";

const check = (passed: boolean) => ({
  verification: { command: "pytest -q", passed, exitCode: passed ? 0 : 1, reason: "" },
});

describe("turnVerification (#453)", () => {
  it("is unchecked when the turn changed files and ran no check, even if it ended normally", () => {
    const files = [{ path: "a.py", added: 1, removed: 0, edits: 1 }];
    expect(turnVerification({ verification: null, files }, null, "end_turn").status).toBe("unchecked");
  });

  it("says nothing about a turn that changed no file: an answer needs no check", () => {
    expect(turnVerification({ verification: null, files: [] }, null, "end_turn").status).toBe("idle");
    expect(turnVerification(null, null, "end_turn").status).toBe("idle");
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
