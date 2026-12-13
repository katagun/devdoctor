import { useMemo } from "react";
import { useProviders } from "@/hooks/useProviders";
import { useScan } from "@/hooks/useScan";
import { useSelectedProviders } from "@/hooks/useSelectedProviders";
import { cadenceMs, useSettings } from "@/hooks/useSettings";
import { diskProviderParam, diskScanReady } from "@/lib/providerFilters";

// Keep Dashboard and Disk on the same query key and snapshot cadence (#104).
export function useDiskScan(providerOverride?: string) {
  const providers = useProviders();
  const { disabled } = useSelectedProviders();
  const { settings } = useSettings();
  const provider = useMemo(
    () => providerOverride ?? diskProviderParam(providers.data, disabled),
    [providerOverride, providers.data, disabled],
  );
  const ready = providerOverride !== undefined ||
    diskScanReady(providers.data, disabled, providers.isError);
  const staleTime = cadenceMs(settings.cadence);
  const scan = useScan({
    provider,
    staleTime,
    refetchOnMount: settings.cadence !== "manual",
    snapshotMinIntervalMs: staleTime,
    enabled: ready,
  });
  return { scan, provider, ready, settings };
}
