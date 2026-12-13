import { useCallback, useEffect, useLayoutEffect, useReducer, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { CacheTableRow } from "@/components/CacheTable";
import { apiFetch, ApiError } from "@/api";
import type {
  CleanupResult,
  ExecuteProgressEntry,
  WizardState,
} from "@/components/CleanupWizard/CleanupWizardState";
import { recordRemoval, removalFrom } from "@/lib/cleanupRemovals";
import {
  applyCleanupUpdates, toScanRow, type CleanupUpdate, type ScanResponseEntry, type ScanResult,
} from "@/lib/scanRows";

interface ProviderRefresh {
  providers: string[];
  entries: ScanResponseEntry[];
  started_at: string | null;
  removed_paths?: string[];
}

type Action =
  | { type: "START_REQUESTED" }
  | { type: "START"; jobId: string }
  | { type: "START_FAILED"; message: string }
  | { type: "PROMPT"; entry_id: string; recipe: string[] }
  | { type: "PROMPT_ANSWERED"; entry_id: string }
  | { type: "CONFIRM_REQUIRED"; summary: string }
  | { type: "EXECUTE_START"; entry_id: string; cmd: string }
  | { type: "EXECUTE_PROGRESS"; entry_id: string; chunk: string }
  | {
      type: "EXECUTE_RESULT";
      entry_id: string;
      status: ExecuteProgressEntry["status"];
      freed_bytes: number;
      bytes_verified?: boolean;
      estimate_unknown?: boolean;
      message?: string;
    }
  | {
      type: "DONE";
      results: CleanupResult[];
      estimatedReclaimedBytes: number;
      bytesVerified: boolean;
      freeBeforeBytes: number | null;
      freeAfterBytes: number | null;
      freeSpaceLagged: boolean;
      cancelled?: boolean;
      refreshedFootprints?: WizardState["refreshedFootprints"];
    }
  | { type: "JOB_ERROR"; message: string }
  | { type: "TOGGLE_ENABLED"; id: string; next: boolean }
  | { type: "CLOSE" };

// Only the tail of the console is ever rendered (ExecuteStep shows the last
// line), but a verbose command can stream thousands of chunks. Cap the buffer
// so a long-running cleanup doesn't grow state without bound.
const MAX_CONSOLE_LINES = 200;

export function reducer(state: WizardState, action: Action): WizardState {
  switch (action.type) {
    case "START_REQUESTED":
      return { ...state, starting: true, startError: null };
    case "START":
      return { ...state, starting: false, jobId: action.jobId, step: "execute" };
    case "START_FAILED":
      return { ...state, starting: false, startError: action.message };
    case "PROMPT":
      return {
        ...state,
        pendingPrompts: [
          ...state.pendingPrompts,
          { entry_id: action.entry_id, recipe: action.recipe },
        ],
      };
    case "PROMPT_ANSWERED":
      return {
        ...state,
        pendingPrompts: state.pendingPrompts.filter(
          (p) => p.entry_id !== action.entry_id,
        ),
      };
    case "CONFIRM_REQUIRED":
      return { ...state, awaitingConfirm: { summary: action.summary } };
    case "EXECUTE_START":
      return {
        ...state,
        awaitingConfirm: null,
        progress: {
          ...state.progress,
          [action.entry_id]: {
            entry_id: action.entry_id,
            status: "running",
            freed_bytes: 0,
            consoleLines: [`▸ ${action.cmd}`],
          },
        },
      };
    case "EXECUTE_PROGRESS": {
      const prev = state.progress[action.entry_id];
      if (!prev) return state;
      return {
        ...state,
        progress: {
          ...state.progress,
          [action.entry_id]: {
            ...prev,
            consoleLines: [...prev.consoleLines, action.chunk].slice(-MAX_CONSOLE_LINES),
          },
        },
      };
    }
    case "EXECUTE_RESULT": {
      const prev = state.progress[action.entry_id];
      return {
        ...state,
        progress: {
          ...state.progress,
          [action.entry_id]: {
            entry_id: action.entry_id,
            status: action.status,
            freed_bytes: action.freed_bytes,
            bytes_verified: action.bytes_verified,
            estimate_unknown: action.estimate_unknown,
            message: action.message,
            consoleLines: prev?.consoleLines ?? [],
          },
        },
      };
    }
    case "DONE":
      return {
        ...state,
        step: "summary",
        results: action.results,
        estimatedReclaimedBytes: action.estimatedReclaimedBytes,
        bytesVerified: action.bytesVerified,
        freeBeforeBytes: action.freeBeforeBytes,
        freeAfterBytes: action.freeAfterBytes,
        freeSpaceLagged: action.freeSpaceLagged,
        cancelled: action.cancelled,
        refreshedFootprints: action.refreshedFootprints,
      };
    case "JOB_ERROR":
      return { ...state, step: "summary", error: action.message };
    case "TOGGLE_ENABLED": {
      const copy = new Set(state.enabled);
      if (action.next) copy.add(action.id);
      else copy.delete(action.id);
      return { ...state, enabled: copy };
    }
    case "CLOSE":
      return {
        ...state,
        step: "review",
        starting: false,
        startError: null,
        jobId: null,
        results: null,
        estimatedReclaimedBytes: null,
        bytesVerified: false,
        freeBeforeBytes: null,
        freeAfterBytes: null,
        freeSpaceLagged: false,
        cancelled: false,
        refreshedFootprints: undefined,
        progress: {},
        pendingPrompts: [],
        awaitingConfirm: null,
        error: null,
      };
  }
}

export function initial(entries: CacheTableRow[]): WizardState {
  return {
    step: "review",
    entries,
    enabled: new Set(
      entries.filter((e) => e.risk !== "dangerous" && !e.advice).map((e) => e.id),
    ),
    starting: false,
    startError: null,
    jobId: null,
    awaitingConfirm: null,
    pendingPrompts: [],
    progress: {},
    results: null,
    estimatedReclaimedBytes: null,
    bytesVerified: false,
    freeBeforeBytes: null,
    freeAfterBytes: null,
    freeSpaceLagged: false,
    error: null,
  };
}

function parseEvent(e: MessageEvent): Record<string, unknown> {
  try {
    return JSON.parse(e.data) as Record<string, unknown>;
  } catch {
    return {};
  }
}

function startErrorMessage(err: unknown, reviewToken?: string): string {
  if (reviewToken && err instanceof ApiError && err.code === "review_expired") {
    return err.message;
  }
  if (reviewToken && err instanceof ApiError && ["unknown_entry", "review_changed"].includes(err.code)) {
    return "The recommended entries changed. Close this review and ask for a new link or rescan Disk.";
  }
  if (err instanceof ApiError && err.code === "job_in_progress") {
    return "Another cleanup is still running. Try again when it has finished.";
  }
  if (err instanceof ApiError && err.code === "unknown_entry") {
    return "Some of these entries are no longer on disk. Close this and rescan.";
  }
  return `Could not start the cleanup: ${err instanceof Error ? err.message : String(err)}`;
}

export function useCleanupWizard({
  entries,
  onSuccess,
  reviewToken,
}: {
  entries: CacheTableRow[];
  onSuccess?: (results: CleanupResult[]) => void;
  reviewToken?: string;
}) {
  const [state, dispatch] = useReducer(reducer, entries, initial);
  const esRef = useRef<EventSource | null>(null);
  const queryClient = useQueryClient();
  // Refs so startJob/answerPrompt/confirm keep stable identities across state
  // changes — switching to useCallback deps would reintroduce stale-closure bugs.
  const enabledRef = useRef(state.enabled);
  const entriesRef = useRef(state.entries);
  const jobIdRef = useRef<string | null>(state.jobId);
  // Ref the callback so openStream's deps stay empty and the listener reads the
  // latest caller-supplied handler at dispatch time.
  const onSuccessRef = useRef(onSuccess);
  // Synced once a render commits, not while rendering (React may throw a render
  // away). A layout effect runs before the browser delivers the next event, so a
  // click or a stream message never reads older values than the ones on screen.
  useLayoutEffect(() => {
    enabledRef.current = state.enabled;
    entriesRef.current = state.entries;
    jobIdRef.current = state.jobId;
    onSuccessRef.current = onSuccess;
  }, [state.enabled, state.entries, state.jobId, onSuccess]);
  // Set synchronously, unlike state.starting, so a second click in the same frame
  // cannot send a second start.
  const startingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      esRef.current?.close();
      esRef.current = null;
    };
  }, []);

  const openStream = useCallback((jobId: string) => {
    // Defensively close any prior stream so repeated startJob() calls don't leak.
    esRef.current?.close();
    const es = new EventSource(`/api/clean/jobs/${jobId}/events`);
    esRef.current = es;
    let attemptedCommand = false;
    const resetDashboardSummary = () => {
      if (attemptedCommand) void queryClient.resetQueries({ queryKey: ["dashboard", "disk-summary"] });
    };
    const updateScans = (refresh: ProviderRefresh | undefined, results: CleanupResult[]) => {
      const at = Date.parse(refresh?.started_at ?? "") || Date.now();
      const update: CleanupUpdate | null = refresh
        ? {
            at,
            ids: [],
            paths: refresh.removed_paths ?? [],
            refresh: { providers: refresh.providers, rows: refresh.entries.map(toScanRow) },
          }
        : removalFrom(results, entriesRef.current, at);
      if (!update || (!update.ids.length && !update.paths.length && !update.refresh?.providers.length)) return;
      // An in-flight scan can still return the old rows. Apply the same update
      // when it lands, and keep the cadence timestamp of each existing cache.
      recordRemoval(queryClient, update);
      for (const query of queryClient.getQueryCache().findAll({ queryKey: ["scan"] })) {
        const data = query.state.data as ScanResult | undefined;
        if (!data || Date.parse(data.startedAt ?? "") > at) continue;
        const next = applyCleanupUpdates(data, [update], query.queryKey[1] ?? {});
        if (next !== data) {
          queryClient.setQueryData(query.queryKey, next, { updatedAt: query.state.dataUpdatedAt });
        }
      }
    };
    es.addEventListener("prompt", (e) => {
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "PROMPT",
        entry_id: String(d.entry_id ?? ""),
        recipe: Array.isArray(d.recipe) ? (d.recipe as string[]) : [],
      });
    });
    es.addEventListener("awaiting_confirm", (e) => {
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "CONFIRM_REQUIRED",
        summary: String(d.summary ?? ""),
      });
    });
    es.addEventListener("execute_start", (e) => {
      attemptedCommand = true;
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "EXECUTE_START",
        entry_id: String(d.entry_id ?? ""),
        cmd: String(d.cmd ?? ""),
      });
    });
    es.addEventListener("execute_progress", (e) => {
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "EXECUTE_PROGRESS",
        entry_id: String(d.entry_id ?? ""),
        chunk: String(d.chunk ?? ""),
      });
    });
    es.addEventListener("execute_result", (e) => {
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "EXECUTE_RESULT",
        entry_id: String(d.entry_id ?? ""),
        status: (d.status as ExecuteProgressEntry["status"]) ?? "ok",
        freed_bytes: Number(d.freed_bytes ?? 0),
        bytes_verified: Boolean(d.bytes_verified),
        estimate_unknown: d.estimate_unknown === true,
        message: d.message as string | undefined,
      });
    });
    es.addEventListener("done", (e) => {
      const d = parseEvent(e as MessageEvent);
      const results = Array.isArray(d.results) ? (d.results as CleanupResult[]) : [];
      const refresh = d.provider_refresh as ProviderRefresh | undefined;
      const footprints = new Map<string, number | null | "not-listed">();
      if (reviewToken && refresh) {
        const rowsById = new Map(refresh.entries.map((entry) => [entry.id, toScanRow(entry)]));
        for (const entry of entriesRef.current) {
          if (!refresh.providers.includes(entry.provider)) continue;
          const row = rowsById.get(entry.id);
          footprints.set(entry.id, row ? row.footprint_bytes : "not-listed");
        }
      }
      dispatch({
        type: "DONE",
        results,
        estimatedReclaimedBytes: Number(
          d.estimated_reclaimed_bytes ??
            results.reduce((sum, result) => sum + (result.freed_bytes || 0), 0),
        ),
        bytesVerified: Boolean(d.bytes_verified),
        freeBeforeBytes: typeof d.free_before_bytes === "number" ? d.free_before_bytes : null,
        freeAfterBytes: typeof d.free_after_bytes === "number" ? d.free_after_bytes : null,
        freeSpaceLagged: d.free_space_lagged === true,
        cancelled: d.cancelled === true,
        refreshedFootprints: footprints.size ? footprints : undefined,
      });
      es.close();
      if (esRef.current === es) esRef.current = null;
      resetDashboardSummary();
      updateScans(refresh, results);
      queryClient.invalidateQueries({ queryKey: ["history"] });
      queryClient.invalidateQueries({ queryKey: ["disk-usage"] });
      onSuccessRef.current?.(results);
    });
    es.addEventListener("job_error", (e) => {
      const d = parseEvent(e as MessageEvent);
      dispatch({
        type: "JOB_ERROR",
        message: String(d.message ?? "cleanup failed"),
      });
      es.close();
      if (esRef.current === es) esRef.current = null;
      resetDashboardSummary();
      updateScans(d.provider_refresh as ProviderRefresh | undefined, []);
      // The job_error path also wrote an audit entry; refresh history.
      queryClient.invalidateQueries({ queryKey: ["history"] });
    });
    // The connection itself failing (not a job_error message). The server cancels a
    // job whose stream drops, so the browser's automatic reconnect would only find
    // "no such job": stop here and say so instead of waiting on a job that is gone.
    es.addEventListener("error", () => {
      if (esRef.current !== es) return;
      es.close();
      esRef.current = null;
      dispatch({
        type: "JOB_ERROR",
        message:
          "Lost the connection to DevDoctor, so the cleanup was stopped. " +
          "Entries already cleaned stay cleaned; check History, then rescan.",
      });
      resetDashboardSummary();
      queryClient.invalidateQueries({ queryKey: ["history"] });
    });
  }, [queryClient, reviewToken]);

  const startJob = useCallback(async () => {
    // One start at a time: the server re-scans the selection before it answers,
    // and a second start would only be refused once that re-scan was done.
    if (startingRef.current) return;
    startingRef.current = true;
    dispatch({ type: "START_REQUESTED" });
    const ids = Array.from(enabledRef.current);
    // Dangerous entries start disabled. If the user explicitly enables one in
    // the review step, carry that consent to the backend instead of silently
    // asking the cleanup core to skip the selected entry.
    const allowDangerous = entriesRef.current.some(
      (entry) => entry.risk === "dangerous" && enabledRef.current.has(entry.id),
    );
    try {
      const res = await apiFetch<{ job_id: string }>("/clean/jobs", {
        method: "POST",
        body: JSON.stringify({
          entry_ids: ids,
          allow_dangerous: allowDangerous,
          review_token: reviewToken,
        }),
      });
      if (!mountedRef.current) {
        // The wizard closed during the re-scan. Nobody would answer this job's
        // prompts, and it would hold the only job slot until the app restarted.
        await apiFetch(`/clean/jobs/${res.job_id}/cancel`, { method: "POST" });
        return;
      }
      dispatch({ type: "START", jobId: res.job_id });
      openStream(res.job_id);
    } catch (err) {
      dispatch({ type: "START_FAILED", message: startErrorMessage(err, reviewToken) });
    } finally {
      startingRef.current = false;
    }
  }, [openStream, reviewToken]);

  const answerPrompt = useCallback(
    async (entry_id: string, choice: "y" | "n" | "a" | "s" | "q") => {
      const jobId = jobIdRef.current;
      if (!jobId) return;
      await apiFetch(`/clean/jobs/${jobId}/answer`, {
        method: "POST",
        body: JSON.stringify({ entry_id, choice }),
      });
      dispatch({ type: "PROMPT_ANSWERED", entry_id });
    },
    [],
  );

  const confirm = useCallback(async () => {
    const jobId = jobIdRef.current;
    if (!jobId) return;
    await apiFetch(`/clean/jobs/${jobId}/confirm`, {
      method: "POST",
      body: JSON.stringify({ confirmed: true }),
    });
  }, []);

  const cancel = useCallback(async () => {
    const jobId = jobIdRef.current;
    if (!jobId) return;
    await apiFetch(`/clean/jobs/${jobId}/cancel`, { method: "POST" });
  }, []);

  const toggleEnabled = useCallback((id: string, next: boolean) => {
    dispatch({ type: "TOGGLE_ENABLED", id, next });
  }, []);

  const close = useCallback(() => {
    esRef.current?.close();
    esRef.current = null;
    dispatch({ type: "CLOSE" });
  }, []);

  return { state, startJob, answerPrompt, confirm, cancel, toggleEnabled, close };
}
