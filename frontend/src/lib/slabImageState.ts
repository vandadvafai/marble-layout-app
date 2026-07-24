// Distinct states for an assigned slab's image in the Step-2/4 properties
// panel. Previously the UI collapsed every no-image case into
// "this slab was uploaded without a photo", which is wrong when the slab
// DOES have a calibrated image whose path merely failed to resolve. These
// states keep "no source photo" separate from "stale / broken path".

export type SlabImageState =
  | "photo_available"
  | "no_photo_uploaded"
  | "calibrated_unavailable"
  | "path_unresolved"
  | "loading";

export interface SlabImageInputs {
  /** The matcher candidate carries a resolvable image_path (the file
   *  resolved on disk in the active inventory). */
  hasImagePath: boolean;
  /** Result of GET /api/inventory/slab-crop-info; null while in flight. */
  calibration: { available: boolean; reason?: string } | null;
}

/**
 * Resolve which image state to show for an assigned slab.
 *
 * Truth table:
 *   hasImagePath                       -> photo_available
 *   calibration null                   -> loading
 *   reason missing_photo/no_photo      -> no_photo_uploaded   (genuinely no source photo)
 *   calibration.available true         -> path_unresolved     (approved image exists, path didn't resolve)
 *   otherwise (rejected/needs_review/  -> calibrated_unavailable
 *   no_calibration_record/no upload)
 */
export function resolveSlabImageState(
  { hasImagePath, calibration }: SlabImageInputs,
): SlabImageState {
  if (hasImagePath) return "photo_available";
  if (calibration === null) return "loading";
  const reason = calibration.reason;
  if (reason === "missing_photo" || reason === "no_photo") {
    return "no_photo_uploaded";
  }
  if (calibration.available) return "path_unresolved";
  return "calibrated_unavailable";
}

export function slabImageCopy(
  state: SlabImageState,
): { title: string; detail: string } {
  switch (state) {
    case "no_photo_uploaded":
      return {
        title: "No photo uploaded",
        detail: "this slab was imported without a source photo",
      };
    case "calibrated_unavailable":
      return {
        title: "Calibrated image unavailable",
        detail: "the slab has no approved calibrated image yet",
      };
    case "path_unresolved":
      return {
        title: "Image path could not be resolved",
        detail: "a calibrated image exists but its file path did not resolve",
      };
    case "loading":
      return { title: "Checking image…", detail: "" };
    case "photo_available":
    default:
      return { title: "Photo available", detail: "" };
  }
}
