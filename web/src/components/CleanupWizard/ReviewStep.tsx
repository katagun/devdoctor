import { AlertTriangle, LoaderCircle, Play } from "lucide-react";
import { NavIcon } from "@/components/NavIcon";
import { RiskBadge } from "@/components/RiskBadge";
import { ProviderIcon } from "@/components/ProviderIcon";
import { formatReclaimEstimate, humanBytes, parseRecipeHint } from "@/lib/format";
import { useWizardContext } from "./CleanupWizardState";

export function ReviewStep({ recommendation }: { recommendation?: { partial: boolean } } = {}) {
  const { state, toggleEnabled, startJob } = useWizardContext();
  const reviewable = state.entries.filter((entry) =>
    !entry.advice && (!recommendation || entry.risk !== "dangerous"),
  );
  const enabledEntries = reviewable.filter((entry) => state.enabled.has(entry.id));
  const estimate = formatReclaimEstimate(
    enabledEntries.reduce((sum, entry) => sum + (entry.reclaimable_bytes ?? 0), 0),
    enabledEntries.some((entry) => entry.reclaimable_bytes === null),
  );

  return (
    <div className="flex flex-col h-full font-mono text-[11px]">
      <div className="flex-1 overflow-auto p-4 space-y-2">
        {recommendation && (
          <div className="space-y-1 mb-3">
            <h1 className="text-sm font-medium">Review agent recommendations</h1>
            <p className="text-text-dim">Review the suggested items and choose what to take to confirmation.</p>
            {recommendation.partial && <p className="text-risk-reclaim">Some providers could not be fully scanned.</p>}
          </div>
        )}
        {state.entries.map((e) => {
          const on = state.enabled.has(e.id);
          const guidanceOnly = Boolean(e.advice) || Boolean(recommendation && e.risk === "dangerous");
          return (
            <div
              key={e.id}
              className={`border border-border rounded p-3 bg-bg-elev-1 ${
                e.risk === "dangerous" ? "border-border-danger" : ""
              }`}
            >
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-text font-medium text-[12px] flex items-center gap-1">
                    <ProviderIcon slug={e.provider} size={12} className="shrink-0" />
                    <span>
                      {e.provider} / {e.label}
                    </span>
                  </div>
                  <div className="text-text-muted mt-0.5 break-all">{e.path}</div>
                  {recommendation && (
                    <p className="text-text-dim mt-1">
                      From a provider the agent suggested. Review this entry before selecting it.
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-3">
                  <RiskBadge risk={e.risk} />
                  <span className="font-medium text-[12px]">
                    {e.footprint_bytes === null
                      ? "not measured"
                      : `${humanBytes(e.size_bytes)} footprint`}
                  </span>
                  {guidanceOnly ? (
                    <span className="text-risk-reclaim">{e.advice ? "Advice only" : "Manual review"}</span>
                  ) : (
                    <>
                      {recommendation && (
                        <span className="text-text-dim">Estimated reclaim {formatReclaimEstimate(
                          e.reclaimable_bytes ?? 0, e.reclaimable_bytes === null,
                        )}</span>
                      )}
                      <button
                        type="button"
                        role="switch"
                        aria-checked={on}
                        aria-label={`Include ${e.provider} ${e.label}`}
                        onClick={() => toggleEnabled(e.id, !on)}
                        disabled={state.starting}
                        className={`w-[30px] h-[16px] rounded-full relative disabled:opacity-50 ${
                          on ? "bg-btn-primary-to" : "bg-bg-control-off"
                        }`}
                      >
                        <span
                          className={`absolute top-[2px] w-[12px] h-[12px] rounded-full bg-white transition-all ${
                            on ? "right-[2px]" : "left-[2px] bg-text-muted"
                          }`}
                        />
                      </button>
                    </>
                  )}
                </div>
              </div>
              {(() => {
                const hint = parseRecipeHint(e.recipeHint);
                if (hint.kind === "command" && !guidanceOnly) {
                  return (
                    <div className="bg-bg-code border border-bg-safe-tint rounded px-2.5 py-1.5 mt-2 text-risk-safe text-[10.5px] break-all">
                      <span className="inline-flex items-center gap-1.5">
                        <NavIcon icon={Play} size={12} />
                        <span>{hint.text}</span>
                      </span>
                    </div>
                  );
                }
                return (
                  <div className="bg-bg-code border border-border rounded px-3 py-2 mt-2 text-[10.5px] leading-relaxed">
                    <div className="text-risk-reclaim text-[9px] uppercase tracking-widest mb-1.5">
                      {guidanceOnly && !e.advice ? "review manually" : "advice"}
                    </div>
                    <ul className="space-y-1 text-text-dim">
                      {(e.advice ?? (hint.kind === "advice" ? hint.sentences :
                        ["Open Disk to review this entry and its risk."])).map((s, i) => (
                        <li key={i} className="flex gap-2">
                          <span className="text-text-muted shrink-0">·</span>
                          <span className="break-words">{s}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })()}
              {e.risk === "dangerous" && !on && !guidanceOnly && (
                <div className="text-risk-danger text-[10px] mt-1.5 pl-2 border-l-2 border-risk-danger">
                  <span className="inline-flex items-center gap-1.5">
                    <NavIcon icon={AlertTriangle} size={12} />
                    <span>
                      Dangerous providers are off by default. Enable only if you understand the consequence.
                    </span>
                  </span>
                </div>
              )}
            </div>
          );
        })}
      </div>
      {state.startError && (
        <div
          role="alert"
          className="px-4 py-2 border-t border-border text-risk-danger inline-flex items-center gap-1.5"
        >
          <NavIcon icon={AlertTriangle} size={12} />
          <span>{state.startError}</span>
        </div>
      )}
      <div className="px-4 py-3 bg-bg-elev-2 border-t border-border flex items-center justify-between gap-3">
        {state.starting ? (
          <span className="text-text-dim">
            Checking the selection on disk before anything is deleted. Large folders
            such as node_modules can take a few minutes.
          </span>
        ) : (
          <span className="text-text-dim">
            <b className="text-text">
              {state.enabled.size} of {reviewable.length}
            </b>{" "}
            enabled · <b className="text-risk-safe">{estimate}</b>{" "}
            estimated reclaimable
          </span>
        )}
        <button
          onClick={startJob}
          disabled={state.enabled.size === 0 || state.starting}
          aria-busy={state.starting}
          className="shrink-0 bg-gradient-to-b from-btn-primary-from to-btn-primary-to text-btn-primary-fg px-4 py-1.5 rounded border border-btn-primary-bd font-medium text-[11px] disabled:opacity-50"
        >
          {state.starting ? (
            <span className="inline-flex items-center gap-1.5">
              <LoaderCircle aria-hidden="true" size={12} strokeWidth={1.75} className="animate-spin" />
              checking…
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <NavIcon icon={Play} size={12} />
              {recommendation ? "Continue to confirmation" : "execute"}
            </span>
          )}
        </button>
      </div>
    </div>
  );
}
