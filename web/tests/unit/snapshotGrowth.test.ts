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
