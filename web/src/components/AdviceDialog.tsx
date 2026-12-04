import { useEffect, useId, useRef } from "react";
import type { CacheTableRow } from "./CacheTable";

export function AdviceDialog({ row, onClose }: { row: CacheTableRow; onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto max-h-[85vh] w-11/12 max-w-lg overflow-y-auto rounded-lg border border-border bg-bg-elev-1 p-0 text-text shadow-xl backdrop:bg-bg/80"
    >
      <div className="space-y-3 px-5 py-4">
        <h2 id={titleId} className="text-sm font-semibold">Advice</h2>
        <div className="font-mono text-[11px]">
          <p className="text-text-accent">{row.provider}</p>
          <p className="break-all text-text-muted">{row.path === "—" ? row.label : row.path}</p>
        </div>
        <div className="space-y-2 text-xs leading-relaxed">
          {row.advice?.map((message, index) => (
            <p key={`${index}:${message}`} className="whitespace-pre-wrap break-words">{message}</p>
          ))}
        </div>
      </div>
      <form method="dialog" className="flex justify-end border-t border-border px-5 py-3">
        <button className="rounded border border-border bg-bg-elev-2 px-3 py-1 text-xs hover:border-border-strong">
          Close
        </button>
      </form>
    </dialog>
  );
}
