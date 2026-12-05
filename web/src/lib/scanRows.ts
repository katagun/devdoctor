import type { CacheTableRow } from "@/components/CacheTable";
import { humanBytes, parseRecipeHint } from "@/lib/format";

export interface MinSizePartition {
  visibleRows: CacheTableRow[];
  hiddenRows: CacheTableRow[];
  visibleBytes: number;
  hiddenBytes: number;
}

/**
 * Split scan rows at the minimum-size setting. Unmeasured rows (footprint null)
 * are never hidden as "small": their size is unknown, not below the threshold.
 */
export function partitionByMinSize(
  rows: CacheTableRow[],
  threshold: number,
): MinSizePartition {
  const isHidden = (row: CacheTableRow) =>
    threshold > 0 && row.footprint_bytes !== null && row.size_bytes < threshold;
  const visibleRows = rows.filter((row) => !isHidden(row));
  const hiddenRows = rows.filter(isHidden);
  const sum = (list: CacheTableRow[]) => list.reduce((total, row) => total + row.size_bytes, 0);
  return {
    visibleRows,
    hiddenRows,
    visibleBytes: sum(visibleRows),
    hiddenBytes: sum(hiddenRows),
  };
}

/**
 * Narrow rows to the selected risks. An empty selection means "all" and returns
 * the same array, so callers keyed on identity (memos) see no change.
 */
export function filterByRisk(
  rows: CacheTableRow[],
  risks: readonly CacheTableRow["risk"][],
): CacheTableRow[] {
  if (risks.length === 0) return rows;
  return rows.filter((row) => risks.includes(row.risk));
}

const SECONDS_PER_DAY = 86_400;

/**
 * Keep rows untouched for at least `minAgeDays`, the web form of the CLI's
 * `--older-than`. A row of unknown age never qualifies: "old enough" has to be
 * shown, not assumed. No minimum returns the same array, for memo identity.
 */
export function filterByAge(
  rows: CacheTableRow[],
  minAgeDays: number,
  nowSecs: number = Date.now() / 1000,
): CacheTableRow[] {
  if (minAgeDays <= 0) return rows;
  const cutoff = nowSecs - minAgeDays * SECONDS_PER_DAY;
  return rows.filter((row) => row.mtime !== null && row.mtime <= cutoff);
}

/** What an unfiltered scan accounts for against the volume's used space (#81). */
export interface ScanCoverage {
  usedBytes: number;
  classifiedBytes: number;
  ratio: number | null;
}

/** "accounts for 128.0G of 400.0G used · 32%", or null when the scan cannot say. */
export function formatCoverage(coverage: ScanCoverage | null | undefined): string | null {
  if (!coverage || coverage.ratio === null) return null;
  const pct = Math.round(coverage.ratio * 100);
  return `accounts for ${humanBytes(coverage.classifiedBytes)} of ${humanBytes(coverage.usedBytes)} used · ${pct}%`;
}

/** What a cleanup removed: rows with these ids, and anything at or under these paths. */
export interface Removal {
  ids: string[];
  paths: string[];
  /** When the cleanup's result arrived, in ms since the epoch. */
  at: number;
}

export interface CleanupUpdate extends Removal {
  refresh?: { providers: string[]; rows: CacheTableRow[] };
}

interface ScanFilters {
  provider?: string;
  minSize?: string;
}

/** A scan as the Disk page and the Dashboard hold it. */
export interface ScanResult {
  rows: CacheTableRow[];
  totalBytes: number;
  scannedAt: string;
  /** The server's clock when the scan began; null from a server that predates it. */
  startedAt: string | null;
  coverage: ScanCoverage | null;
}

function removedBy(row: CacheTableRow, removals: readonly Removal[]): boolean {
  return removals.some(
    (removal) =>
      removal.ids.includes(row.id) ||
      removal.paths.some((path) => row.path === path || row.path.startsWith(`${path}/`)),
  );
}

/**
 * The scan without the rows these cleanups removed, its totals reduced by what
 * those rows held. Rows under a removed path go too: a worktree's contents are
 * deleted with it (spec §6.4).
 */
export function applyRemovals(result: ScanResult, removals: readonly Removal[]): ScanResult {
  if (removals.length === 0) return result;
  const rows: CacheTableRow[] = [];
  let reclaimable = 0;
  let footprint = 0;
  for (const row of result.rows) {
    if (!removedBy(row, removals)) {
      rows.push(row);
      continue;
    }
    if (row.risk !== "dangerous") reclaimable += row.reclaimable_bytes ?? 0;
    footprint += row.footprint_bytes ?? 0;
  }
  if (rows.length === result.rows.length) return result;
  let coverage = result.coverage;
  if (coverage) {
    const usedBytes = Math.max(0, coverage.usedBytes - footprint);
    const classifiedBytes = Math.max(0, coverage.classifiedBytes - footprint);
    coverage = { usedBytes, classifiedBytes, ratio: usedBytes > 0 ? classifiedBytes / usedBytes : null };
  }
  return { ...result, rows, totalBytes: Math.max(0, result.totalBytes - reclaimable), coverage };
}

export function applyCleanupUpdates(
  scan: ScanResult,
  updates: readonly CleanupUpdate[],
  filters: ScanFilters,
): ScanResult {
  return updates.reduce((current, update) => {
    const remaining = applyRemovals(current, [update]);
    return update.refresh ? replaceProviderRows(remaining, update.refresh, filters) : remaining;
  }, scan);
}

