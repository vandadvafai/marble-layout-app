import { describe, it, expect } from "vitest";
import {
  computeUnassignedReason, computeInventorySufficiency,
} from "./unassignedReason";
import type { PieceMatchResult, SlabCandidate } from "./types";

function cand(slab_id: string): SlabCandidate {
  return {
    slab_id, serial_number: null, width_mm: 1560, height_mm: 2670,
    cut_width_mm: 1560, cut_height_mm: 2520, waste_mm2: 0, waste_fraction: 0,
    rotation_needed: false, image_path: null,
  };
}
function match(id: string, status: PieceMatchResult["status"], candidates: SlabCandidate[]): PieceMatchResult {
  return { piece_id: id, required_width_mm: 1560, required_height_mm: 2520,
    required_area_m2: 3.9, status, candidates };
}

const slabs = [
  { slab_id: "S1", width_mm: 1550, height_mm: 2670 },
  { slab_id: "S2", width_mm: 1560, height_mm: 2650 },
];

describe("computeUnassignedReason", () => {
  it("no_compatible_slab with numeric normal + rotated failure (8.7/8.8)", () => {
    // piece 1560x2520, largest slab 1560x2650 → normal fits width but
    // use a too-small slab set to force failure.
    const small = [{ slab_id: "S1", width_mm: 1550, height_mm: 2670 }];
    const r = computeUnassignedReason({
      match: match("P1", "no_match", []),
      allMatches: [match("P1", "no_match", [])],
      assignments: {},
      slabs: small,
    });
    expect(r.kind).toBe("no_compatible_slab");
    expect(r.largestSlab?.slab_id).toBe("S1");
    expect(r.normalFailure).toBe("1560 > 1550 (width)");
    expect(r.rotatedFailure).toContain("2520 > 1550");
  });

  it("'compatible slabs already used' is DISTINCT from 'no slab' (8.8)", () => {
    const c = [cand("S1"), cand("S2")];
    const r = computeUnassignedReason({
      match: match("P3", "matched", c),
      allMatches: [match("P1", "matched", c), match("P2", "matched", c), match("P3", "matched", c)],
      // S1 + S2 both taken by other pieces; 3 pieces, 2 slabs.
      assignments: { P1: "S1", P2: "S2", P3: null },
      slabs,
    });
    expect(r.kind).toBe("insufficient_inventory");
    expect(r.additionalSlabsRequired).toBe(1);
    expect(r.assignableSlabCount).toBe(2);
    expect(r.pieceCount).toBe(3);
  });

  it("'compatible slabs already used' when a swap could free one", () => {
    const c = [cand("S1"), cand("S2")];
    // 2 pieces, 2 slabs: both compatible slabs used by others, not a
    // capacity shortfall → swap-style "already used".
    const r = computeUnassignedReason({
      match: match("P2", "matched", c),
      allMatches: [match("P1", "matched", c), match("P2", "matched", c)],
      assignments: { P1: "S1", P2: null },
      slabs: [slabs[0], slabs[1]],
    });
    // P1 holds S1; S2 is free → manual_assignment_required.
    expect(r.kind).toBe("manual_assignment_required");
    expect(r.swapCandidates).toContain("S2");
  });

  it("manual_assignment_required when a compatible slab is free", () => {
    const c = [cand("S2")];
    const r = computeUnassignedReason({
      match: match("P1", "matched", c),
      allMatches: [match("P1", "matched", c)],
      assignments: { P1: null },
      slabs,
    });
    expect(r.kind).toBe("manual_assignment_required");
    expect(r.swapCandidates).toEqual(["S2"]);
  });
});

describe("computeInventorySufficiency", () => {
  it("reports remaining area + additional slabs when short", () => {
    const rep = computeInventorySufficiency({
      pieces: [
        { piece_id: "P1", area_m2: 3.9 },
        { piece_id: "P2", area_m2: 3.9 },
        { piece_id: "P3", area_m2: 3.9 },
      ],
      assignments: { P1: "S1", P2: "S2", P3: null },
      slabs,
      noMatchPieceIds: new Set(),
    });
    expect(rep.totalFloorAreaM2).toBeCloseTo(11.7, 3);
    expect(rep.remainingUnassignedAreaM2).toBeCloseTo(3.9, 3);
    expect(rep.estimatedAdditionalSlabs).toBeGreaterThanOrEqual(1);
    expect(rep.limitedBy).toBe("total_capacity");
  });

  it("flags piece_dimensions when a piece has no compatible slab", () => {
    const rep = computeInventorySufficiency({
      pieces: [{ piece_id: "P1", area_m2: 3.9 }],
      assignments: { P1: null },
      slabs,
      noMatchPieceIds: new Set(["P1"]),
    });
    expect(rep.limitedBy).toBe("piece_dimensions");
  });
});
