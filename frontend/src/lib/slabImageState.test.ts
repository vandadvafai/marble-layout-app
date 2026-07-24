import { describe, it, expect } from "vitest";
import { resolveSlabImageState, slabImageCopy } from "./slabImageState";

describe("resolveSlabImageState", () => {
  it("shows photo when the candidate has a resolvable image path", () => {
    expect(
      resolveSlabImageState({ hasImagePath: true, calibration: null }),
    ).toBe("photo_available");
  });

  it("is loading while calibration info is in flight", () => {
    expect(
      resolveSlabImageState({ hasImagePath: false, calibration: null }),
    ).toBe("loading");
  });

  it("distinguishes a genuinely photo-less slab", () => {
    expect(
      resolveSlabImageState({
        hasImagePath: false,
        calibration: { available: false, reason: "missing_photo" },
      }),
    ).toBe("no_photo_uploaded");
  });

  it("flags an unresolved path when a calibrated image DOES exist", () => {
    // Backend says the approved calibrated image is available, but the
    // matcher candidate carried no resolvable path -> stale/broken path,
    // NOT a missing source photo.
    expect(
      resolveSlabImageState({
        hasImagePath: false,
        calibration: { available: true },
      }),
    ).toBe("path_unresolved");
  });

  it("reports calibrated-unavailable for rejected / no-record cases", () => {
    for (const reason of ["rejected", "needs_review", "no_calibration_record", "no_active_upload"]) {
      expect(
        resolveSlabImageState({
          hasImagePath: false,
          calibration: { available: false, reason },
        }),
      ).toBe("calibrated_unavailable");
    }
  });

  it("never says 'uploaded without a photo' for a resolvable-path failure", () => {
    const copy = slabImageCopy(
      resolveSlabImageState({ hasImagePath: false, calibration: { available: true } }),
    );
    expect(copy.title).toBe("Image path could not be resolved");
    expect(copy.title.toLowerCase()).not.toContain("without a photo");
  });
});