function replaceProviderRows(
  scan: ScanResult,
  refresh: NonNullable<CleanupUpdate["refresh"]>,
  filters: ScanFilters,
): ScanResult {
  const wanted = filters.provider?.split(",");
  const providers = new Set(refresh.providers.filter((name) => !wanted || wanted.includes(name)));
  if (providers.size === 0) return scan;

  const displayBytes = (row: CacheTableRow) => row.footprint_bytes || row.reclaimable_bytes || 0;
  const nextRows = scan.rows.filter((row) => !providers.has(row.provider));
  const threshold = parseScanMinSize(filters.minSize);
  nextRows.push(...refresh.rows.filter(
    (row) => providers.has(row.provider) && displayBytes(row) >= threshold,
  ));
  // A scoped scan cannot see worktrees owned by a provider outside its scope.
  const worktrees = nextRows.filter(
    (row) => row.provider === "git-worktrees" && row.risk === "reclaimable" && row.path.startsWith("/"),
  );
  const rows = nextRows.filter((row) =>
    row.provider === "git-worktrees" ||
    !worktrees.some(({ path }) => row.path === path || row.path.startsWith(`${path}/`)),
  );
  rows.sort((a, b) => displayBytes(b) - displayBytes(a));
  const sum = (list: CacheTableRow[], bytes: (row: CacheTableRow) => number) =>
    list.reduce((total, row) => total + bytes(row), 0);
  const reclaim = (row: CacheTableRow) => row.risk === "dangerous" ? 0 : row.reclaimable_bytes ?? 0;
  const totalBytes = Math.max(0, scan.totalBytes + sum(rows, reclaim) - sum(scan.rows, reclaim));
  let coverage = scan.coverage;
  if (coverage) {
    const footprint = (row: CacheTableRow) => row.footprint_bytes ?? 0;
    const delta = sum(rows, footprint) - sum(scan.rows, footprint);
    const usedBytes = Math.max(0, coverage.usedBytes + delta);
    const classifiedBytes = Math.max(0, coverage.classifiedBytes + delta);
    coverage = { usedBytes, classifiedBytes, ratio: usedBytes > 0 ? classifiedBytes / usedBytes : null };
  }
  return { ...scan, rows, totalBytes, coverage };
}

function parseScanMinSize(value: string | undefined): number {
  const match = value?.match(/^(\d+(?:\.\d+)?)\s*([KMGT]?)$/i);
  if (!match) return 0;
  const units = match[2].toUpperCase();
  const power = units ? "KMGT".indexOf(units) + 1 : 0;
  return Math.trunc(Number(match[1]) * 1_000 ** power);
}

type ScanCleanupAction =
  | { kind: "advice"; message: string }
  | { kind: "command" | "delete_path" };

export interface ScanResponseEntry {
  id: string;
  provider: string;
  label: string;
  path: string | null;
  size_bytes: number;
  footprint_bytes?: number | null;
  reclaimable_bytes?: number | null;
  shared_bytes?: number;
  mtime: number | null;
  risk: "safe" | "reclaimable" | "dangerous";
  recipe: string[];
  actions?: ScanCleanupAction[];
  covers?: string[];
  owner?: string | null;
  group?: string | null;
  perms?: string | null;
}

export function toScanRow(e: ScanResponseEntry): CacheTableRow {
  // null means the provider deliberately left the entry unmeasured (for
  // example an advice-only git worktree); only a missing field falls back
  // to size_bytes, for providers that predate explicit usage.
  const footprint =
    e.footprint_bytes === undefined ? e.size_bytes : e.footprint_bytes;
  const reclaimable =
    e.reclaimable_bytes !== undefined
      ? e.reclaimable_bytes
      : e.risk === "dangerous"
        ? null
        : e.size_bytes;
  return {
    id: e.id,
    provider: e.provider,
    label: e.label,
    path: e.path ?? "—",
    size_bytes: footprint ?? 0,
    footprint_bytes: footprint,
    reclaimable_bytes: reclaimable,
    shared_bytes: e.shared_bytes ?? 0,
    risk: e.risk,
    mtime: e.mtime,
    recipeHint: recipeHint(e.recipe),
    advice: adviceOnlyMessages(e),
    owner: e.owner ?? null,
    group: e.group ?? null,
    perms: e.perms ?? null,
  };
}

function adviceOnlyMessages(entry: ScanResponseEntry): string[] | undefined {
  if (entry.actions?.length) {
    return entry.actions.every((action) => action.kind === "advice")
      ? entry.actions.map((action) => action.message)
      : undefined;
  }
  // Legacy entries can carry advice in the recipe alone.
  const hints = entry.recipe.map(parseRecipeHint);
  if (hints.length > 0 && hints.every((hint) => hint.kind === "advice")) {
    return hints.map((hint) => hint.text);
  }
  return undefined;
}

/** The first recipe line, with a count when a command has siblings (an age
 * bucket deletes one session per line); advice keeps its text as is. */
function recipeHint(recipe: string[]): string {
  const first = recipe[0] ?? "";
  if (recipe.length > 1 && !first.startsWith("echo ")) {
    return `${first} (+${recipe.length - 1} more)`;
  }
  return first;
}
