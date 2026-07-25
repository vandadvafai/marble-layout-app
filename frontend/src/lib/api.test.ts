import { describe, expect, it } from "vitest";

import { ApiError } from "./api";

describe("ApiError", () => {
  it("builds a human-readable message with endpoint, status and detail", () => {
    const e = new ApiError({
      method: "GET", endpoint: "/api/demo-layouts/l_shape",
      status: 500, statusText: "Internal Server Error",
      detail: "inventory has no slabs with positive dimensions",
    });
    expect(e.name).toBe("ApiError");
    expect(e.message).toContain("GET /api/demo-layouts/l_shape");
    expect(e.message).toContain("500 Internal Server Error");
    expect(e.message).toContain("inventory has no slabs");
    // Structured fields stay available for the details panel.
    expect(e.status).toBe(500);
    expect(e.endpoint).toBe("/api/demo-layouts/l_shape");
    expect(e.detail).toContain("no slabs");
  });

  it("omits the dash suffix when there is no detail", () => {
    const e = new ApiError({
      method: "DELETE", endpoint: "/api/calibration/X",
      status: 404, statusText: "Not Found", detail: "",
    });
    expect(e.message).toBe("DELETE /api/calibration/X failed: 404 Not Found");
    expect(e instanceof Error).toBe(true);
  });
});
