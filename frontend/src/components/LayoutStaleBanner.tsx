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
}

function cm(d: { width: number; height: number } | null): string {
  return d
    ? `${Math.round(d.width / 10)} × ${Math.round(d.height / 10)} cm`
    : "—";
}

export default function LayoutStaleBanner({
  result, onRegenerate, onKeep, busy,
}: Props) {
  return (
    <div className="layout-stale-banner" role="alert">
      <div className="layout-stale-head">
        <strong>Inventory changed.</strong> This layout was generated using
        a different working slab size.
      </div>
      <div className="layout-stale-dims">
        <span>Current layout: <strong>{cm(result.oldWorkingSlabMm)}</strong></span>
        <span>
          Uploaded usable median: <strong>{cm(result.newMedianMm)}</strong>
        </span>
      </div>
      <div className="layout-stale-note">
        Regenerate the layout to match the uploaded slabs before assignment.
      </div>
      <div className="layout-stale-actions">
        <button
          type="button"
          className="layout-stale-primary"
          onClick={onRegenerate}
          disabled={busy}
        >
          {busy ? "Regenerating…" : "Regenerate layout"}
        </button>
        <button
          type="button"
          className="layout-stale-secondary"
          onClick={onKeep}
          disabled={busy}
          title="Advanced: keep the existing pieces. Some may not fit — fit validation is unchanged."
        >
          Keep existing layout
        </button>
      </div>
    </div>
  );
}
