import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { apiFetch, ApiError } from "@/api";
import { CleanupWizard } from "@/components/CleanupWizard";
import { toScanRow, type ScanResponseEntry } from "@/lib/scanRows";

interface Recommendation {
  providers: string[];
  entries: ScanResponseEntry[];
  partial: boolean;
}

export default function CleanupReview() {
  const { token = "" } = useParams();
  const navigate = useNavigate();
  const review = useQuery({
    queryKey: ["cleanup-review", token],
    queryFn: () => apiFetch<Recommendation>(`/clean/reviews/${encodeURIComponent(token)}`),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  if (review.data?.entries.length) {
    return (
      <CleanupWizard
        key={token}
        entries={review.data.entries.map(toScanRow)}
        recommendation={{ token, partial: review.data.partial }}
        onClose={() => navigate("/disk", { replace: true })}
      />
    );
  }

  const expired = review.error instanceof ApiError && review.error.code === "review_expired";
  return (
    <section className="p-6 space-y-3 text-sm">
      <h1 className="font-medium">Cleanup recommendation</h1>
      {review.isPending && <p role="status">Opening the local review…</p>}
      {review.error && (
        <p role="alert" className="text-risk-danger">
          {expired
            ? "This review link expired or belongs to a stopped DevDoctor session. Ask for a new link."
            : "Could not read this recommendation. Check that DevDoctor is running and reopen the link."}
        </p>
      )}
      {review.data && (
        <p>No entries were found for {review.data.providers.join(", ")}.
          {review.data.partial && " Some providers could not be fully scanned."}
        </p>
      )}
      <Link to="/disk" replace className="text-text-accent underline">Open Disk</Link>
    </section>
  );
}
