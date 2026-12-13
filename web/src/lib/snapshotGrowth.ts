import type { SnapshotMeta } from "@/hooks/useSnapshots";

const WINDOW_SIZE = 7;
const MIN_SAMPLES = 3;

export interface GrowthRow {
  name: string;
  samples: number[];
  growth: number;
  increases: number;
}

// The snapshots endpoint returns newest first. Keep the latest machine's
// history together, and never treat a missing measurement as a zero baseline.
export function snapshotGrowth(snapshots: SnapshotMeta[]) {
  const latest = snapshots[0];
  if (!latest?.hostname || !latest.platform) return null;
  const recent = snapshots
    .filter((s) => s.hostname === latest.hostname && s.platform === latest.platform)
    .slice(0, WINDOW_SIZE)
    .reverse();
  if (recent.length < MIN_SAMPLES) return null;

  const series = new Map<string, number[]>();
  for (const [index, snapshot] of recent.entries()) {
    for (const provider of snapshot.per_provider ?? []) {
      const bytes = provider.footprint_bytes;
      // Failed and unmeasured providers can also return an empty total.
      if (bytes == null || !Number.isFinite(bytes) || bytes <= 0 || provider.entries <= 0) continue;
      const samples = series.get(provider.name) ?? [];
      // Only extend a series that has one measurement for every earlier scan.
      if (samples.length !== index) continue;
      samples.push(bytes);
      series.set(provider.name, samples);
    }
  }

  const rows: GrowthRow[] = [];
  for (const [name, samples] of series) {
    if (samples.length !== recent.length) continue;
    const growth = samples[samples.length - 1] - samples[0];
    if (growth <= 0) continue;
    const increases = samples.filter((size, i) => i > 0 && size > samples[i - 1]).length;
    rows.push({ name, samples, growth, increases });
  }
  rows.sort((a, b) => b.growth - a.growth || a.name.localeCompare(b.name));
  return rows.length ? { recent, rows: rows.slice(0, 5) } : null;
}
