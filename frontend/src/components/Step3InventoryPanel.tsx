// Step 3 — "Upload Slab Data" panel (V1 redesign).
//
// Designer flow:
//   1. Pick the Excel inventory file
//   2. Pick the slab photos
//   3. Click "Upload & parse"
//   4. Review the Inventory Summary card the backend returns
//   5. Continue to Step 4
//
// Working-slab regeneration lives on Step 1 now — Step 3 stays
// focused on the upload + parse experience. Filesystem paths and
// other operator-grade detail are tucked behind a collapsible
// "Developer details" disclosure so the main surface stays clean.

import { useRef, useState } from "react";

import CalibrationPanel from "./CalibrationPanel";
import CalibrationReviewModal from "./CalibrationReviewModal";
import ApiErrorDetails from "./ApiErrorDetails";
import PanelCard from "./ui/PanelCard";
import StatusPill from "./ui/StatusPill";
import {
  clearUploadedInventory, fetchInventoryInfo,
  uploadInventoryWithProgress,
} from "../lib/api";
import type { UploadProgress } from "../lib/api";
import type {
  CalibrationRecord, CalibrationRecordsResponse, InventoryInfo,
  InventoryPreviewRow, InventoryUploadSummary,
} from "../lib/types";
import { calibrationCounts, inventorySummaryDisplay } from "../lib/workflow";


// Staged status text for the upload. The upload byte-transfer is the
// only stage we can measure live; the server-side parse → match →
// calibrate → write runs in one request, so we describe it as a single
// "processing" phase (with the concrete sub-steps listed) once the bytes
// have landed.
function uploadStageLabel(p: UploadProgress, photoCount: number): string {
  switch (p.stage) {
    case "uploading":
      return p.uploadPercent != null
        ? `Uploading files… ${p.uploadPercent}%`
        : "Uploading files…";
    case "processing":
      return photoCount > 0
        ? "Processing on server — parsing Excel, matching photos, "
          + "calibrating slabs, writing inventory…"
        : "Processing on server — parsing Excel, writing inventory…";
    case "done":
      return "Done.";
    case "failed":
      return "Failed.";
  }
}

function progressBarPercent(p: UploadProgress): number {
  if (p.stage === "uploading") return Math.min(90, p.uploadPercent ?? 0);
  if (p.stage === "processing") return 95;
  if (p.stage === "done") return 100;
  return 100;
}

interface Props {
  info: InventoryInfo | null;
  infoError: string | null;
  /** Set by App after a successful upload so the rest of the app
   *  refreshes (matcher, Step-4 chip) without a full reload. */
  onInfoChange: (info: InventoryInfo | null) => void;
  uploadSummary: InventoryUploadSummary | null;
  uploadExcelName: string | null;
  uploadImageCount: number;
  onUploadResult: (
    summary: InventoryUploadSummary | null,
    excelName: string | null,
    imageCount: number,
  ) => void;
  /** Calibration records for the active upload (M4). ``null`` /
   *  ``active: false`` covers both "nothing uploaded yet" and
   *  "the active inventory is a demo/env-override source". */
  calibration: CalibrationRecordsResponse | null;
  onCalibrationChange: (updated: CalibrationRecordsResponse) => void;
  onContinue: () => void;
  canContinue: boolean;
}

