import { useCallback, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { ChevronDown, ChevronRight, LoaderCircle, Play, RefreshCw } from "lucide-react";
import { CacheTable, type CacheTableRow } from "@/components/CacheTable";
import { CleanupWizard } from "@/components/CleanupWizard";
import { ColumnsPicker } from "@/components/ColumnsPicker";
import { DiskCoverageDialog } from "@/components/DiskCoverageDialog";
import { DiskPageHeader } from "@/components/DiskPageHeader";
import { DomainToolTabs } from "@/components/DomainToolTabs";
import { SparklineBar } from "@/components/SparklineBar";
import { NavIcon } from "@/components/NavIcon";
import { ScanProgressLine } from "@/components/ScanProgressLine";
import { useScan } from "@/hooks/useScan";
import { useProviders } from "@/hooks/useProviders";
import { useScanProgress } from "@/hooks/useScanProgress";
import { useSelectedProviders } from "@/hooks/useSelectedProviders";
import { cadenceMs, useSettings } from "@/hooks/useSettings";
import { useCountdown } from "@/hooks/useCountdown";
import { useScanETA } from "@/hooks/useScanETA";
import { countNoun, humanBytes, RiskValue, timeAgo } from "@/lib/format";
import { diskProviderParam, diskScanReady } from "@/lib/providerFilters";
import { filterByAge, filterByRisk, formatCoverage, partitionByMinSize } from "@/lib/scanRows";

const NO_ROWS: CacheTableRow[] = [];

const RISK_CHIPS: Array<{ key: string; label: string; risks: RiskValue[] }> = [
  { key: "all", label: "all", risks: [] },
  { key: "safe", label: "safe", risks: ["safe"] },
  { key: "reclaim", label: "reclaim", risks: ["reclaimable"] },
  { key: "danger", label: "danger", risks: ["dangerous"] },
];

// The web form of `scan --older-than`: an entry is as young as the youngest
// thing it deletes, and one of unknown age is left out while a chip is active.
const AGE_CHIPS: Array<{ key: string; label: string; minDays: number }> = [
  { key: "any", label: "any age", minDays: 0 },
  { key: "30d", label: "30d+", minDays: 30 },
  { key: "90d", label: "90d+", minDays: 90 },
  { key: "6mo", label: "6mo+", minDays: 182 },
  { key: "1y", label: "1y+", minDays: 365 },
];

function chipClass(active: boolean): string {
  return `px-2.5 py-[3px] rounded text-[10px] font-mono border ${
    active
      ? "border-btn-primary-bd bg-bg-safe-tint text-risk-safe"
      : "border-border bg-bg-elev-1 text-text-dim hover:text-text"
  }`;
}

export default function Scan() {
  const [searchParams] = useSearchParams();
  const providerQuery = searchParams.get("provider")?.trim() || undefined;
  const [activeChip, setActiveChip] = useState<string>("all");
  // Risk chips narrow the rows already loaded; only provider changes rescan (#104).
  const chipRisks = useMemo(
    () => RISK_CHIPS.find((c) => c.key === activeChip)?.risks ?? [],
    [activeChip],
  );
  const [activeAge, setActiveAge] = useState<string>("any");
  const minAgeDays = AGE_CHIPS.find((c) => c.key === activeAge)?.minDays ?? 0;

  const { data: providers, isError: providersFailed } = useProviders();
  const { disabled } = useSelectedProviders();
  const providerParam = useMemo(
    () => diskProviderParam(providers, disabled),
    [providers, disabled],
  );
  const effectiveProviderParam = providerQuery ?? providerParam;
  const scanReady =
    providerQuery !== undefined || diskScanReady(providers, disabled, providersFailed);

  const { settings } = useSettings();
  const staleTime = cadenceMs(settings.cadence);
  const manualOnly = settings.cadence === "manual";

  const { data, isLoading, error, refetch, isFetching } = useScan({
    provider: effectiveProviderParam,
    staleTime,
    refetchOnMount: !manualOnly,
    snapshotMinIntervalMs: staleTime,
    enabled: scanReady,
  });

  const eta = useScanETA();
  const remainingMs = useCountdown(eta?.etaMs ?? null, isFetching);
  const progress = useScanProgress(isFetching);

  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [wizardOpen, setWizardOpen] = useState(false);
  const [showHiddenRows, setShowHiddenRows] = useState(false);
  const [coverageOpen, setCoverageOpen] = useState(false);

  const allRows = data?.rows ?? NO_ROWS;
  const riskRows = useMemo(
    () => filterByAge(filterByRisk(allRows, chipRisks), minAgeDays),
    [allRows, chipRisks, minAgeDays],
  );
  const coverageLine = formatCoverage(data?.coverage);
  const { visibleRows, hiddenRows, hiddenBytes, visibleBytes } = useMemo(
    () => partitionByMinSize(riskRows, settings.minSizeBytes),
    [riskRows, settings.minSizeBytes],
  );

  const displayedRows = showHiddenRows ? riskRows : visibleRows;
  const selectedRows = displayedRows.filter((r) => !r.advice && selected.has(r.id));
  const totalSelected = useMemo(
    () => selectedRows.reduce((a, b) => a + (b.reclaimable_bytes ?? 0), 0),
    [selectedRows],
  );
  const unknownSelected = selectedRows.filter(
    (row) => row.reclaimable_bytes === null,
  ).length;

  // Stable identity so the memoised CacheTable rows don't all re-render when an
  // unrelated bit of Scan state changes; pairs with virtualization to keep large
  // scans responsive.
  const toggle = useCallback((id: string, next: boolean) => {
    setSelected((prev) => {
      const copy = new Set(prev);
      if (next) copy.add(id);
      else copy.delete(id);
      return copy;
    });
  }, []);

  return (
    <div className="flex flex-col h-screen">
      <DiskPageHeader>
        <span>
          <b className="text-text">~{humanBytes(data?.totalBytes ?? 0)}</b>{" "}
          estimated reclaimable
        </span>
        <SparklineBar heights={[20, 35, 45, 58, 70, 82, 92, 85]} />
        <span>
          <b className="text-text">{allRows.length}</b> caches
        </span>
        {providerQuery && (
          <span className="inline-flex items-center gap-2 text-risk-reclaim">
            provider <b className="text-text">{providerQuery}</b>
            <Link
              to="/disk"
              className="px-1.5 py-px rounded border border-border text-text-dim hover:text-text"
            >
              clear
            </Link>
          </span>
        )}
      </DiskPageHeader>
      <DomainToolTabs domain="disk" />
      <div className="px-4 py-2.5 border-b border-border flex gap-2 items-center flex-wrap">
        <div role="group" aria-label="risk" className="flex gap-2 items-center">
          {RISK_CHIPS.map((chip) => (
            <button
              key={chip.key}
              onClick={() => setActiveChip(chip.key)}
              aria-pressed={activeChip === chip.key}
              className={chipClass(activeChip === chip.key)}
            >
              {chip.label}
            </button>
          ))}
        </div>
        <span className="text-text-muted font-mono text-[10px]" aria-hidden="true">
          ·
        </span>
        <div role="group" aria-label="untouched for" className="flex gap-2 items-center">
          <span className="font-mono text-[10px] text-text-muted">untouched</span>
          {AGE_CHIPS.map((chip) => (
            <button
              key={chip.key}
              onClick={() => setActiveAge(chip.key)}
              aria-pressed={activeAge === chip.key}
              className={chipClass(activeAge === chip.key)}
            >
              {chip.label}
            </button>
          ))}
        </div>

        <div className="ml-auto flex items-center gap-3 font-mono text-[10px] text-text-dim">
          <ColumnsPicker />
          {data?.scannedAt && (
            <span title={data.scannedAt}>
              scanned {timeAgo(data.scannedAt)}
            </span>
          )}
          <button
            onClick={() => refetch().then(() => queryClient.invalidateQueries({ queryKey: ["disk-usage"] }))}
            disabled={isFetching}
            className={`px-2.5 py-[3px] rounded text-[10px] font-mono border transition-colors ${
              isFetching
                ? "border-border text-text-muted cursor-wait"
                : "border-border text-text-dim hover:text-text hover:border-risk-reclaim"
            }`}
          >
            {isFetching ? (
              <span className="flex items-center gap-1.5">
                <LoaderCircle
                  aria-hidden="true"
                  size={12}
                  strokeWidth={1.75}
                  className="animate-spin"
                />
                rescanning…
                <ScanProgressLine progress={progress} remainingMs={remainingMs} />
              </span>
            ) : (
              <span className="inline-flex items-center gap-1.5">
                <NavIcon icon={RefreshCw} size={12} />
                rescan now
              </span>
            )}
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-auto">
        {error && <div className="p-8 text-risk-danger font-mono text-sm">Error loading scan: {String(error)}</div>}
        {(isLoading || !scanReady) && (
          <div className="p-8 text-text-muted font-mono text-sm animate-pulse">
            scanning…
            <ScanProgressLine progress={progress} remainingMs={remainingMs} bar />
          </div>
        )}
        {!isLoading && scanReady && !error && (
          <CacheTable
            rows={displayedRows}
            selected={selected}
            onToggle={toggle}
            density={settings.density}
            emptyLabel={
              activeChip !== "all" || activeAge !== "any"
                ? "(no entries match the chips above)"
                : undefined
            }
          />
        )}
      </div>

      {/* Pinned totals row — always visible above the action bar, independent of scroll. */}
      <div className="px-4 py-2 border-t border-border bg-bg-elev-1 font-mono text-[11px] flex items-center justify-between gap-4 shrink-0">
        <div className="order-last flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
          {coverageLine && (
            <span className="text-text-muted" title="footprint of every entry against the volume's used space">
              {coverageLine}
            </span>
          )}
          <button
            type="button"
            aria-haspopup="dialog"
            onClick={() => setCoverageOpen(true)}
            className="rounded border border-border px-2 py-0.5 text-text-accent hover:border-border-strong hover:bg-bg-elev-2"
          >
            Coverage details
          </button>
        </div>
        <span className="text-text-dim">
          <b className="text-text">
            {displayedRows.length}
          </b>{" "}
          shown ·{" "}
          <b className="text-text tabular-nums">
            {humanBytes(showHiddenRows ? visibleBytes + hiddenBytes : visibleBytes)}
          </b>
          {hiddenRows.length > 0 && (
            <>
              <span className="text-text-muted"> · </span>
              <button
                type="button"
                onClick={() => setShowHiddenRows((s) => !s)}
                aria-expanded={showHiddenRows}
                className="inline-flex items-center gap-1 text-text-muted hover:text-text underline-offset-2 hover:underline"
              >
                <NavIcon icon={showHiddenRows ? ChevronDown : ChevronRight} size={12} />
                <span>
                  +{hiddenRows.length} under {humanBytes(settings.minSizeBytes)} totalling{" "}
                  <span className="tabular-nums">{humanBytes(hiddenBytes)}</span>
                </span>
              </button>
            </>
          )}
        </span>
      </div>

      <div className="px-4 py-3 bg-bg-elev-1 border-t border-border flex justify-between items-center">
        <span className="font-mono text-[11px] text-text-dim">
          {selectedRows.length} selected ·{" "}
          <b className="text-text">~{humanBytes(totalSelected)}</b> estimated reclaimable
          {unknownSelected > 0 ? ` + ${unknownSelected} unknown` : ""}
        </span>
        <button
          disabled={selectedRows.length === 0}
          onClick={() => setWizardOpen(true)}
          className={
            selectedRows.length === 0
              ? "bg-bg-elev-2 text-text-muted px-4 py-1.5 rounded border border-border font-medium text-[11px] cursor-not-allowed"
              : "bg-gradient-to-b from-btn-primary-from to-btn-primary-to text-btn-primary-fg px-4 py-1.5 rounded border border-btn-primary-bd font-medium text-[11px]"
          }
        >
          <span className="inline-flex items-center gap-1.5">
            <NavIcon icon={Play} size={12} />
            clean up {selectedRows.length > 0 ? countNoun(selectedRows.length, "item") : ""}
          </span>
        </button>
      </div>
      {coverageOpen && <DiskCoverageDialog onClose={() => setCoverageOpen(false)} />}
      {wizardOpen && (
        <CleanupWizard
          entries={selectedRows}
          onClose={() => setWizardOpen(false)}
          onSuccess={(results) => {
            // Drop only the entries that actually got cleaned so a retry of
            // failed/skipped ones keeps its selection intact.
            const cleaned = new Set(
              results.filter((r) => r.status === "ok").map((r) => r.entry_id),
            );
            if (cleaned.size === 0) return;
            setSelected((prev) => {
              const next = new Set(prev);
              for (const id of cleaned) next.delete(id);
              return next;
            });
          }}
        />
      )}
    </div>
  );
}
