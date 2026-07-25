import { describe, expect, it } from "vitest";

import { describeSlabSizeSource } from "./slabSizeSource";

describe("describeSlabSizeSource", () => {
  it("labels an Excel median with the file name and row count", () => {
    const s = describeSlabSizeSource({
      workingSlabMm: { width: 3100, height: 1980 },
      layoutSource: "uploaded_inventory",
      tileBasis: "inventory_median",
      excelName: "export.xlsx",
      rowCount: 15,
    });
    expect(s.kind).toBe("excel_median");
    expect(s.isPlaceholder).toBe(false);
    expect(s.label).toBe("Excel median from export.xlsx: 3100 × 1980 mm, 15 rows");
  });

  it("labels an explicit manual override regardless of layout source", () => {
    const s = describeSlabSizeSource({
      workingSlabMm: { width: 3000, height: 2000 },
      layoutSource: "uploaded_inventory",
      tileBasis: "explicit_override",
      excelName: "export.xlsx",
      rowCount: 15,
    });
    expect(s.kind).toBe("manual");
    expect(s.isPlaceholder).toBe(false);
    expect(s.label).toBe("Manual: 3000 × 2000 mm");
  });

  it("flags demo sample dimensions as a placeholder", () => {
    const s = describeSlabSizeSource({
      workingSlabMm: { width: 1590, height: 2200 },
      layoutSource: "demo",
      tileBasis: null,
      excelName: null,
      rowCount: null,
    });
    expect(s.kind).toBe("demo_sample");
    expect(s.isPlaceholder).toBe(true);
    expect(s.label).toBe("Demo sample dimensions: 1590 × 2200 mm");
  });

  it("reports unknown when no working slab is available", () => {
    const s = describeSlabSizeSource({
      workingSlabMm: null,
      layoutSource: undefined,
      tileBasis: null,
      excelName: null,
      rowCount: null,
    });
    expect(s.kind).toBe("unknown");
    expect(s.isPlaceholder).toBe(true);
  });
});
