import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {
  CACHE_LABEL,
  NODE_MODULES_BYTES,
  PROJECT_NAME,
  PROJECT_PROVIDER,
  STORE_LABEL,
  cachePath,
  fixtureEnv,
  nodeModulesPath,
} from "./fixture";

test("the scan lists the fixture entries", async ({ page }) => {
  await page.goto("/disk");
  await expect(page.getByText(CACHE_LABEL).first()).toBeVisible();
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
  await expect(page.getByText(STORE_LABEL).first()).toBeVisible();
});

test("coverage opens on demand and separates unclassified and skipped paths", async ({ page }) => {
  const requests: string[] = [];
  await page.route("**/api/disk/coverage", async (route) => {
    requests.push(route.request().method());
    await route.fulfill({
      json: {
        classified_bytes: 20_480,
        used_bytes: 102_400,
        ratio: 0.2,
        unclassified: [
          { path: "/fixture/largest", bytes: 8192, files_only: false },
          { path: "/fixture/loose", bytes: 4096, files_only: true },
        ],
        skipped: 3,
        skipped_paths: ["/fixture/unreadable"],
      },
    });
  });
  await page.goto("/disk");
  await expect(page.getByText(CACHE_LABEL).first()).toBeVisible();
  expect(requests).toEqual([]);

  const open = page.getByRole("button", { name: "Coverage details" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "Coverage details" });
  const measured = dialog.getByRole("heading", { name: "Largest unclassified directories" }).locator("..");
  await expect(measured.getByRole("listitem")).toHaveText([
    "/fixture/largest8.0K",
    "/fixture/looseFiles directly in this directory4.0K",
  ]);
  const skipped = dialog.getByRole("heading", { name: "Skipped or unreadable paths" }).locator("..");
  await expect(skipped.getByText(/3 paths skipped/)).toBeVisible();
  await expect(skipped.getByText("Showing 1 of 3.")).toBeVisible();
  await expect(skipped.getByText("/fixture/unreadable")).toBeVisible();
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await expect(dialog.getByRole("button", { name: /clean up|execute/i })).toHaveCount(0);
  expect(requests).toEqual(["GET"]);

  await dialog.getByRole("button", { name: "Close" }).click();
  await expect(open).toBeFocused();
  await expect(page.getByText(/^0 selected/)).toBeVisible();
});

test("advice-only rows show their guidance outside cleanup selection", async ({ page }) => {
  await page.goto("/disk");
  const viewAdvice = page.getByRole("button", { name: new RegExp(`^View advice for ${STORE_LABEL} `) });
  await expect(viewAdvice).toBeVisible();
  await expect(page.getByRole("checkbox", { name: new RegExp(`^select ${STORE_LABEL} `) })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "clean up", exact: true })).toBeDisabled();

  await viewAdvice.click();
  const dialog = page.getByRole("dialog", { name: "Advice" });
  await expect(dialog.getByText(/prune .* with its tool/)).toBeVisible();
  await expect(dialog.getByRole("button", { name: "execute", exact: true })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(viewAdvice).toBeFocused();

  await page.getByRole("checkbox", { name: new RegExp(`^select ${CACHE_LABEL} `) }).check();
  await page.getByRole("button", { name: "clean up 1 item", exact: true }).click();
  await expect(page.getByRole("button", { name: "execute", exact: true })).toBeEnabled();
  await expect(page.getByText(new RegExp(`${STORE_LABEL} /`))).toHaveCount(0);
});

test("the safe chip narrows the table without another scan (#104)", async ({ page }) => {
  await page.goto("/disk");
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
  const scans: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/(disk\/)?scan(\?|$)/.test(request.url())) scans.push(request.url());
  });

  await page.getByRole("button", { name: "safe", exact: true }).click();

  await expect(page.getByText(CACHE_LABEL).first()).toBeVisible();
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toHaveCount(0);
  // The header still describes the whole scan.
  await expect(page.locator("header").getByText(/3 caches/)).toBeVisible();
  expect(scans).toEqual([]);
});

test("selecting one row reads 'clean up 1 item' and the review step runs nothing", async ({
  page,
}) => {
  await page.goto("/disk");
  // Rows are virtualised divs; the row checkbox is labelled "select <provider> <label>".
  const rowCheckbox = page.getByRole("checkbox", { name: new RegExp(`^select ${CACHE_LABEL} `) });
  await expect(rowCheckbox).toBeVisible();

  await rowCheckbox.check();
  const cleanUp = page.getByRole("button", { name: /^clean up 1 item$/ });
  await expect(cleanUp).toBeVisible();

  await cleanUp.click();
  // The wizard opens on its review step: the execute button is offered, not pressed.
  const close = page.getByRole("button", { name: "Close cleanup wizard" });
  await expect(close).toBeVisible();
  await expect(page.getByRole("button", { name: "execute", exact: true })).toBeEnabled();
  await close.click();
  await expect(close).toHaveCount(0);

  expect(fs.existsSync(cachePath())).toBe(true);
  expect(fs.existsSync(nodeModulesPath())).toBe(true);
});

