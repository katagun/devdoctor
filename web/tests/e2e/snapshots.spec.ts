import { expect, test } from "@playwright/test";
import { CACHE_LABEL, PROJECT_NAME, PROJECT_PROVIDER, autoSnapshots } from "./fixture";

test("a full scan writes an auto-snapshot and a filtered scan writes none (#103)", async ({
  page,
}) => {
  await page.goto("/disk");
  await expect(page.getByText(/e2e-sample-cache/).first()).toBeVisible();
  const afterFullScan = autoSnapshots();
  expect(afterFullScan.length).toBeGreaterThanOrEqual(1);

  // A provider-filtered scan is the one filter still answered by the server
  // (risk chips filter in the page); wait for its response before checking
  // that it wrote nothing.
  const filteredScan = page.waitForResponse(
    (response) =>
      /\/api\/(disk\/)?scan\?/.test(response.url()) && response.url().includes("provider="),
  );
  await page.goto(`/disk?provider=${PROJECT_PROVIDER}`);
  await filteredScan;
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
  await expect(page.getByText(/e2e-sample-cache/)).toHaveCount(0);
  expect(autoSnapshots()).toEqual(afterFullScan);

  await page.goto("/disk/snapshots");
  await expect(page.getByText("auto").first()).toBeVisible();
  await page.goto("/disk/history");
  await expect(page.getByRole("heading").first()).toBeVisible();
});

test("growth uses saved footprints and opens the provider on Disk", async ({ page }) => {
  const history = [3, 2, 1].map((day) => ({
    name: `day-${day}.json`,
    scanned_at: `2026-12-0${day}T10:00:00Z`,
    kind: "auto",
    hostname: "fixture",
    platform: "darwin",
    total_bytes: day * 1024,
    per_provider: [
      { name: PROJECT_PROVIDER, entries: 1, bytes: 42, footprint_bytes: day * 1024 },
    ],
  }));
  await page.route("**/api/snapshots", (route) => route.fulfill({ json: history }));
  const scans: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/(disk\/)?scan(\?|$)/.test(request.url())) scans.push(request.url());
  });
  await page.goto("/disk/snapshots");
  const growth = page.getByRole("region", { name: "Storage growth" });
  await expect(growth.getByText("+2.0K")).toBeVisible();
  await expect(growth.getByText("2 of 2")).toBeVisible();
  expect(scans).toEqual([]);
  await growth.getByRole("link", { name: PROJECT_PROVIDER }).click();
  await expect(page).toHaveURL(`/disk?provider=${PROJECT_PROVIDER}`);
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
});

test("a recurring cache with flat net growth links to a filtered scan", async ({ page }) => {
  const history = [8, 1, 6, 2, 8].map((size, i) => ({
    name: `cache-${i}.json`,
    scanned_at: `2026-12-0${i + 1}T10:00:00Z`,
    kind: "auto",
    hostname: "fixture",
    platform: "darwin",
    total_bytes: size * 1024 ** 2,
    per_provider: [
      { name: CACHE_LABEL, entries: 1, footprint_bytes: size * 1024 ** 2 },
    ],
  })).reverse();
  await page.route("**/api/snapshots", (route) => route.fulfill({ json: history }));
  await page.goto("/disk/snapshots");
  const region = page.getByRole("region", { name: "Recurring caches" });
  await expect(region.getByText("+6.0M")).toBeVisible();
  await expect(region.getByRole("cell", { name: "2", exact: true })).toBeVisible();
  await expect(page.getByText("Net growth")).toHaveCount(0);
  await region.getByRole("link", { name: CACHE_LABEL }).click();
  await expect(page).toHaveURL(`/disk?provider=${CACHE_LABEL}`);
  await expect(page.getByText(CACHE_LABEL).first()).toBeVisible();
});
