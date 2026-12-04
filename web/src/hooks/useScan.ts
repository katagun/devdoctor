import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api";
import type { CacheTableRow } from "@/components/CacheTable";
import { removalsSince } from "@/lib/cleanupRemovals";
import { parseRecipeHint } from "@/lib/format";
import { applyRemovals, type ScanCoverage, type ScanResult } from "@/lib/scanRows";

type ScanCleanupAction =
  | { kind: "advice"; message: string }
  | { kind: "command" | "delete_path" };

interface ScanResponseEntry {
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

interface ScanResponseCoverage {
  used_bytes: number;
  classified_bytes: number;
  ratio: number | null;
}

interface ScanResponse {
  entries: ScanResponseEntry[];
  scanned_at: string;
  started_at?: string | null;
  hostname: string;
  platform: string;
  skipped_paths: string[];
  total_reclaimable_bytes?: number;
  // Present on an unfiltered scan only: a filtered one describes part of the disk.
  coverage?: ScanResponseCoverage | null;
}

export interface UseScanOptions {
  minSize?: string;
  provider?: string;
  // Cadence control — maps to React Query's staleTime. `Infinity` + refetchOnMount=false == manual only.
  staleTime?: number;
  refetchOnMount?: boolean;
  /** Minimum interval (ms) between auto-snapshot writes on the server. Every
   * scan asks for an auto-snapshot; the server checks the most recent one's
   * mtime and skips writes inside this window, so the user's cadence holds
   * however many pages or refetches ask. Never below AUTO_SNAPSHOT_FLOOR_MS. */
  snapshotMinIntervalMs?: number;
  /** False holds the request back, e.g. until the provider list that decides the filter has loaded. */
  enabled?: boolean;
}

// The "live" cadence has a zero staleTime; without a floor every page mount and
// refresh would write a snapshot and the history would hold minutes, not days.
export const AUTO_SNAPSHOT_FLOOR_MS = 5 * 60_000;

/**
 * The scan query. Its key is the server-side filters alone, so every page
 * asking for the same filters shares one request and one cached result — the
 * Dashboard and the Disk page no longer run a scan each (#104).
 */
export function useScan(params: UseScanOptions = {}) {
  const { staleTime, refetchOnMount, snapshotMinIntervalMs, enabled, ...filters } = params;
  const queryClient = useQueryClient();
  return useQuery({
    queryKey: ["scan", filters],
    staleTime,
    refetchOnMount,
    enabled,
    queryFn: async (): Promise<ScanResult> => {
      const qs = new URLSearchParams();
      if (filters.minSize) qs.set("min_size", filters.minSize);
      if (filters.provider) qs.set("provider", filters.provider);
      qs.set("snapshot", "true");
      if (snapshotMinIntervalMs === Number.POSITIVE_INFINITY) {
        // Manual cadence: signal "never auto-snapshot again if any exist".
        qs.set("snapshot_min_interval_ms", String(Number.MAX_SAFE_INTEGER));
      } else {
        const interval = Math.max(snapshotMinIntervalMs ?? 0, AUTO_SNAPSHOT_FLOOR_MS);
        qs.set("snapshot_min_interval_ms", String(Math.floor(interval)));
      }
      const query = `?${qs}`;
      const raw = await apiFetch<ScanResponse>(`/scan${query}`);
      const rows: CacheTableRow[] = raw.entries.map((e) => {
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
      });
      const scan: ScanResult = {
        rows,
        totalBytes:
          raw.total_reclaimable_bytes ??
          rows
            .filter((entry) => entry.risk !== "dangerous")
            .reduce((sum, entry) => sum + (entry.reclaimable_bytes ?? 0), 0),
        scannedAt: raw.scanned_at,
        startedAt: raw.started_at ?? null,
        coverage: toCoverage(raw.coverage),
      };
      // A cleanup that finished after this scan began may have deleted rows it
      // still lists; they stay gone (spec: scan-dedupe §1).
      return applyRemovals(scan, removalsSince(queryClient, scan.startedAt));
    },
  });
}

function toCoverage(raw: ScanResponseCoverage | null | undefined): ScanCoverage | null {
  if (!raw) return null;
  return {
    usedBytes: raw.used_bytes,
    classifiedBytes: raw.classified_bytes,
    ratio: raw.ratio,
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
