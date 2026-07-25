// Actionable error surface (stabilization requirement #4). Turns an
// opaque "Load failed" into: what failed (endpoint + HTTP status +
// backend detail) and the current data context (active inventory
// source/path, usable slab count, calibration counts) so an operator or
// developer can see WHY without opening the network tab.

import { ApiError } from "../lib/api";
import type { CalibrationRecordsResponse, InventoryInfo } from "../lib/types";

interface Props {
  /** The thrown error (ApiError preferred; any Error/string tolerated). */
  error: unknown;
  /** Optional data context captured at the time of failure. */
  inventoryInfo?: InventoryInfo | null;
  calibration?: CalibrationRecordsResponse | null;
  /** Short human lead-in, e.g. "Couldn't load the plan.". */
  headline?: string;
  /** Extra hint line under the headline. */
  hint?: React.ReactNode;
}

function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  if (typeof error === "string") return error;
  return String(error);
}

export default function ApiErrorDetails({
  error, inventoryInfo, calibration, headline, hint,
}: Props) {
  const api = error instanceof ApiError ? error : null;
  const rows: { label: string; value: string }[] = [];
  if (api) {
    rows.push({ label: "Endpoint", value: `${api.method} ${api.endpoint}` });
    rows.push({
      label: "HTTP status",
      value: `${api.status} ${api.statusText}`.trim(),
    });
    if (api.detail) rows.push({ label: "Backend detail", value: api.detail });
  }
  if (inventoryInfo) {
    rows.push({
      label: "Active inventory",
      value: `${inventoryInfo.source_label}`
        + (inventoryInfo.source_path ? ` (${inventoryInfo.source_path})` : ""),
    });
    rows.push({
      label: "Usable slabs",
      value: String(inventoryInfo.valid_count),
    });
  }
  if (calibration) {
    const c = calibration.counts;
    rows.push({
      label: "Calibration",
      value: calibration.active
        ? `${c.approved} approved · ${c.needs_review} review · `
          + `${c.missing_photo} missing · ${c.rejected} rejected`
        : "no active upload",
    });
  }

  return (
    <div className="error" role="alert">
      <strong>{headline ?? "API error."}</strong>{" "}
      {errorMessage(error)}
      {hint && <p className="error-hint">{hint}</p>}
      {rows.length > 0 && (
        <details className="error-details">
          <summary>Developer details</summary>
          <dl className="error-details-list">
            {rows.map((r) => (
              <div className="error-details-row" key={r.label}>
                <dt>{r.label}</dt>
                <dd>{r.value}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}
