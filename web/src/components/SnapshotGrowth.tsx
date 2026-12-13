import { Link } from "react-router-dom";
import { ArrowUpRight } from "lucide-react";
import type { SnapshotMeta } from "@/hooks/useSnapshots";
import { diskProviderHref } from "@/lib/dashboard";
import { formatAbsTime, humanBytes } from "@/lib/format";
import { snapshotGrowth } from "@/lib/snapshotGrowth";

export function SnapshotGrowth({ snapshots }: { snapshots: SnapshotMeta[] }) {
  const growth = snapshotGrowth(snapshots);
  if (!growth) return null;
  const { recent, rows } = growth;
  const first = recent[0];
  const last = recent[recent.length - 1];
  return (
    <section aria-label="Storage growth" className="max-w-3xl p-6 space-y-4">
      <div>
        <h2 className="text-text text-[14px] font-medium">Storage growth</h2>
        <p className="mt-1 text-text-dim">
          {recent.length} snapshots on {last.hostname} · {formatAbsTime(first.scanned_at)} – {formatAbsTime(last.scanned_at)}
        </p>
      </div>
      <table className="w-full text-left tabular-nums">
        <thead className="text-[10px] text-text-muted">
          <tr>
            <th className="py-2 font-normal">Provider</th>
            <th className="px-3 font-normal">Trend</th>
            <th className="px-3 text-right font-normal">Increases</th>
            <th className="px-3 text-right font-normal">Latest size</th>
            <th className="text-right font-normal">Net growth</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ name, samples, growth, increases }) => {
            const peak = Math.max(...samples);
            return (
              <tr key={name} className="border-y border-border-subtle">
                <th scope="row" className="py-3 pr-1 font-medium">
                  <Link
                    to={diskProviderHref(name)}
                    title={`Scan ${name} now`}
                    className="text-text hover:underline"
                  >
                    {name}<ArrowUpRight aria-hidden className="ml-1 inline size-3 text-text-muted" />
                  </Link>
                </th>
                <td className="px-3">
                  <div
                    role="img"
                    aria-label={`Footprint from oldest to newest: ${samples.map(humanBytes).join(", ")}`}
                    className="flex items-end gap-0.5 h-6"
                  >
                    {samples.map((size, i) => (
                      <span
                        key={recent[i].name}
                        className="w-1.5 rounded-sm bg-risk-reclaim"
                        style={{ height: `${Math.max(4, 100 * size / peak)}%` }}
                        title={`${formatAbsTime(recent[i].scanned_at)} · ${humanBytes(size)}`}
                      />
                    ))}
                  </div>
                </td>
                <td className="px-3 text-right text-text-dim">{increases} of {samples.length - 1}</td>
                <td className="px-3 text-right text-text">{humanBytes(samples[samples.length - 1])}</td>
                <td className="text-right font-medium text-risk-reclaim">+{humanBytes(growth)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="text-text-dim leading-relaxed">
        Shows the largest increases in disk footprint among providers measured in every snapshot.
        Each chart uses its own scale. Open a provider to scan its current files.
      </p>
    </section>
  );
}
