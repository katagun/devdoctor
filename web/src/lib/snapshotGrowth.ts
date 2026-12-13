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
  const recurring: RecurringCache[] = [];
  for (const [name, samples] of series) {
    if (samples.length !== recent.length) continue;
    const cache = recurringCache(name, samples);
    if (cache) recurring.push(cache);
    const growth = samples[samples.length - 1] - samples[0];
    if (growth <= 0) continue;
    const increases = samples.filter((size, i) => i > 0 && size > samples[i - 1]).length;
    rows.push({ name, samples, growth, increases });
  }
  rows.sort((a, b) => b.growth - a.growth || a.name.localeCompare(b.name));
  recurring.sort((a, b) => b.lastRegrowth - a.lastRegrowth || a.name.localeCompare(b.name));
  if (!rows.length && !recurring.length) return null;
  return { recent, rows: rows.slice(0, 5), recurring: recurring.slice(0, 5) };
}

// A local peak, a drop and a subsequent recovery form one cycle. Only
// finish a recovery at the next turn or the end of the series, so a rise
// spread across several snapshots counts once.
const MIN_CHANGE = 1024 ** 2;
const CACHE_STORES = new Set([
  "pnpm-store", "homebrew-downloads", "cursor-extension-downloads", "vscode-extension-downloads",
]);

export interface RecurringCache {
  name: string;
  samples: number[];
  cycles: number;
  lastRegrowth: number;
}

function recurringCache(name: string, samples: number[]): RecurringCache | null {
  if (!/-caches?$/.test(name) && !CACHE_STORES.has(name)) return null;
  let cycles = 0;
  let lastRegrowth = 0;
  let i = 0;
  while (i < samples.length - 1) {
    const peak = samples[i];
    while (i + 1 < samples.length && samples[i + 1] <= samples[i]) i++;
    const low = samples[i];
    while (i + 1 < samples.length && samples[i + 1] >= samples[i]) i++;
    const drop = peak - low;
    const rise = samples[i] - low;
    if (drop >= MIN_CHANGE && rise >= Math.max(MIN_CHANGE, drop / 2)) {
      cycles++;
      lastRegrowth = rise;
    }
  }
  return cycles >= 2 ? { name, samples, cycles, lastRegrowth } : null;
}
