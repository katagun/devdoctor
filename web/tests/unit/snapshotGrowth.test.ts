import { describe, expect, it } from "vitest";
import type { SnapshotMeta } from "@/hooks/useSnapshots";
import { snapshotGrowth } from "@/lib/snapshotGrowth";

function snapshot(day: number, sizes: Record<string, number | null>, hostname = "local"): SnapshotMeta {
  return {
    name: String(day), path: "", scanned_at: new Date(2026, 1, day).toISOString(),
    hostname, platform: "darwin", total_bytes: 0, note: null,
    per_provider: Object.entries(sizes).map(([name, footprint_bytes]) => ({
      name, footprint_bytes, bytes: 123, entries: 1, duration_ms: 1,
    })),
  };
}

describe("snapshot growth", () => {
  it("ranks growth in measured footprint and separates repeated increases from one spike", () => {
    const result = snapshotGrowth([
      snapshot(3, { a: 50, b: 90, c: 20 }),
      snapshot(2, { a: 30, b: 10, c: 40 }),
      snapshot(1, { a: 20, b: 20, c: 70 }),
    ]);
    expect(result?.rows).toEqual([
      { name: "b", samples: [20, 10, 90], growth: 70, increases: 1 },
      { name: "a", samples: [20, 30, 50], growth: 30, increases: 2 },
    ]);
  });

  it("does not treat missing, empty or legacy measurements as zero", () => {
    expect(snapshotGrowth([
      snapshot(3, { a: 50, b: 90, c: 20 }),
      snapshot(2, { b: null, c: 0 }),
      snapshot(1, { a: 20, b: 20, c: 10 }),
    ])).toBeNull();
  });

  it("limits the result to five and breaks ties by provider name", () => {
    const result = snapshotGrowth([3, 2, 1].map((n) =>
      snapshot(n, { f: n, c: n, a: n, b: n, e: n, d: n * 2 }),
    ));
    expect(result?.rows.map((row) => row.name)).toEqual(["d", "a", "b", "c", "e"]);
  });

  it("uses three to seven snapshots of the same machine and platform", () => {
    const samples = Array.from({ length: 9 }, (_, i) => snapshot(9 - i, { a: 9 - i }));
    const mixed = [
      samples[0], snapshot(8, { a: 100 }, "other"),
      { ...samples[1], platform: "linux" }, samples[2],
    ];
    expect(snapshotGrowth(mixed)).toBeNull();
    expect(snapshotGrowth(samples)?.rows[0].samples).toEqual([3, 4, 5, 6, 7, 8, 9]);
  });
});

describe("recurring caches", () => {
  const mib = 1024 ** 2;
  function history(sizes: (number | null)[], name = "pip-cache") {
    return sizes.map((size, i) =>
      snapshot(i + 1, { [name]: size === null ? null : size * mib }),
    ).reverse();
  }

  it("finds repeated regrowth even with no net increase", () => {
    const result = snapshotGrowth(history([12, 2, 8, 1, 4, 12]));
    expect(result?.rows).toEqual([]);
    expect(result?.recurring).toEqual([{
      name: "pip-cache", samples: [12, 2, 8, 1, 4, 12].map(n => n * mib),
      cycles: 2, lastRegrowth: 11 * mib,
    }]);
  });

  it("counts a gradual drop and rise as one cycle and handles plateaus", () => {
    const sizes = [10, 8, 2, 2, 6, 1, 4];
    expect(snapshotGrowth(history(sizes, "go-caches"))?.recurring[0].cycles).toBe(2);
    expect(snapshotGrowth(history(sizes, "pnpm-store"))?.recurring[0].lastRegrowth).toBe(3 * mib);
    expect(snapshotGrowth(history([10, 7, 2, 4, 6, 9, 11]))?.recurring).toEqual([]);
  });

  it("requires two substantial recoveries and complete cache measurements", () => {
    expect(snapshotGrowth(history([10, 2, 5, 1, 10]))).toBeNull();
    expect(snapshotGrowth(history([10, 9.5, 10, 9.5, 10]))).toBeNull();
    expect(snapshotGrowth(history([10, 2, 10, 1, 10], "openclaw-sessions"))).toBeNull();
    expect(snapshotGrowth(history([10, 2, 10, null, 10]))).toBeNull();
    expect(snapshotGrowth(history([10, 2, 10, 0, 10]))).toBeNull();
  });
});