export default function Step3InventoryPanel({
  info, infoError, onInfoChange,
  uploadSummary, uploadExcelName, uploadImageCount, onUploadResult,
  calibration, onCalibrationChange,
  onContinue, canContinue,
}: Props) {
  const xlsxRef = useRef<HTMLInputElement>(null);
  const imagesRef = useRef<HTMLInputElement>(null);

  const [excelFile, setExcelFile] = useState<File | null>(null);
  const [imageFiles, setImageFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadErrorObj, setUploadErrorObj] = useState<unknown>(null);
  const [uploadProgress, setUploadProgress] = useState<UploadProgress | null>(null);
  const [devOpen, setDevOpen] = useState(false);
  const [reviewingSlab, setReviewingSlab] = useState<CalibrationRecord | null>(null);

  const applyRecordsUpdate = (records: CalibrationRecord[]) => {
    if (!calibration) return;
    onCalibrationChange({
      ...calibration, records, counts: calibrationCounts(records),
    });
  };

  // True once the operator has parsed the CURRENTLY-selected batch, so
  // the summary / calibration on screen belong to it. A summary present
  // while this is false is a restored / prior-session upload.
  const [uploadedThisSession, setUploadedThisSession] = useState(false);

  // Picking a new Excel/photo batch invalidates any summary or
  // calibration still on screen from a previous upload or a restored
  // session — until this new batch is actually parsed, Step 3 must show
  // only "selected files · ready to upload", never stale validated rows.
  const onSelectNewBatch = () => {
    if (uploadSummary || (calibration && calibration.active)) {
      onUploadResult(null, null, 0);
      onCalibrationChange({
        active: false, records: [],
        counts: { approved: 0, needs_review: 0, missing_photo: 0, rejected: 0 },
      });
    }
    setUploadedThisSession(false);
  };

  const summary = uploadSummary;
  const excelName = uploadExcelName;
  const imageCount = uploadImageCount;

  // M5: the calibration workflow can change a slab's status
  // (approve / reject / manual corners / replace image) without a
  // new Excel upload. ``inventorySummaryDisplay`` reads the LIVE
  // calibration records in that case — not the frozen `/upload`
  // response snapshot in ``summary`` — so this card can never
  // contradict the Calibration panel or the Step-4 gate right
  // beneath it.
  const {
    validSlabs: displayValidSlabs,
    invalidSlabs: displayInvalidSlabs,
    slabsWithoutPhotos: displaySlabsWithoutPhotos,
  } = inventorySummaryDisplay(calibration, summary);

  const onSubmit = async () => {
    if (!excelFile) {
      setUploadError("Pick an Excel file first.");
      return;
    }
    setUploadError(null);
    setUploadErrorObj(null);
    setUploading(true);
    setUploadProgress({ stage: "uploading", uploadPercent: 0 });
    try {
      const res = await uploadInventoryWithProgress(
        excelFile, imageFiles, setUploadProgress,
      );
      onUploadResult(res.summary, res.excel_filename, res.image_count);
      const fresh = await fetchInventoryInfo();
      onInfoChange(fresh);
      setUploadedThisSession(true);
      setUploadProgress({ stage: "done" });
    } catch (e) {
      setUploadError((e as Error).message);
      setUploadErrorObj(e);
      setUploadProgress({ stage: "failed" });
    } finally {
      setUploading(false);
    }
  };

  const onClearUpload = async () => {
    setUploading(true);
    try {
      await clearUploadedInventory();
      onUploadResult(null, null, 0);
      setExcelFile(null);
      setImageFiles([]);
      const fresh = await fetchInventoryInfo();
      onInfoChange(fresh);
    } catch (e) {
      setUploadError((e as Error).message);
    } finally {
      setUploading(false);
    }
  };

  // M4: ``canContinue`` (App's ``gates[4].reached``) is already the
  // single, live-updating source of truth for "is Step 4 unlocked" —
  // it's driven by ``isInventoryReady``, which reads the CURRENT
  // calibration counts. A second local check against
  // ``uploadSummary.valid_slabs`` used to duplicate this, but that
  // value is a snapshot from the last `/upload` response and never
  // refreshes after an approve/reject/replace-image action, so it
  // could silently disagree with (and override) the correct gate.
  const continueEnabled = canContinue;

  return (
    <div className="step3 step3-v1">
      <header className="step3-header">
        <h2 className="step3-title">Step 3 · Upload slab data</h2>
        <p className="step3-caption">
          Pick your Excel inventory and the slab photos. We match
          photos to rows by filename suffix and produce a clean
          inventory you can assign in Step 4.
        </p>
      </header>

      <div className="step3-grid">
        <PanelCard
          title="Slab inventory (Excel)"
          icon={<UploadGlyph kind="sheet" />}
          headerAction={excelFile
            ? <StatusPill tone="green">selected</StatusPill>
            : <StatusPill tone="grey">required</StatusPill>}
        >
          <div className="step3-upload-body">
            <input
              ref={xlsxRef}
              type="file"
              accept=".xlsx,.xls"
              className="step3-hidden-input"
              onChange={(e) => {
                const f = e.target.files?.[0] ?? null;
                setExcelFile(f);
                if (f) onSelectNewBatch();
              }}
            />
            <button
              type="button"
              className="step3-choose-btn"
              onClick={() => xlsxRef.current?.click()}
              disabled={uploading}
            >
              <UploadGlyph kind="sheet" />
              <span>
                {excelFile ? "Choose a different file" : "Choose Excel file"}
              </span>
            </button>
            {excelFile ? (
              <div className="step3-file-line">
                <span className="step3-file-name" title={excelFile.name}>
                  {excelFile.name}
                </span>
                <span className="step3-file-size">
                  {(excelFile.size / 1024).toFixed(0)} KB
                </span>
              </div>
            ) : (
              <p className="step3-hint">
                <strong>.xlsx</strong> or <strong>.xls</strong> · one slab
                per row with width, height, and an ID column.
              </p>
            )}
          </div>
        </PanelCard>

        <PanelCard
          title="Slab photos"
          icon={<UploadGlyph kind="image" />}
          headerAction={imageFiles.length > 0
            ? <StatusPill tone="green">
                {imageFiles.length}{" "}selected
              </StatusPill>
            : <StatusPill tone="grey">optional</StatusPill>}
        >
          <div className="step3-upload-body">
            <input
              ref={imagesRef}
              type="file"
              accept="image/*"
              multiple
              className="step3-hidden-input"
              onChange={(e) => {
                const fs = Array.from(e.target.files ?? []);
                setImageFiles(fs);
                if (fs.length) onSelectNewBatch();
              }}
            />
            <button
              type="button"
              className="step3-choose-btn"
              onClick={() => imagesRef.current?.click()}
              disabled={uploading}
            >
              <UploadGlyph kind="image" />
              <span>
                {imageFiles.length > 0
                  ? "Choose different photos"
                  : "Choose slab photos"}
              </span>
            </button>
            {imageFiles.length > 0 ? (
              <div className="step3-file-line">
                <span className="step3-file-name">
                  {imageFiles.length}{" "}image
                  {imageFiles.length === 1 ? "" : "s"} ready to upload
                </span>
              </div>
            ) : (
              <p className="step3-hint">
                Filenames should end with the slab id or serial so we
                can match each photo to its row.
              </p>
            )}
          </div>
        </PanelCard>
      </div>

      <div className="step3-parse-bar">
        <div className="step3-parse-info">
          <strong>Ready when you are.</strong> Upload runs the parse +
          photo-match pipeline and produces the inventory you'll
          assign in Step 4.
        </div>
        <div className="step3-parse-actions">
          {summary && (
            <button
              type="button"
              className="step3-secondary-btn"
              onClick={onClearUpload}
              disabled={uploading}
              title="Discard the uploaded inventory"
            >
              Remove upload
            </button>
          )}
          <button
            type="button"
            className="step3-primary-btn"
            onClick={onSubmit}
            disabled={uploading || !excelFile}
          >
            {uploading ? "Working…" : "Upload & parse"}
          </button>
        </div>
      </div>

      {uploading && uploadProgress && (
        <div className="step3-progress" aria-live="polite">
          <div className="step3-progress-label">
            {uploadStageLabel(uploadProgress, imageFiles.length)}
          </div>
          <div className="step3-progress-track">
            <div
              className="step3-progress-bar"
              style={{ width: `${progressBarPercent(uploadProgress)}%` }}
            />
          </div>
        </div>
      )}

      {uploadError && (
        <ApiErrorDetails
          error={uploadErrorObj ?? uploadError}
          inventoryInfo={info}
          calibration={calibration}
          headline="Upload failed."
        />
      )}

      {summary && (
        <PanelCard
          title="Inventory summary"
          icon={<DocGlyph />}
          headerAction={
            !uploadedThisSession
              ? <StatusPill tone="amber">restored upload</StatusPill>
              : displayValidSlabs > 0
                ? <StatusPill tone="green">validated</StatusPill>
                : <StatusPill tone="red">no valid slabs</StatusPill>
          }
        >
          {!uploadedThisSession && (
            <p className="step3-restored-note">
              Showing a previously uploaded batch restored from this
              session. Choose a new Excel file or photos above to replace it.
            </p>
          )}
          <div className="step3-summary">
            {excelName && (
              <div className="step3-summary-source">
                <span className="step3-summary-source-label">Excel</span>
                <span
                  className="step3-summary-source-name"
                  title={excelName}
                >
                  {excelName}
                </span>
              </div>
            )}
            <div className="step3-summary-stats">
              <SummaryStat
                label="Slabs detected"
                value={displayValidSlabs}
                tone={displayValidSlabs > 0 ? "green" : "red"}
              />
              <SummaryStat
                label="Invalid rows"
                value={displayInvalidSlabs}
                tone={displayInvalidSlabs > 0 ? "amber" : "grey"}
              />
              <SummaryStat
                label="Photos uploaded"
                value={imageCount}
                tone="blue"
              />
              <SummaryStat
                label="Photos matched"
                value={summary.linked_photos}
                tone={
                  imageCount === 0
                    ? "grey"
                    : summary.linked_photos === imageCount
                      ? "green" : "amber"
                }
              />
            </div>

            {(summary.unmatched_photos.length > 0
              || displaySlabsWithoutPhotos.length > 0) && (
              <div className="step3-issue-list">
                {summary.unmatched_photos.length > 0 && (
                  <div className="step3-issue">
                    <StatusPill tone="amber">
                      {summary.unmatched_photos.length}{" "}unmatched
                    </StatusPill>
                    <span className="step3-issue-text">
                      photo{summary.unmatched_photos.length === 1 ? "" : "s"}
                      {" "}couldn't be linked to a row
                      {summary.unmatched_photos.length <= 3
                        && ` (${summary.unmatched_photos.join(", ")})`}.
                    </span>
                  </div>
                )}
                {displaySlabsWithoutPhotos.length > 0 && (
                  <div className="step3-issue">
                    <StatusPill tone="grey">
                      {displaySlabsWithoutPhotos.length}{" "}no photo
                    </StatusPill>
                    <span className="step3-issue-text">
                      slab{displaySlabsWithoutPhotos.length === 1 ? "" : "s"}
                      {" "}upload without an image — still assignable in Step 4.
                    </span>
                  </div>
                )}
              </div>
            )}

            {summary.preview.length > 0 && (
              <details className="step3-preview">
                <summary>
                  Preview · {summary.preview.length} of {summary.total_rows} rows
                </summary>
                <InventoryPreviewTable rows={summary.preview} />
              </details>
            )}
          </div>
        </PanelCard>
      )}

      {calibration && calibration.active && (
        <CalibrationPanel
          records={calibration.records}
          counts={calibration.counts}
          onRecordsChange={applyRecordsUpdate}
          onReview={(record) => setReviewingSlab(record)}
        />
      )}

      {reviewingSlab && (
        <CalibrationReviewModal
          record={reviewingSlab}
          onClose={() => setReviewingSlab(null)}
          onRecordChange={(updated) => {
            applyRecordsUpdate(
              (calibration?.records ?? []).map(
                (r) => (r.slab_id === updated.slab_id ? updated : r),
              ),
            );
            setReviewingSlab(updated);
          }}
        />
      )}

      <details
        className="step3-dev-details"
        open={devOpen}
        onToggle={(e) => setDevOpen((e.target as HTMLDetailsElement).open)}
      >
        <summary>Developer details</summary>
        <div className="step3-dev-body">
          {infoError && (
            <div className="step3-dev-row step3-dev-row-error">
              {infoError}
            </div>
          )}
          {info && (
            <>
              <div className="step3-dev-row">
                <span className="step3-dev-label">Active source</span>
                <span
                  className={
                    "inventory-source-chip "
                    + sourceClassFor(info.source_label)
                  }
                  title={info.source_description}
                >
                  {labelToChip(info.source_label)}
                </span>
              </div>
              <div className="step3-dev-row">
                <span className="step3-dev-label">Valid / skipped</span>
                <span>
                  {info.valid_count} / {info.skipped_count}
                </span>
              </div>
              <div className="step3-dev-row">
                <span className="step3-dev-label">File path</span>
                <code className="step3-dev-path">
                  {info.source_path ?? "(none — no inventory uploaded)"}
                </code>
              </div>
              {summary && (
                <div className="step3-dev-row">
                  <span className="step3-dev-label">Mapped columns</span>
                  <code className="step3-dev-mono">
                    {Object.entries(summary.mapped_columns)
                      .map(([k, v]) => `${k}=${v}`)
                      .join(" · ") || "—"}
                  </code>
                </div>
              )}
            </>
          )}
        </div>
      </details>

      <div className="step3-footer">
        <button
          type="button"
          className="step3-primary-btn step3-continue-btn"
          onClick={onContinue}
          disabled={!continueEnabled}
          title={
            continueEnabled
              ? "Continue to slab assignment"
              : "Upload at least one valid slab to continue"
          }
        >
          Continue to assignment →
        </button>
        {!continueEnabled && (
          <p className="step3-footer-hint">
            Upload at least one valid slab to unlock Step 4.
          </p>
        )}
      </div>
    </div>
  );
}


