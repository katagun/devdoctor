import { useEffect, useId, useRef } from "react";
import { useMutation } from "@tanstack/react-query";
import { apiFetch, type components } from "@/api";
import { countNoun, humanBytes } from "@/lib/format";

type DuplicateReport = components["schemas"]["DuplicateReport"];

export function DuplicateFilesDialog({ onClose }: { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const search = useMutation({
    mutationFn: () => apiFetch<DuplicateReport>("/disk/duplicates", { cache: "no-store" }),
    gcTime: 0,
    retry: false,
  });

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-labelledby={title}
      onClose={onClose}
      className="m-auto max-h-[85vh] w-11/12 max-w-2xl overflow-y-auto rounded-lg border border-border bg-bg-elev-1 p-0 text-text shadow-xl backdrop:bg-bg/80"
    >
      <div className="space-y-4 px-5 py-4">
        <header className="space-y-2">
          <div className="flex items-center gap-3">
            <h2 id={title} className="text-sm font-semibold">Duplicate files</h2>
            <span className="text-[11px] text-risk-danger">Dangerous · review only</span>
          </div>
          <p className="text-xs leading-relaxed text-text-dim">
            Check files of 50 MB or more in personal folders and common project locations.
            DevDoctor reads matching-size files locally and skips common caches and dependency
            folders. You decide which copies to keep. Nothing is deleted.
          </p>
        </header>
        {search.isPending && (
          <p role="status" className="text-xs text-text-muted">
            Comparing files… Large files can take a while.
          </p>
        )}
        {search.isError && (
          <p role="alert" className="text-xs text-risk-danger">Could not compare files. Try again.</p>
        )}
        {search.data && <DuplicateResults report={search.data} />}
      </div>
      <form method="dialog" className="flex justify-end gap-2 border-t border-border px-5 py-3">
        <button type="submit" className="rounded border border-border px-3 py-1 text-xs hover:border-border-strong">
          Close
        </button>
        <button
          type="button"
          onClick={() => search.mutate()}
          disabled={search.isPending}
          className="rounded border border-btn-primary-bd bg-bg-elev-2 px-3 py-1 text-xs text-text-accent disabled:opacity-50"
        >
          {search.isPending ? "Comparing…" : search.data ? "Check again" : "Find duplicates"}
        </button>
      </form>
    </dialog>
  );
}

function DuplicateResults({ report }: { report: DuplicateReport }) {
  return (
    <section aria-label="Duplicate results" className="space-y-3 text-xs">
      {report.groups.length > 0 ? (
        <>
          <div className="space-y-1">
            <p className="font-medium">
              {countNoun(report.groups.length, "group")} · {humanBytes(report.repeated_bytes)} repeated
            </p>
            <p className="text-text-dim">
              Repeated bytes count copies beyond one per group. Shared storage can reduce actual savings.
            </p>
          </div>
          <ul className="space-y-2">
            {report.groups.map((group) => (
              <li key={group.paths[0]} className="rounded border border-border px-3 py-2">
                <div className="flex justify-between gap-3 tabular-nums">
                  <span>{group.paths.length} copies · {humanBytes(group.size_bytes)} each</span>
                  <span className="text-text-dim">{humanBytes(group.repeated_bytes)} repeated</span>
                </div>
                <ul className="mt-2 space-y-1 font-mono text-[11px] text-text-muted">
                  {group.paths.map((path) => (
                    <li key={path} className="whitespace-pre-wrap break-all"><bdi>{path}</bdi></li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p>No exact duplicates found among the files checked.</p>
      )}
      <p className="text-[11px] text-text-muted">
        {countNoun(report.files_hashed, "file")} hashed · {countNoun(report.skipped, "path")} skipped
      </p>
    </section>
  );
}
