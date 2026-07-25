// Thin fetch wrapper. The Vite dev server proxies /api/* to the
// FastAPI process on :8000 (see vite.config.ts), so we use relative
// URLs in both dev and prod — no hard-coded localhost references
// leaking into the bundle.

import { cutDimsForPiece } from "./pieceGeom";
import type {
  CalibrationRecord,
  CalibrationRecordsResponse,
  CalibrationStatus,
  DeleteCalibrationResponse,
  DemoIndexResponse,
  DemoLayoutResponse,
  InventoryCurrentResponse,
  InventoryInfo,
  InventoryMatchResponse,
  InventoryUploadResponse,
  Piece,
  Plan,
  Point,
  RegenerateLayoutResponse,
  ValidationResult,
} from "./types";

const BASE = "/api";

/** Structured API failure. Carries the endpoint, HTTP status and the
 *  backend's detail message so the UI can show something actionable
 *  instead of an opaque "Load failed". ``message`` stays human-readable
 *  so existing ``catch (e) => setError(e.message)`` sites keep working. */
export class ApiError extends Error {
  method: string;
  endpoint: string;
  status: number;
  statusText: string;
  detail: string;

  constructor(args: {
    method: string; endpoint: string;
    status: number; statusText: string; detail: string;
  }) {
    const suffix = args.detail ? ` — ${args.detail}` : "";
    super(
      `${args.method} ${args.endpoint} failed: `
      + `${args.status} ${args.statusText}${suffix}`,
    );
    this.name = "ApiError";
    this.method = args.method;
    this.endpoint = args.endpoint;
    this.status = args.status;
    this.statusText = args.statusText;
    this.detail = args.detail;
  }
}

/** Pull the backend detail out of an error response body. FastAPI wraps
 *  HTTPException messages as ``{"detail": "..."}``; fall back to raw text. */
async function readErrorDetail(res: Response): Promise<string> {
  const raw = await res.text().catch(() => "");
  if (!raw) return "";
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed.detail === "string") return parsed.detail;
    if (parsed && Array.isArray(parsed.detail)) {
      // Pydantic validation errors → join their messages.
      return parsed.detail
        .map((d: { msg?: string }) => d.msg)
        .filter(Boolean)
        .join("; ") || raw;
    }
  } catch {
    // Not JSON — return the raw text.
  }
  return raw;
}

async function fetchJson<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { method: "GET" });
  if (!res.ok) {
    throw new ApiError({
      method: "GET", endpoint: `${BASE}${path}`,
      status: res.status, statusText: res.statusText,
      detail: await readErrorDetail(res),
    });
  }
  return (await res.json()) as T;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new ApiError({
      method: "POST", endpoint: `${BASE}${path}`,
      status: res.status, statusText: res.statusText,
      detail: await readErrorDetail(res),
    });
  }
  return (await res.json()) as T;
}

export function listDemos(): Promise<DemoIndexResponse> {
  return fetchJson<DemoIndexResponse>("/demo-layouts");
}

export function fetchDemoLayout(demoId: string): Promise<DemoLayoutResponse> {
  return fetchJson<DemoLayoutResponse>(
    `/demo-layouts/${encodeURIComponent(demoId)}`,
  );
}

/**
 * Validate the editor's current piece set against the demo's
 * architectural plan. Returns the backend's serialised
 * RuleReport — see ``serializers.serialize_rule_report_for_editor``.
 *
 * The backend only needs the pieces; the target geometry and the
 * plan are pinned by ``demoId``. We strip the canvas-only fields
 * (``is_full_tile``, ``intersects_hole``) before sending so the
 * request body stays close to the wire schema.
 */
