// Staleness detection: decide whether a persisted/generated layout is
// still compatible with the currently-active standardized inventory.
//
// The rule (spec Parts 1-3): a cached layout must NEVER silently drive
// assignment when it was generated from a different working slab than
// the uploaded standardized usable median. We compare a persisted
// inventory fingerprint (and layout source) against the current one.

export interface PersistedLayoutMeta {
  /** 'uploaded_inventory' | 'demo' | 'manual' | 'legacy' */
  layoutSource?: string;
  /** Fingerprint of the inventory the layout was generated from. */
  inventoryFingerprint?: string;
  /** Working slab the layout was generated at, mm. */
  workingSlabMm?: { width: number; height: number };
}

export interface CurrentInventory {
  /** Fingerprint of the active standardized inventory ('' when none). */
  fingerprint: string;
  medianWidthMm: number | null;
  medianHeightMm: number | null;
  /** True when there is a real inventory (valid_count > 0). */
  hasInventory: boolean;
}

export type StalenessReason =
  | "fingerprint_mismatch"
  | "demo_layout_with_real_inventory"
  | "no_persisted_fingerprint"
  | null;

export interface StalenessResult {
  stale: boolean;
  reason: StalenessReason;
  oldWorkingSlabMm: { width: number; height: number } | null;
  newMedianMm: { width: number; height: number } | null;
}

export function evaluateLayoutStaleness(
  meta: PersistedLayoutMeta | null,
  inv: CurrentInventory,
): StalenessResult {
  const newMedian =
    inv.hasInventory && inv.medianWidthMm && inv.medianHeightMm
      ? { width: inv.medianWidthMm, height: inv.medianHeightMm }
      : null;
  const old = meta?.workingSlabMm ?? null;

  // No real inventory yet → nothing to be stale against.
  if (!inv.hasInventory) {
    return { stale: false, reason: null, oldWorkingSlabMm: old, newMedianMm: null };
  }
  // No persisted layout metadata at all → nothing to compare (fresh).
  if (!meta) {
    return { stale: false, reason: null, oldWorkingSlabMm: null, newMedianMm: newMedian };
  }
  // A user who explicitly chose "Keep existing" (manual) is never
  // re-flagged, whatever the fingerprints say.
  const source = meta.layoutSource;
  if (source === "manual") {
    return { stale: false, reason: null, oldWorkingSlabMm: old, newMedianMm: newMedian };
  }
  if (source && source !== "uploaded_inventory") {
    // demo / legacy layout while a real inventory exists → stale.
    return {
      stale: true,
      reason: "demo_layout_with_real_inventory",
      oldWorkingSlabMm: old,
      newMedianMm: newMedian,
    };
  }
  // Inventory changed since the layout was generated.
  if (
    meta.inventoryFingerprint && inv.fingerprint &&
    meta.inventoryFingerprint !== inv.fingerprint
  ) {
    return {
      stale: true,
      reason: "fingerprint_mismatch",
      oldWorkingSlabMm: old,
      newMedianMm: newMedian,
    };
  }
  // A real inventory exists but the layout carries no fingerprint → we
  // can't confirm compatibility, so require regenerate/override.
  if (!meta.inventoryFingerprint && source !== "manual") {
    return {
      stale: true,
      reason: "no_persisted_fingerprint",
      oldWorkingSlabMm: old,
      newMedianMm: newMedian,
    };
  }
  return { stale: false, reason: null, oldWorkingSlabMm: old, newMedianMm: newMedian };
}

export function stalenessMessage(r: StalenessResult): string {
  const fmt = (d: { width: number; height: number } | null) =>
    d ? `${Math.round(d.width / 10)} × ${Math.round(d.height / 10)} cm` : "—";
  return (
    `Inventory changed. This layout was generated using a different ` +
    `working slab size.\n\nCurrent layout: ${fmt(r.oldWorkingSlabMm)}\n` +
    `Uploaded usable median: ${fmt(r.newMedianMm)}\n\n` +
    `Regenerate the layout to match the uploaded slabs before assignment.`
  );
}
