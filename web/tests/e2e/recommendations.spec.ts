import { expect, test, type APIRequestContext } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { CACHE_BYTES, CACHE_LABEL, PROJECT_PROVIDER, STORE_LABEL, cachePath, fixtureEnv } from "./fixture";

async function reviewPath(request: APIRequestContext, providers: string[]): Promise<string> {
  const response = await request.post("/api/clean/reviews", { data: { providers } });
  expect(response.status()).toBe(201);
  const { token } = await response.json();
  expect(token).toMatch(/^[A-Za-z0-9_-]{32}$/);
  return `/disk/review/${token}`;
}

test("opening and replaying a recommendation only opens the review", async ({ page, request }) => {
  const link = await reviewPath(request, [CACHE_LABEL, STORE_LABEL]);
  const jobWrites: string[] = [];
  page.on("request", (event) => {
    if (event.method() !== "GET" && event.url().includes("/api/clean/jobs")) jobWrites.push(event.url());
  });
  await page.goto(link);
  const review = page.getByRole("dialog", { name: "Cleanup review" });
  await expect(review.getByRole("heading", { name: "Review agent recommendations" })).toBeVisible();
  await expect(review.getByText("From a provider the agent suggested. Review this entry before selecting it.")).toHaveCount(2);
  await expect(review.getByText("Advice only", { exact: true })).toBeVisible();
  await expect(review.getByText(/prune .* with its tool/)).toBeVisible();
  await expect(review.getByRole("switch")).toHaveCount(1);
  await expect(review.getByRole("switch", { name: new RegExp(CACHE_LABEL) })).toBeChecked();

  await page.reload();
  await expect(review.getByRole("button", { name: "Continue to confirmation" })).toBeVisible();
  await review.getByRole("button", { name: "Close cleanup wizard" }).click();
  await expect(page).toHaveURL(/\/disk$/);
  expect(jobWrites).toEqual([]);
  expect(fs.statSync(cachePath()).size).toBe(CACHE_BYTES);
});

test("canceling the final confirmation leaves the recommended cache untouched", async ({ page, request }) => {
  await page.goto(await reviewPath(request, [CACHE_LABEL]));
  await page.getByRole("button", { name: "Continue to confirmation" }).click();
  await page.getByRole("button", { name: "[y]" }).click();
  await expect(page.getByRole("button", { name: "yes, execute" })).toBeVisible();
  expect(fs.statSync(cachePath()).size).toBe(CACHE_BYTES);
  await page.getByRole("button", { name: "cancel", exact: true }).click();
  await expect(page.getByText("Cleanup canceled.")).toBeVisible();
  expect(fs.statSync(cachePath()).size).toBe(CACHE_BYTES);
});

for (const change of ["changed", "missing"] as const) {
  test(`a ${change} recommendation is refused before confirmation`, async ({ page, request }) => {
    const original = fs.readFileSync(cachePath());
    const link = await reviewPath(request, [CACHE_LABEL]);
    try {
      await page.goto(link);
      const next = page.getByRole("button", { name: "Continue to confirmation" });
      await expect(next).toBeVisible();
      if (change === "missing") fs.unlinkSync(cachePath());
      else fs.appendFileSync(cachePath(), Buffer.alloc(CACHE_BYTES, 4));
      await next.click();

      await expect(page.getByRole("alert")).toContainText("The recommended entries changed.");
      await expect(page.getByRole("button", { name: "yes, execute" })).toHaveCount(0);
      if (change === "changed") expect(fs.statSync(cachePath()).size).toBe(CACHE_BYTES * 2);
    } finally {
      fs.writeFileSync(cachePath(), original);
    }
  });
}

test("an expired reference offers a way back to Disk", async ({ page }) => {
  await page.goto(`/disk/review/${"x".repeat(32)}`);
  await expect(page.getByRole("alert")).toContainText("Ask for a new link");
  await expect(page.getByRole("link", { name: "Open Disk", exact: true })).toHaveAttribute("href", "/disk");
  await expect(page.getByRole("button", { name: "Continue to confirmation" })).toHaveCount(0);
});

test("confirming a recommended prune refreshes only the affected provider", async ({ page, request }) => {
  const store = path.join(fixtureEnv().HOME, "pnpm-store");
  fs.mkdirSync(store);
  fs.writeFileSync(path.join(store, "kept.bin"), Buffer.alloc(4 * 1024 * 1024, 1));
  fs.writeFileSync(path.join(store, "prunable.bin"), Buffer.alloc(8 * 1024 * 1024, 2));
  try {
    await page.addInitScript(() => {
      const BrowserEventSource = window.EventSource;
      window.EventSource = class extends BrowserEventSource {
        constructor(url: string | URL, options?: EventSourceInit) {
          super(url, options);
          this.addEventListener("done", (event) => {
            const { provider_refresh } = JSON.parse((event as MessageEvent).data);
            document.documentElement.dataset.refreshedProviders = JSON.stringify(provider_refresh?.providers);
          });
        }
      };
    });
    await page.goto(await reviewPath(request, ["pnpm-store", PROJECT_PROVIDER]));
    await expect(page.getByText("Estimated reclaim Unknown")).toBeVisible();
    await expect(page.getByText("12.0M footprint")).toBeVisible();
    await page.getByRole("switch", { name: new RegExp(PROJECT_PROVIDER) }).click();
    const scanRequests: string[] = [];
    page.on("request", (event) => {
      if (/\/api\/(disk\/)?scan(\?|$)/.test(event.url())) scanRequests.push(event.url());
    });

    await page.getByRole("button", { name: "Continue to confirmation" }).click();
    await page.getByRole("button", { name: "[y]" }).click();
    await expect(page.getByRole("button", { name: "yes, execute" })).toBeVisible();
    expect(fs.existsSync(path.join(store, "prunable.bin"))).toBe(true);
    await page.getByRole("button", { name: "yes, execute" }).click();
    await expect(page.getByText(/Estimated reclaimed/)).toContainText("Unknown");
    await expect(page.getByText("Footprint after cleanup 4.0M")).toBeVisible();
    await expect(page.getByText("1 completed · 0 skipped · 0 failed")).toBeVisible();
    await expect(page.getByText(/Free space/)).toBeVisible();
    expect(fs.existsSync(path.join(store, "kept.bin"))).toBe(true);
    expect(fs.existsSync(path.join(store, "prunable.bin"))).toBe(false);
    expect(scanRequests).toEqual([]);
    await expect(page.locator("html")).toHaveAttribute("data-refreshed-providers", '["pnpm-store"]');
  } finally {
    fs.rmSync(store, { recursive: true, force: true });
  }
});
