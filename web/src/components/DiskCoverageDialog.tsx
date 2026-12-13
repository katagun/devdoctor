import { useEffect, useId, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch, type components } from "@/api";
import { countNoun, humanBytes } from "@/lib/format";
import { formatCoverage } from "@/lib/scanRows";

type DiskCoverage = components["schemas"]["DiskCoverageInfo"];

export function DiskCoverageDialog({ onClose }: { onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const { data, isPending, isError, isFetching, refetch } = useQuery({
    queryKey: ["disk-coverage"],
    queryFn: () => apiFetch<DiskCoverage | null>("/disk/coverage"),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    gcTime: 0,
  });

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto max-h-[85vh] w-11/12 max-w-2xl overflow-y-auto rounded-lg border border-border bg-bg-elev-1 p-0 text-text shadow-xl backdrop:bg-bg/80"
    >
      <div className="space-y-4 px-5 py-4">
        <div className="space-y-1">
          <h2 id={titleId} className="text-sm font-semibold">Coverage details</h2>
          <p className="text-xs text-text-dim">
            This read-only scan measures your home folder using all available providers.
          </p>
        </div>
        {isPending || isFetching ? (
          <p role="status" className="text-xs text-text-muted">Measuring coverage…</p>
        ) : isError || data === null ? (
          <div className="space-y-2">
            <p role="alert" className="text-xs text-risk-danger">
              {isError ? "Could not load coverage details." : "Coverage is unavailable for this volume."}
            </p>
            <button
              type="button"
              onClick={() => void refetch()}
              className="rounded border border-border bg-bg-elev-2 px-3 py-1 text-xs hover:border-border-strong"
            >
              Try again
            </button>
          </div>
        ) : data ? (
          <CoverageResults data={data} />
        ) : null}
      </div>
      <form method="dialog" className="flex justify-end border-t border-border px-5 py-3">
        <button type="submit" className="rounded border border-border bg-bg-elev-2 px-3 py-1 text-xs hover:border-border-strong">
          Close
        </button>
      </form>
    </dialog>
  );
}

function CoverageResults({ data }: { data: DiskCoverage }) {
  const summary = formatCoverage({
    usedBytes: data.used_bytes,
    classifiedBytes: data.classified_bytes,
    ratio: data.ratio,
  });
  return (
    <>
      {summary && <p className="font-mono text-[11px] text-text-muted">{summary}</p>}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">Largest unclassified directories</h3>
        {data.unclassified.length ? (
          <ul className="divide-y divide-border rounded border border-border text-xs">
            {data.unclassified.map((row) => (
              <li key={row.path} className="flex items-start justify-between gap-4 px-3 py-2">
                <div className="min-w-0">
                  <code className="break-all">{row.path}</code>
                  {row.files_only && (
                    <p className="text-[11px] text-text-muted">Files directly in this directory</p>
                  )}
                </div>
                <span className="shrink-0 font-mono tabular-nums">{humanBytes(row.bytes)}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-text-dim">No unclassified directories were measured.</p>
        )}
      </section>
      <section className="space-y-2 border-t border-border pt-3">
        <h3 className="text-xs font-semibold">Skipped or unreadable paths</h3>
        {data.skipped > 0 ? (
          <>
            <p className="text-xs text-text-dim">
              {countNoun(data.skipped, "path")} skipped. These paths were unreadable or disappeared during the scan.
            </p>
            {data.skipped_paths.length > 0 && (
              <>
                {data.skipped_paths.length < data.skipped && (
                  <p className="text-[11px] text-text-muted">Showing {data.skipped_paths.length} of {data.skipped}.</p>
                )}
                <ul className="space-y-1 font-mono text-[11px] text-text-muted">
                  {data.skipped_paths.map((path) => <li key={path} className="break-all">{path}</li>)}
                </ul>
              </>
            )}
          </>
        ) : (
          <p className="text-xs text-text-dim">No paths were skipped during the home folder scan.</p>
        )}
      </section>
    </>
  );
}