export function postValidateLayout(
  demoId: string, pieces: Piece[], plan?: Plan,
): Promise<ValidationResult> {
  const body: Record<string, unknown> = {
    pieces: pieces.map((p) => ({
      piece_id: p.piece_id,
      zone_id: p.zone_id,
      nominal_x_mm: p.nominal_x_mm,
      nominal_y_mm: p.nominal_y_mm,
      nominal_width_mm: p.nominal_width_mm,
      nominal_height_mm: p.nominal_height_mm,
      polygon: p.polygon,
      notes: p.notes,
    })),
  };
  if (plan) {
    // Strip empty-string fields the backend would treat as
    // overrides — keep the request body close to the wire schema.
    body.plan = {
      target_id: plan.target_id,
      spaces: plan.spaces,
      doorways: plan.doorways,
      columns: plan.columns,
      guide_lines: plan.guide_lines,
    };
  }
  return postJson<ValidationResult>(
    `/demo-layouts/${encodeURIComponent(demoId)}/validate`,
    body,
  );
}

/**
 * Ask the backend which inventory slabs can cover each piece in the
 * editor's current state. Read-only — no slab is reserved, the same
 * slab may match multiple pieces. The future assignment layer will
 * tighten this into one-slab-per-piece with global optimisation.
 *
 * The request only sends the nominal dimensions; the matcher
 * doesn't consume polygons (geometric clipping doesn't change what
 * size slab the piece needs).
 */
/**
 * Fetch the resolved inventory source (path, source label, valid /
 * skipped counts). The panel calls this on boot so designers can see
 * which inventory is active BEFORE running a match.
 */
export function fetchInventoryInfo(): Promise<InventoryInfo> {
  return fetchJson<InventoryInfo>("/inventory/info");
}

/**
 * Upload an Excel + (optional) slab photos. The server runs the
 * existing slab-intake pipeline (Excel parse → photo suffix match →
 * clean_slabs.json) and returns the same summary the Step-3 panel
 * renders. After this resolves, /api/inventory/info reports
 * ``source_label === "uploaded"`` and the matcher uses the uploaded
 * inventory transparently.
 */
/** Upload stages surfaced to the Step-3 panel. ``uploading`` reports the
 *  real byte-transfer percent; ``processing`` covers the server-side
 *  parse → match → calibrate → write that we can't stream mid-flight. */
export type UploadStage =
  | "uploading" | "processing" | "done" | "failed";

export interface UploadProgress {
  stage: UploadStage;
  /** 0-100 during ``uploading``; undefined otherwise. */
  uploadPercent?: number;
}

function parseUploadErrorDetail(raw: string): string {
  if (!raw) return "";
  try {
    const body = JSON.parse(raw);
    const d = body?.detail;
    if (d && typeof d === "object" && typeof d.message === "string") {
      return d.message;
    }
    if (typeof d === "string") return d;
  } catch {
    // not JSON
  }
  return raw;
}

/**
 * Upload Excel + photos with real progress reporting via XHR (fetch()
 * can't report request-upload progress). Reports the byte-transfer
 * percent while the multipart body streams, flips to ``processing``
 * once the server has the bytes, and throws a structured ``ApiError``
 * on failure. Robust for larger photo batches — a slow 15-photo upload
 * shows a moving bar instead of a frozen "Uploading…".
 */
