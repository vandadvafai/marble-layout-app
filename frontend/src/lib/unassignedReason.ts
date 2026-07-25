// Structured, non-generic explanation of WHY a floor piece is
// unassigned (spec Parts 3-4). Pure logic so it is unit-testable and
// reused by the Properties panel, the blocker, and the Pieces Summary.
//
// Never weakens fit rules — it only *explains* the matcher/assignment
// result already computed by the backend + finalAssign.

import type { PieceMatchResult } from "./types";

export interface SlabDims {
  slab_id: string;
  width_mm: number;
  height_mm: number;
}

export type UnassignedReasonKind =
  | "no_compatible_slab"
  | "compatible_slabs_used"
  | "insufficient_inventory"
  | "manual_assignment_required";

export interface UnassignedReason {
  kind: UnassignedReasonKind;
  message: string;
  pieceWidthMm: number;
  pieceHeightMm: number;
  // no_compatible_slab
  largestSlab?: SlabDims;
  normalFailure?: string;
  rotatedFailure?: string;
  // compatible_slabs_used / manual_assignment_required
  compatibleSlabIds?: string[];
  usedBy?: { slab_id: string; piece_id: string }[];
  swapCandidates?: string[];
  // insufficient_inventory
  pieceCount?: number;
  assignableSlabCount?: number;
  additionalSlabsRequired?: number;
}

export function computeUnassignedReason(args: {
  match: PieceMatchResult;
  allMatches: PieceMatchResult[];
  /** piece_id → slab_id (null/absent = unassigned). */
  assignments: Record<string, string | null>;
  slabs: SlabDims[];
}): UnassignedReason {
  const { match, allMatches, assignments, slabs } = args;
  const pw = match.required_width_mm;
  const ph = match.required_height_mm;
  const base = { pieceWidthMm: pw, pieceHeightMm: ph };

  const usedSlabIds = new Set(
    Object.values(assignments).filter((s): s is string => !!s),
  );

  // 1. No geometrically compatible slab exists at all.
  if (match.status === "no_match" || match.candidates.length === 0) {
    const largest = slabs.length
      ? slabs.reduce((a, b) =>
          b.width_mm * b.height_mm > a.width_mm * a.height_mm ? b : a)
      : { slab_id: "—", width_mm: 0, height_mm: 0 };
    const normalFailure =
      pw > largest.width_mm ? `${pw} > ${largest.width_mm} (width)`
      : ph > largest.height_mm ? `${ph} > ${largest.height_mm} (height)`
      : "fits";
    const rotatedFailure =
      ph > largest.width_mm ? `${ph} > ${largest.width_mm} (width, rotated)`
      : pw > largest.height_mm ? `${pw} > ${largest.height_mm} (height, rotated)`
      : "fits";
    return {
      kind: "no_compatible_slab",
      message: "No available slab is large enough for this piece.",
      ...base,
      largestSlab: largest,
      normalFailure,
      rotatedFailure,
    };
  }

  // Candidates exist. Any of them still free?
  const candidateIds = match.candidates.map((c) => c.slab_id);
  const freeCompatible = candidateIds.filter((id) => !usedSlabIds.has(id));
  if (freeCompatible.length > 0) {
    return {
      kind: "manual_assignment_required",
      message:
        "A compatible slab is available — the auto-assigner didn't pick it. "
        + "Assign it manually.",
      ...base,
      compatibleSlabIds: candidateIds,
      swapCandidates: freeCompatible,
    };
  }

  // All compatible slabs are used. Insufficient total inventory, or a
  // swap could free one?
  const assignableSlabCount = slabs.length;
  const pieceCount = allMatches.length;
  const usedBy: { slab_id: string; piece_id: string }[] = [];
  for (const id of candidateIds) {
    const holder = Object.entries(assignments).find(([, s]) => s === id)?.[0];
    if (holder) usedBy.push({ slab_id: id, piece_id: holder });
  }
  if (pieceCount > assignableSlabCount) {
    return {
      kind: "insufficient_inventory",
      message:
        "The current inventory does not contain enough usable slabs for all pieces.",
      ...base,
      pieceCount,
      assignableSlabCount,
      additionalSlabsRequired: pieceCount - assignableSlabCount,
    };
  }
  return {
    kind: "compatible_slabs_used",
    message:
      "This piece fits compatible slabs, but all of them are already assigned.",
    ...base,
    compatibleSlabIds: candidateIds,
    usedBy,
    swapCandidates: [],
  };
}

export interface SufficiencyReport {
  totalFloorAreaM2: number;
  totalUsableSlabAreaM2: number;
  assignedFloorAreaM2: number;
  remainingUnassignedAreaM2: number;
  minAdditionalUsableAreaM2: number;
  estimatedAdditionalSlabs: number;
  /** Whether the shortfall is raw capacity vs specific piece sizes. */
  limitedBy: "total_capacity" | "piece_dimensions" | "none";
}

export function computeInventorySufficiency(args: {
  pieces: { piece_id: string; area_m2: number }[];
  assignments: Record<string, string | null>;
  slabs: SlabDims[];
  /** Piece ids the matcher found NO compatible slab for. */
  noMatchPieceIds: Set<string>;
}): SufficiencyReport {
  const { pieces, assignments, slabs, noMatchPieceIds } = args;
  const totalFloor = pieces.reduce((s, p) => s + p.area_m2, 0);
  const assigned = pieces
    .filter((p) => !!assignments[p.piece_id])
    .reduce((s, p) => s + p.area_m2, 0);
  const usableSlabArea = slabs.reduce(
    (s, sl) => s + (sl.width_mm * sl.height_mm) / 1_000_000, 0);
  const remaining = Math.max(0, totalFloor - assigned);
  // Estimate: average usable slab area covers the remaining area.
  const avgSlab = slabs.length ? usableSlabArea / slabs.length : 0;
  const estSlabs = avgSlab > 0 ? Math.ceil(remaining / avgSlab) : 0;
  const limitedBy: SufficiencyReport["limitedBy"] =
    remaining <= 0 ? "none"
    : noMatchPieceIds.size > 0 ? "piece_dimensions"
    : "total_capacity";
  return {
    totalFloorAreaM2: round3(totalFloor),
    totalUsableSlabAreaM2: round3(usableSlabArea),
    assignedFloorAreaM2: round3(assigned),
    remainingUnassignedAreaM2: round3(remaining),
    minAdditionalUsableAreaM2: round3(remaining),
    estimatedAdditionalSlabs: estSlabs,
    limitedBy,
  };
}

function round3(n: number): number {
  return Math.round(n * 1000) / 1000;
}
