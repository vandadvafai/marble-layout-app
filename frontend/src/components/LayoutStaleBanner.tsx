// Blocking banner shown before Step 4 when the current layout was
// generated against a different working slab than the active uploaded
// inventory (spec Part 2). The designer must Regenerate (recommended)
// or explicitly Keep (advanced) before proceeding to assignment.

import type { StalenessResult } from "../lib/layoutStaleness";

interface Props {
  result: StalenessResult;
  onRegenerate: () => void;
  onKeep: () => void;
  busy?: boolean;
  /** 'demo_generated' floors may resize; every other source has an
   *  immutable boundary — the wording must reflect that. */
  geometrySource?: string;
}

function cm(d: { width: number; height: number } | null): string {
  return d
    ? `${Math.round(d.width / 10)} × ${Math.round(d.height / 10)} cm`
    : "—";
}

export default function LayoutStaleBanner({
  result, onRegenerate, onKeep, busy, geometrySource,
}: Props) {
  const isDemoGenerated = geometrySource === "demo_generated";
  // For real / fixed floors regeneration ONLY rebuilds seams + pieces
  // inside the unchanged boundary — never resizes the floor (Part 8).
  const note = isDemoGenerated
    ? "Regenerate the demo layout to match the uploaded slabs before assignment."
    : "The original floor boundary and dimensions will remain unchanged. "
      + "Regeneration will only recalculate seams and piece sizes using the "
      + "new usable slab inventory.";
  const regenLabel = isDemoGenerated ? "Regenerate demo layout" : "Regenerate pieces";
  const keepLabel = isDemoGenerated ? "Keep existing layout" : "Keep existing pieces";
  return (
    <div className="layout-stale-banner" role="alert">
      <div className="layout-stale-head">
        <strong>Inventory changed.</strong> The current piece layout was
        generated for a different slab inventory.
      </div>
      <div className="layout-stale-dims">
        <span>Current pieces sized for: <strong>{cm(result.oldWorkingSlabMm)}</strong></span>
        <span>
          Uploaded usable median: <strong>{cm(result.newMedianMm)}</strong>
        </span>
      </div>
      <div className="layout-stale-note">{note}</div>
      <div className="layout-stale-actions">
        <button
          type="button"
          className="layout-stale-primary"
          onClick={onRegenerate}
          disabled={busy}
        >
          {busy ? "Regenerating…" : regenLabel}
        </button>
        <button
          type="button"
          className="layout-stale-secondary"
          onClick={onKeep}
          disabled={busy}
          title="Advanced: keep the existing pieces. Some may not fit — fit validation is unchanged."
        >
          {keepLabel}
        </button>
      </div>
    </div>
  );
}