export function uploadInventoryWithProgress(
  excelFile: File, imageFiles: File[],
  onProgress?: (p: UploadProgress) => void,
): Promise<InventoryUploadResponse> {
  const endpoint = `${BASE}/inventory/upload`;
  const form = new FormData();
  form.append("excel", excelFile, excelFile.name);
  for (const f of imageFiles) form.append("images", f, f.name);

  return new Promise<InventoryUploadResponse>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", endpoint);
    xhr.responseType = "text";

    xhr.upload.onprogress = (e) => {
      if (!onProgress) return;
      const pct = e.lengthComputable
        ? Math.round((e.loaded / e.total) * 100)
        : undefined;
      onProgress({ stage: "uploading", uploadPercent: pct });
    };
    // Bytes are all sent → the server is now parsing / calibrating.
    xhr.upload.onload = () => onProgress?.({ stage: "processing" });

    xhr.onerror = () => {
      onProgress?.({ stage: "failed" });
      reject(new ApiError({
        method: "POST", endpoint, status: 0,
        statusText: "Network error",
        detail:
          "The upload couldn't reach the server. Check that the backend "
          + "is running and reachable through the dev proxy.",
      }));
    };
    xhr.ontimeout = () => {
      onProgress?.({ stage: "failed" });
      reject(new ApiError({
        method: "POST", endpoint, status: 0, statusText: "Timeout",
        detail: "The upload timed out before the server responded.",
      }));
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.({ stage: "done" });
        try {
          resolve(JSON.parse(xhr.responseText) as InventoryUploadResponse);
        } catch {
          reject(new ApiError({
            method: "POST", endpoint, status: xhr.status,
            statusText: xhr.statusText,
            detail: "Server returned a response that wasn't valid JSON.",
          }));
        }
        return;
      }
      onProgress?.({ stage: "failed" });
      reject(new ApiError({
        method: "POST", endpoint, status: xhr.status,
        statusText: xhr.statusText,
        detail: parseUploadErrorDetail(xhr.responseText),
      }));
    };
    xhr.send(form);
  });
}

/** Back-compat wrapper (no progress) kept for existing call sites. */
export async function uploadInventory(
  excelFile: File, imageFiles: File[],
): Promise<InventoryUploadResponse> {
  return uploadInventoryWithProgress(excelFile, imageFiles);
}

/** Read the active uploaded inventory (if any). Used on boot so the
 *  Step-3 panel can restore its state after a refresh while the
 *  server is still up. */
export function fetchCurrentInventory(): Promise<InventoryCurrentResponse> {
  return fetchJson<InventoryCurrentResponse>("/inventory/current");
}

/**
 * Re-tile the demo's geometry with caller-supplied tile dimensions
 * (typically the uploaded inventory's median width × height). When
 * both ``tile_width_mm`` and ``tile_height_mm`` are omitted, the
 * backend uses inventory-median sizing — equivalent to the GET
 * /api/demo-layouts/{id} flow but reported with ``tile_choice``.
 */
export function regenerateLayout(
  demoId: string,
  tile?: { tile_width_mm: number; tile_height_mm: number },
): Promise<RegenerateLayoutResponse> {
  return postJson<RegenerateLayoutResponse>(
    `/demo-layouts/${encodeURIComponent(demoId)}/regenerate`,
    tile ?? {},
  );
}

/** Drop the active uploaded inventory and return to the fallback. */
export async function clearUploadedInventory(): Promise<void> {
  const res = await fetch(`${BASE}/inventory/current`, { method: "DELETE" });
  if (!res.ok) {
    throw new Error(`Clear failed: ${res.status} ${res.statusText}`);
  }
}

export function postMatchInventory(
  demoId: string,
  pieces: Piece[],
  allowRotation = true,
  /** Override the matcher's per-piece candidate cap. Defaults to
   *  the matcher's own default (3) when omitted — fine for the
   *  Step-2 preview. Step 4's auto-assignment needs a much higher
   *  value (e.g. inventory_count or 200) so the response actually
   *  exposes every slab in the inventory, not just the same three
   *  lowest-waste slabs that every tile-uniform piece sees. */
  topK?: number,
): Promise<InventoryMatchResponse> {
  // We send the polygon-derived CUT dimensions as the matcher's
  // ``nominal_width_mm`` / ``nominal_height_mm`` request fields.
  // Those field names predate this clarification — semantically the
  // matcher wants "the size the slab must cover", which is the cut
  // bbox, not the working-slab tile. Sending the nominal tile size
  // for an edge clip would mark every slab as "no match" for what
  // is actually a 10 × 20 cm strip.
  const body: Record<string, unknown> = {
    pieces: pieces.map((p) => {
      const cut = cutDimsForPiece(p);
      return {
        piece_id: p.piece_id,
        // Dimensional hint (fallback); the backend prefers the polygon.
        nominal_width_mm: cut.width_mm,
        nominal_height_mm: cut.height_mm,
        // Send the cut ring so the backend can intersect it with the
        // real floor boundary and match against the in-floor stone,
        // never a tile rectangle that overhangs the floor edge.
        polygon: p.polygon,
      };
    }),
    allow_rotation: allowRotation,
  };
  if (typeof topK === "number" && topK > 0) {
    body.top_k = topK;
  }
  return postJson<InventoryMatchResponse>(
    `/demo-layouts/${encodeURIComponent(demoId)}/match-inventory`,
    body,
  );
}

