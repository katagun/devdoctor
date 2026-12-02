import { describe, expect, it } from "vitest";
import { diskProviderParam, diskScanReady, NOTHING_ENABLED_PROVIDER } from "@/lib/providerFilters";

describe("diskProviderParam", () => {
  const providers = [{ name: "docker" }, { name: "uv-cache" }];

  it("keeps a scan unfiltered when only removed providers are disabled", () => {
    expect(diskProviderParam(providers, new Set(["retired-cache"]))).toBeUndefined();
  });

  it("filters only current providers and preserves the all-disabled case", () => {
    expect(diskProviderParam(providers, new Set(["docker", "retired-cache"]))).toBe("uv-cache");
    expect(diskProviderParam(providers, new Set(["docker", "uv-cache"]))).toBe(
      NOTHING_ENABLED_PROVIDER,
    );
  });
});

describe("diskScanReady", () => {
  it("is ready at once when nothing is disabled: the filter never depends on the list", () => {
    expect(diskScanReady(undefined, new Set())).toBe(true);
  });

  it("waits for the provider list when some are disabled", () => {
    expect(diskScanReady(undefined, new Set(["docker"]))).toBe(false);
  });

  it("is ready once the list has loaded", () => {
    expect(diskScanReady([{ name: "docker" }, { name: "uv-cache" }], new Set(["docker"]))).toBe(true);
  });

  it("opens when the provider list failed to load, so the page falls back to an unfiltered scan", () => {
    expect(diskScanReady(undefined, new Set(["docker"]), true)).toBe(true);
    expect(diskScanReady(undefined, new Set(["docker"]), false)).toBe(false);
  });
});
