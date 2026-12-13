import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/api";
import { removalsSince } from "@/lib/cleanupRemovals";
import {
  applyCleanupUpdates, toScanRow, type ScanCoverage, type ScanResponseEntry, type ScanResult,
} from "@/lib/scanRows";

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
      const rows = raw.entries.map(toScanRow);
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
      // A cleanup that finished after this scan began may have changed rows it
      // still lists. Keep the refreshed versions (spec: scan-dedupe §1).
      return applyCleanupUpdates(scan, removalsSince(queryClient, scan.startedAt), filters);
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
