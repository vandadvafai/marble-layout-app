// Explicit slab-dimension source for Step-2 seam planning (stabilization
// requirement: Step 2 must SHOW and USE a known median slab size, and
// never silently consume stale uploaded or bundled sample inventory).
//
// Pure logic so the label/warning can be unit-tested and reused.

export type SlabSizeSourceKind =
  | "manual"          // operator typed width × height
  | "excel_median"    // median of the uploaded / env inventory
  | "demo_sample"     // bundled sample dimensions (no real inventory)
  | "unknown";        // no dimensions available yet

export interface SlabSizeSource {
  kind: SlabSizeSourceKind;
  widthMm: number | null;
  heightMm: number | null;
  /** e.g. "Excel median from export.xlsx: 3100 × 1980 mm, 15 rows". */
  label: string;
  /** True when the size is NOT from the operator's real slabs, so the UI
   *  should warn that seams are planned on placeholder dimensions. */
  isPlaceholder: boolean;
}

function dims(w: number | null, h: number | null): string {
  if (w == null || h == null) return "unknown size";
  return `${Math.round(w)} × ${Math.round(h)} mm`;
}

export function describeSlabSizeSource(args: {
  workingSlabMm: { width: number; height: number } | null;
  /** From the layout response: 'uploaded_inventory' | 'demo'. */
  layoutSource: string | null | undefined;
  /** From the last regenerate: how the CURRENT tile was chosen. */
  tileBasis: "explicit_override" | "inventory_median" | null | undefined;
  excelName: string | null | undefined;
  rowCount: number | null | undefined;
}): SlabSizeSource {
  const { workingSlabMm, layoutSource, tileBasis, excelName, rowCount } = args;
  const w = workingSlabMm?.width ?? null;
  const h = workingSlabMm?.height ?? null;

  if (w == null || h == null) {
    return {
      kind: "unknown", widthMm: null, heightMm: null,
      label: "No slab size chosen yet.",
      isPlaceholder: true,
    };
  }

  // An explicit manual override wins regardless of layout source.
  if (tileBasis === "explicit_override") {
    return {
      kind: "manual", widthMm: w, heightMm: h,
      label: `Manual: ${dims(w, h)}`,
      isPlaceholder: false,
    };
  }

  if (layoutSource === "uploaded_inventory") {
    const rows = rowCount != null ? `, ${rowCount} rows` : "";
    const from = excelName ? ` from ${excelName}` : "";
    return {
      kind: "excel_median", widthMm: w, heightMm: h,
      label: `Excel median${from}: ${dims(w, h)}${rows}`,
      isPlaceholder: false,
    };
  }

  // Anything else is the bundled sample — placeholder dimensions.
  return {
    kind: "demo_sample", widthMm: w, heightMm: h,
    label: `Demo sample dimensions: ${dims(w, h)}`,
    isPlaceholder: true,
  };
}