function SummaryStat({
  label, value, tone,
}: { label: string; value: number; tone: "green" | "amber" | "red" | "blue" | "grey" }) {
  return (
    <div className={`step3-stat step3-stat-${tone}`}>
      <span className="step3-stat-value">{value}</span>
      <span className="step3-stat-label">{label}</span>
    </div>
  );
}


function InventoryPreviewTable({ rows }: { rows: InventoryPreviewRow[] }) {
  return (
    <div className="step3-preview-wrap">
      <table className="step3-preview-table">
        <thead>
          <tr>
            <th>Slab</th>
            <th>Dimensions</th>
            <th>Photo</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => {
            const dims = r.width_cm && r.height_cm
              ? `${r.width_cm} × ${r.height_cm} cm`
              : "—";
            const invalid = !(r.width_mm && r.height_mm);
            return (
              <tr key={`prev-${i}`}>
                <td className="step3-preview-mono" title={r.slab_id ?? ""}>
                  {r.slab_id ?? r.serial_number ?? r.item_code ?? "(no id)"}
                </td>
                <td>{dims}</td>
                <td>
                  {r.image_found
                    ? <StatusPill tone="blue">photo</StatusPill>
                    : <StatusPill tone="grey">none</StatusPill>}
                </td>
                <td>
                  {invalid
                    ? <StatusPill tone="red">invalid</StatusPill>
                    : !r.image_found
                      ? <StatusPill tone="amber">no photo</StatusPill>
                      : <StatusPill tone="green">ok</StatusPill>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}


function sourceClassFor(label: string): string {
  return {
    uploaded: "inventory-source-uploaded",
    env_override: "inventory-source-env",
    empty: "inventory-source-empty",
  }[label] ?? "inventory-source-other";
}

function labelToChip(label: string): string {
  return {
    uploaded: "uploaded",
    env_override: "env override",
    empty: "not uploaded yet",
  }[label] ?? label;
}


function UploadGlyph({ kind }: { kind: "sheet" | "image" }) {
  if (kind === "sheet") {
    return (
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
        <rect
          x="3" y="2" width="10" height="12" rx="1.4"
          fill="none" stroke="currentColor" strokeWidth="1.4"
        />
        <line x1="5.5" y1="6" x2="10.5" y2="6"
          stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        <line x1="5.5" y1="9" x2="10.5" y2="9"
          stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        <line x1="5.5" y1="12" x2="9" y2="12"
          stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <rect
        x="2" y="3" width="12" height="10" rx="1.4"
        fill="none" stroke="currentColor" strokeWidth="1.4"
      />
      <circle cx="6" cy="7" r="1.2" fill="currentColor" />
      <path
        d="M2.6 13 L7 8.5 L10 11 L13.4 8 L13.4 13 Z"
        fill="currentColor" opacity="0.85"
      />
    </svg>
  );
}


function DocGlyph() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
      <path
        d="M3 2 H9.5 L13 5.5 V14 H3 Z"
        fill="none" stroke="currentColor" strokeWidth="1.4"
        strokeLinejoin="round"
      />
      <path d="M9.5 2 V5.5 H13"
        fill="none" stroke="currentColor" strokeWidth="1.4" />
      <line x1="5.5" y1="9" x2="10.5" y2="9"
        stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
      <line x1="5.5" y1="11.5" x2="10.5" y2="11.5"
        stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}
