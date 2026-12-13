import { expect, test } from "@playwright/test";

test("duplicate search is explicit, review-only and retryable", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/disk/duplicates", (route) => {
    calls++;
    if (calls === 1) return route.fulfill({ status: 500 });
    const group = {
      size_bytes: 60_000_000, repeated_bytes: 60_000_000,
      paths: ["/Downloads/one.zip", "/Documents/two.zip"],
    };
    return route.fulfill({ json: {
      groups: calls === 2 ? [group] : [],
      repeated_bytes: calls === 2 ? group.repeated_bytes : 0,
      min_size_bytes: 50_000_000,
      files_hashed: 2, skipped: 1, risk: "dangerous",
    } });
  });
  await page.goto("/disk");
  const open = page.getByRole("button", { name: "Duplicate files" });
  await open.click();
  const dialog = page.getByRole("dialog", { name: "Duplicate files" });
  const find = dialog.getByRole("button", { name: "Find duplicates" });
  await expect(find).toBeVisible();
  expect(calls).toBe(0);
  await find.click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  await find.click();
  await expect(dialog.getByText("/Downloads/one.zip")).toBeVisible();
  await expect(dialog.getByText("/Documents/two.zip")).toBeVisible();
  await expect(dialog.getByText(/1 group · 57.2M repeated/)).toBeVisible();
  await expect(dialog.getByText(/2 files hashed · 1 path skipped/)).toBeVisible();
  await expect(dialog.getByRole("checkbox")).toHaveCount(0);
  await expect(dialog.getByRole("button")).toHaveCount(2);
  await dialog.getByRole("button", { name: "Check again" }).click();
  await expect(dialog.getByText(/No exact duplicates/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(open).toBeFocused();
});
