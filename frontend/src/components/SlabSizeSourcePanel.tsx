// Step-2 "Slab size for seam planning" card. Makes the working-slab
// dimension source explicit and lets the operator override it, so seams
// are never planned on stale/secret dimensions. Three sources:
//   * Excel median (from the uploaded / env inventory)
//   * Manual (typed width × height)
//   * Demo sample (bundled placeholder — clearly flagged)

import { useState } from "react";

import PanelCard from "./ui/PanelCard";
import StatusPill from "./ui/StatusPill";
import { describeSlabSizeSource } from "../lib/slabSizeSource";
import type { InventoryStats } from "../lib/types";

interface Props {
  workingSlabMm: { width: number; height: number } | null;
  layoutSource: string | null | undefined;
  tileBasis: "explicit_override" | "inventory_median" | null | undefined;
  excelName: string | null;
  /** Median stats of the uploaded inventory, when one is active. */
  inventoryStats: InventoryStats | null;
  hasUploadedInventory: boolean;
  busy: boolean;
  /** Regenerate seams at an explicit tile (manual override). */
  onApplyManual: (w: number, h: number) => Promise<void>;
  /** Regenerate seams at the uploaded inventory's median. */
  onUseExcelMedian: () => Promise<void>;
}

export default function SlabSizeSourcePanel({
  workingSlabMm, layoutSource, tileBasis, excelName,
  inventoryStats, hasUploadedInventory, busy,
  onApplyManual, onUseExcelMedian,
}: Props) {
  const source = describeSlabSizeSource({
    workingSlabMm,
    layoutSource,
    tileBasis,
    excelName,
    rowCount: inventoryStats?.slab_count ?? null,
  });

  const [manualW, setManualW] = useState<string>(
    workingSlabMm ? String(Math.round(workingSlabMm.width)) : "",
  );
  const [manualH, setManualH] = useState<string>(
    workingSlabMm ? String(Math.round(workingSlabMm.height)) : "",
  );
  const [localError, setLocalError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);

  const applyManual = async () => {
    const w = Number(manualW);
    const h = Number(manualH);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) {
      setLocalError("Enter a positive width and height in millimetres.");
      return;
    }
    setLocalError(null);
    setWorking(true);
    try {
      await onApplyManual(w, h);
    } catch (e) {
      setLocalError((e as Error).message);
    } finally {
      setWorking(false);
    }
  };

  const useMedian = async () => {
    setLocalError(null);
    setWorking(true);
    try {
      await onUseExcelMedian();
    } catch (e) {
      setLocalError((e as Error).message);
    } finally {
      setWorking(false);
    }
  };

  const disabled = busy || working;

  return (
    <PanelCard
      title="Slab size for seam planning"
      headerAction={
        <StatusPill tone={source.isPlaceholder ? "amber" : "green"}>
          {source.kind === "manual" ? "manual"
            : source.kind === "excel_median" ? "Excel median"
            : source.kind === "demo_sample" ? "sample"
            : "not set"}
        </StatusPill>
      }
    >
      <div className="slab-size-source">
        <div className="slab-size-source-current">{source.label}</div>

        {source.isPlaceholder && (
          <p className="slab-size-source-warning">
            {source.kind === "demo_sample"
              ? "Seams are planned on demo sample dimensions. Upload your "
                + "Excel inventory in Step 3, or set the real slab size "
                + "below, so the layout matches your slabs."
              : "No slab dimensions are available yet — set them below "
                + "before finalizing the layout."}
          </p>
        )}

        <div className="slab-size-source-controls">
          {hasUploadedInventory && inventoryStats && (
            <button
              type="button"
              className="slab-size-source-btn"
              disabled={disabled}
              onClick={useMedian}
              title={
                `Use the uploaded inventory median `
                + `(${Math.round(inventoryStats.median_width_mm)} × `
                + `${Math.round(inventoryStats.median_height_mm)} mm)`
              }
            >
              Use Excel median
              {" "}
              ({Math.round(inventoryStats.median_width_mm)} ×{" "}
              {Math.round(inventoryStats.median_height_mm)} mm)
            </button>
          )}

          <div className="slab-size-source-manual">
            <label>
              W
              <input
                type="number"
                min={1}
                value={manualW}
                disabled={disabled}
                onChange={(e) => setManualW(e.target.value)}
              />
            </label>
            <span aria-hidden="true">×</span>
            <label>
              H
              <input
                type="number"
                min={1}
                value={manualH}
                disabled={disabled}
                onChange={(e) => setManualH(e.target.value)}
              />
            </label>
            <span className="slab-size-source-unit">mm</span>
            <button
              type="button"
              className="slab-size-source-btn"
              disabled={disabled}
              onClick={applyManual}
            >
              Apply manual size
            </button>
          </div>
        </div>

        {localError && (
          <div className="slab-size-source-error" role="alert">
            {localError}
          </div>
        )}
      </div>
    </PanelCard>
  );
}