// ---------------------------------------------------------------------------
// Slab calibration (M4 — Calibration UI & Workflow).
// ---------------------------------------------------------------------------

/** Every calibration record for the active upload, grouped by the
 *  panel into Approved / Needs Review / Missing Photo / Rejected. */
export function fetchCalibrationRecords(): Promise<CalibrationRecordsResponse> {
  return fetchJson<CalibrationRecordsResponse>("/calibration/records");
}

/** URL for the raw, as-uploaded photo — the manual-review modal's
 *  left-hand image the operator drags corners on. */
export function calibrationOriginalImageUrl(slabId: string): string {
  return `${BASE}/calibration/${encodeURIComponent(slabId)}/original-image`;
}

/** URL for the perspective-corrected preview. ``cacheBust`` should be
 *  a value that changes whenever the record is recalibrated (e.g.
 *  ``approved_at``) so the browser doesn't serve a stale image from
 *  its HTTP cache after a corner adjustment. */
export function calibrationImageUrl(
  slabId: string, cacheBust?: string | null,
): string {
  const url = `${BASE}/calibration/${encodeURIComponent(slabId)}/calibrated-image`;
  return cacheBust ? `${url}?v=${encodeURIComponent(cacheBust)}` : url;
}

/** Approve / reject a record as-is (no corner changes). Adopts the
 *  detected corners as confirmed when approving fresh. */
export function setCalibrationStatus(
  slabId: string, status: CalibrationStatus, reason?: string | null,
): Promise<{ record: CalibrationRecord }> {
  return postJson<{ record: CalibrationRecord }>(
    `/calibration/${encodeURIComponent(slabId)}/status`,
    reason != null ? { status, reason } : { status },
  );
}

/** Re-rectify a slab with operator-adjusted corners. The backend
 *  regenerates the calibrated image AND approves the record — moving
 *  a corner is the operator vouching for it. */
export function submitManualCorners(
  slabId: string, corners: Point[],
): Promise<{ record: CalibrationRecord }> {
  return postJson<{ record: CalibrationRecord }>(
    `/calibration/${encodeURIComponent(slabId)}/manual-corners`,
    { corners },
  );
}

/** Delete a rejected / missing-photo record from the active session.
 *  The backend refuses (400) approved / needs-review rows and returns
 *  the refreshed records + counts so the caller can update state. */
export async function deleteCalibrationRecord(
  slabId: string,
): Promise<DeleteCalibrationResponse> {
  const path = `/calibration/${encodeURIComponent(slabId)}`;
  const res = await fetch(`${BASE}${path}`, { method: "DELETE" });
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(
      `DELETE ${path} failed: ${res.status} ${res.statusText}` +
        (detail ? ` — ${detail}` : ""),
    );
  }
  return (await res.json()) as DeleteCalibrationResponse;
}

/** Swap a slab's source photo and re-run the same classifier every
 *  other slab goes through. */
export async function replaceSlabImage(
  slabId: string, file: File,
): Promise<{ record: CalibrationRecord }> {
  const form = new FormData();
  form.append("image", file, file.name);
  const res = await fetch(
    `${BASE}/calibration/${encodeURIComponent(slabId)}/replace-image`,
    { method: "POST", body: form },
  );
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(
      `Replace image failed: ${res.status} ${res.statusText}` +
        (detail ? ` — ${detail}` : ""),
    );
  }
  return (await res.json()) as { record: CalibrationRecord };
}