test("expanded below-cutoff rows can be selected for cleanup review", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("devdoctor.settings.v1", JSON.stringify({ minSizeBytes: 10_000_000 }));
  });
  await page.goto(`/disk?provider=${CACHE_LABEL}`);
  const smallItems = page.getByRole("button", { name: /^\+1 under / });
  const checkbox = page.getByRole("checkbox", { name: new RegExp(`^select ${CACHE_LABEL} `) });
  await smallItems.click();
  await checkbox.check();
  await expect(page.getByText(/^1 selected/)).toBeVisible();
  await expect(page.getByRole("button", { name: "clean up 1 item" })).toBeEnabled();

  await smallItems.click();
  await expect(checkbox).toHaveCount(0);
  await expect(page.getByRole("button", { name: "clean up", exact: true })).toBeDisabled();
  await smallItems.click();
  await expect(checkbox).toBeChecked();
  await page.getByRole("button", { name: "clean up 1 item" }).click();
  await expect(page.getByRole("button", { name: "Close cleanup wizard" })).toBeVisible();
  expect(fs.existsSync(cachePath())).toBe(true);
});

test("the age chips hide fresh rows without another scan, and the scan states its coverage", async ({
  page,
}) => {
  await page.goto("/disk");
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
  const scans: string[] = [];
  page.on("request", (request) => {
    if (/\/api\/(disk\/)?scan(\?|$)/.test(request.url())) scans.push(request.url());
  });
  // The fixture was written moments ago, so nothing is 30 days untouched.
  await page.getByRole("button", { name: "30d+", exact: true }).click();
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toHaveCount(0);
  await expect(page.getByText(CACHE_LABEL).first()).toHaveCount(0);
  await expect(page.getByText(/^0 shown/)).toBeVisible();
  await expect(page.getByText("(no entries match the chips above)")).toBeVisible();
  await page.getByRole("button", { name: "any age", exact: true }).click();
  await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
  expect(scans).toEqual([]);

  // An unfiltered scan says how much of the volume's used space it accounts for.
  await expect(page.getByText(/accounts for .+ of .+ used · \d+%/)).toBeVisible();
});

test("a finished cleanup drops its row without another scan", async ({ page }) => {
  await page.goto("/disk");
  const row = page.getByText(`${PROJECT_NAME}/node_modules`);
  await expect(row).toBeVisible();
  const scans: string[] = [];
  try {
    await page
      .getByRole("checkbox", { name: new RegExp(`^select ${PROJECT_PROVIDER} ${PROJECT_NAME}/node_modules$`) })
      .check();
    await page.getByRole("button", { name: /^clean up 1 item$/ }).click();
    page.on("request", (request) => {
      if (/\/api\/(disk\/)?scan(\?|$)/.test(request.url())) scans.push(request.url());
    });
    await page.getByRole("button", { name: "execute", exact: true }).click();
    await page.getByRole("button", { name: "[y]" }).click();
    await page.getByRole("button", { name: "yes, execute" }).click();
    await expect(page.getByText("Cleanup complete.")).toBeVisible();
    await page.getByRole("button", { name: "Close cleanup wizard" }).click();

    await expect(row).toHaveCount(0);
    // Let the close render and any query invalidation reach the network.
    await page.evaluate(() => new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
    ));
    expect(fs.existsSync(nodeModulesPath())).toBe(false);
    expect(scans).toEqual([]);
  } finally {
    // The specs after this one expect the fixture as serve.ts built it.
    fs.mkdirSync(path.join(nodeModulesPath(), "pkg"), { recursive: true });
    fs.writeFileSync(path.join(nodeModulesPath(), "pkg", "index.js"), Buffer.alloc(NODE_MODULES_BYTES, 2));
  }
});

test("pruning an unknown-size reclaim refreshes the remaining store footprint", async ({ page }) => {
  const store = path.join(fixtureEnv().HOME, "pnpm-store");
  fs.mkdirSync(store);
  fs.writeFileSync(path.join(store, "kept.bin"), Buffer.alloc(4 * 1024 * 1024, 1));
  fs.writeFileSync(path.join(store, "prunable.bin"), Buffer.alloc(8 * 1024 * 1024, 2));
  try {
    await page.goto("/disk");
    const checkbox = page.getByRole("checkbox", { name: /^select pnpm-store / });
    const row = checkbox.locator("..");
    await expect(row).toContainText("12.0M");
    const scans: string[] = [];
    page.on("request", (request) => {
      if (/\/api\/(disk\/)?scan(\?|$)/.test(request.url())) scans.push(request.url());
    });

    await checkbox.check();
    await expect(page.getByText(/^1 selected/)).toContainText("Unknown");
    await page.getByRole("button", { name: "clean up 1 item", exact: true }).click();
    await expect(page.getByText(/enabled · Unknown/)).toBeVisible();
    await page.getByRole("button", { name: "execute", exact: true }).click();
    await page.getByRole("button", { name: "[y]" }).click();
    await page.getByRole("button", { name: "yes, execute" }).click();
    await expect(page.getByText(/Estimated reclaimed/)).toContainText("Unknown");
    await expect(page.getByText(/Free space/)).toBeVisible();
    await page.getByRole("button", { name: "done", exact: true }).click();

    await expect(row).toContainText("4.0M");
    await expect(page.getByText(`${PROJECT_NAME}/node_modules`)).toBeVisible();
    expect(fs.existsSync(path.join(store, "kept.bin"))).toBe(true);
    expect(fs.existsSync(path.join(store, "prunable.bin"))).toBe(false);
    expect(scans).toEqual([]);
  } finally {
    fs.rmSync(store, { recursive: true, force: true });
  }
});
