import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useScan } from "@/hooks/useScan";
import { recordRemoval } from "@/lib/cleanupRemovals";

const mockApiFetch = vi.fn();

vi.mock("@/api", () => ({
  apiFetch: (...args: unknown[]) => mockApiFetch(...args),
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function clientWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function freshClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 } } });
}

function entry(
  id: string,
  size: number,
  risk: "safe" | "reclaimable" | "dangerous",
) {
  return {
    id,
    provider: id,
    label: id,
    path: `/x/${id}`,
    size_bytes: size,
    mtime: 0,
    risk,
    recipe: ["rm"],
  };
}

beforeEach(() => {
  mockApiFetch.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useScan", () => {
  it("excludes dangerous entries from totalBytes (the headline 'reclaimable' figure)", async () => {
    mockApiFetch.mockResolvedValue({
      entries: [
        entry("a-safe", 1000, "safe"),
        entry("b-reclaim", 500, "reclaimable"),
        entry("c-danger", 9999, "dangerous"),
      ],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(result.current.data).toBeTruthy());
    expect(result.current.data?.totalBytes).toBe(1500);
    // Rows still include the danger entry — only the headline metric drops it.
    expect(result.current.data?.rows.length).toBe(3);
  });

  it("keeps an unmeasured footprint as null instead of substituting size_bytes", async () => {
    mockApiFetch.mockResolvedValue({
      entries: [
        { ...entry("worktree", 0, "dangerous"), footprint_bytes: null, reclaimable_bytes: null },
        { ...entry("measured", 700, "safe"), footprint_bytes: 700, reclaimable_bytes: 700 },
        entry("legacy", 300, "safe"),
      ],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(result.current.data).toBeTruthy());
    const byId = Object.fromEntries(result.current.data!.rows.map((r) => [r.id, r]));
    expect(byId.worktree.footprint_bytes).toBeNull();
    expect(byId.worktree.size_bytes).toBe(0);
    expect(byId.worktree.reclaimable_bytes).toBeNull();
    expect(byId.measured.footprint_bytes).toBe(700);
    expect(byId.legacy.footprint_bytes).toBe(300);
  });

  it("returns 0 totalBytes when every entry is dangerous", async () => {
    mockApiFetch.mockResolvedValue({
      entries: [entry("a", 1000, "dangerous"), entry("b", 2000, "dangerous")],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(result.current.data).toBeTruthy());
    expect(result.current.data?.totalBytes).toBe(0);
  });

  it("carries the scan's coverage summary, and null when the server sent none", async () => {
    const base = {
      entries: [],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    };
    mockApiFetch.mockResolvedValueOnce({
      ...base,
      coverage: { used_bytes: 4000, classified_bytes: 1000, ratio: 0.25, skipped: 0, unclassified: null },
    });
    const { useScan } = await import("@/hooks/useScan");
    const first = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(first.result.current.data).toBeTruthy());
    expect(first.result.current.data?.coverage).toEqual({
      usedBytes: 4000,
      classifiedBytes: 1000,
      ratio: 0.25,
    });

    // A filtered scan describes part of the disk, so the server sends no coverage.
    mockApiFetch.mockResolvedValueOnce({ ...base, coverage: null });
    const second = renderHook(() => useScan({ provider: "uv-cache" }), { wrapper });
    await waitFor(() => expect(second.result.current.data).toBeTruthy());
    expect(second.result.current.data?.coverage).toBeNull();
  });

  it("counts an entry's further commands in its recipe hint, but not advice", async () => {
    mockApiFetch.mockResolvedValue({
      entries: [
        { ...entry("bucket", 10, "reclaimable"), recipe: ["rm -f -- /a", "rm -f -- /b", "rm -f -- /c"] },
        { ...entry("advice", 10, "dangerous"), recipe: ["echo 'one'", "echo 'two'"] },
      ],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(result.current.data).toBeTruthy());
    const byId = Object.fromEntries(result.current.data!.rows.map((r) => [r.id, r]));
    expect(byId.bucket.recipeHint).toBe("rm -f -- /a (+2 more)");
    expect(byId.advice.recipeHint).toBe("echo 'one'");
    expect(byId.advice.advice).toEqual(["one", "two"]);
  });

  it("classifies advice from the typed actions even when reclaimability is unknown", async () => {
    const messages = ["Keep Codex's files.\nUse the app to review updates.", "Leave staged files in place."];
    const advice = messages.map((message) => ({ kind: "advice", message }));
    mockApiFetch.mockResolvedValue({
      entries: [
        { ...entry("advice", 10, "reclaimable"), actions: advice },
        {
          ...entry("prune", 100, "reclaimable"),
          reclaimable_bytes: null,
          actions: [{ kind: "command", argv: ["pnpm", "store", "prune"] }],
        },
        {
          ...entry("mixed", 10, "dangerous"),
          recipe: ["echo 'a note'", "rm -rf /x/mixed"],
          actions: [advice[0], { kind: "delete_path", path: "/x/mixed" }],
        },
      ],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { result } = renderHook(() => useScan(), { wrapper });
    await waitFor(() => expect(result.current.data).toBeTruthy());
    const byId = Object.fromEntries(result.current.data!.rows.map((row) => [row.id, row]));
    expect(byId.advice.advice).toEqual(messages);
    expect(byId.prune.advice).toBeUndefined();
    expect(byId.mixed.advice).toBeUndefined();
  });

  it("passes provider filters through to the scan API", async () => {
    mockApiFetch.mockResolvedValue({
      entries: [],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan({ provider: "docker-vm-disk" }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.data).toBeTruthy());

    expect(mockApiFetch).toHaveBeenCalledWith(
      "/scan?provider=docker-vm-disk&snapshot=true&snapshot_min_interval_ms=300000",
    );
  });

  it("asks every scan for an auto-snapshot, rate-limited by the cadence", async () => {
    // Dashboard and Disk share one query, so neither may be the "implicit" one
    // that skips the snapshot; the server's interval check keeps the cadence.
    mockApiFetch.mockResolvedValue({
      entries: [],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan({ snapshotMinIntervalMs: 3_600_000 }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.data).toBeTruthy());

    expect(mockApiFetch).toHaveBeenCalledWith(
      "/scan?snapshot=true&snapshot_min_interval_ms=3600000",
    );
  });

  it("never asks for auto-snapshots more often than every five minutes", async () => {
    // The "live" cadence has a zero staleTime; without a floor every page mount
    // and refresh would write a snapshot and fill the history with minutes.
    mockApiFetch.mockResolvedValue({
      entries: [],
      scanned_at: "2026-04-25T10:00:00Z",
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { useScan } = await import("@/hooks/useScan");
    const { result } = renderHook(() => useScan({ snapshotMinIntervalMs: 0 }), { wrapper });

    await waitFor(() => expect(result.current.data).toBeTruthy());

    expect(mockApiFetch).toHaveBeenCalledWith(
      "/scan?snapshot=true&snapshot_min_interval_ms=300000",
    );
  });
});

describe("useScan and cleanups", () => {
  const started = "2026-09-25T10:00:00+00:00";

  it("drops rows a cleanup removed after this scan began", async () => {
    const client = freshClient();
    recordRemoval(client, { ids: ["gone"], paths: [], at: Date.parse(started) + 60_000 });
    mockApiFetch.mockResolvedValue({
      entries: [entry("gone", 100, "safe"), entry("kept", 50, "safe")],
      scanned_at: "2026-09-25T10:02:00+00:00",
      started_at: started,
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { result } = renderHook(() => useScan(), { wrapper: clientWrapper(client) });
    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(result.current.data!.rows.map((r) => r.id)).toEqual(["kept"]);
    expect(result.current.data!.startedAt).toBe(started);
  });

  it("keeps rows removed before this scan began: it saw the disk without them", async () => {
    const client = freshClient();
    recordRemoval(client, { ids: ["back"], paths: [], at: Date.parse(started) - 60_000 });
    mockApiFetch.mockResolvedValue({
      entries: [entry("back", 100, "safe")],
      scanned_at: "2026-09-25T10:02:00+00:00",
      started_at: started,
      hostname: "h",
      platform: "darwin",
      skipped_paths: [],
    });
    const { result } = renderHook(() => useScan(), { wrapper: clientWrapper(client) });
    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(result.current.data!.rows.map((r) => r.id)).toEqual(["back"]);
  });

  it("sends nothing while it is not enabled", async () => {
    const client = freshClient();
    renderHook(() => useScan({ enabled: false }), { wrapper: clientWrapper(client) });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(mockApiFetch).not.toHaveBeenCalled();
  });
});
