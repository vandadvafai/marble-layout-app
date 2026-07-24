import { describe, it, expect } from "vitest";
import { evaluateLayoutStaleness } from "./layoutStaleness";

const inv = {
  fingerprint: "abc123",
  medianWidthMm: 1560,
  medianHeightMm: 2520,
  hasInventory: true,
};

describe("evaluateLayoutStaleness", () => {
  it("is not stale when the fingerprints match", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "uploaded_inventory", inventoryFingerprint: "abc123",
        workingSlabMm: { width: 1560, height: 2520 } },
      inv,
    );
    expect(r.stale).toBe(false);
  });

  it("marks stale when the inventory fingerprint changed (Part 8.3)", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "uploaded_inventory", inventoryFingerprint: "OLD",
        workingSlabMm: { width: 1590, height: 2200 } },
      inv,
    );
    expect(r.stale).toBe(true);
    expect(r.reason).toBe("fingerprint_mismatch");
    expect(r.newMedianMm).toEqual({ width: 1560, height: 2520 });
  });

  it("never lets a demo layout stand with a real inventory (Part 8.4)", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "demo", inventoryFingerprint: "",
        workingSlabMm: { width: 1590, height: 2200 } },
      inv,
    );
    expect(r.stale).toBe(true);
    expect(r.reason).toBe("demo_layout_with_real_inventory");
  });

  it("treats a fingerprint-less layout as stale under a real inventory", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "uploaded_inventory", workingSlabMm: { width: 1560, height: 2520 } },
      inv,
    );
    expect(r.stale).toBe(true);
    expect(r.reason).toBe("no_persisted_fingerprint");
  });

  it("respects an explicit manual override (Part 8.6)", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "manual", inventoryFingerprint: "whatever",
        workingSlabMm: { width: 9999, height: 9999 } },
      inv,
    );
    expect(r.stale).toBe(false);
  });

  it("is not stale when there is no inventory yet", () => {
    const r = evaluateLayoutStaleness(
      { layoutSource: "demo", workingSlabMm: { width: 1590, height: 2200 } },
      { fingerprint: "", medianWidthMm: null, medianHeightMm: null, hasInventory: false },
    );
    expect(r.stale).toBe(false);
  });
});
