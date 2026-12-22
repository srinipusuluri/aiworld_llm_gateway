import { expect, test } from "@playwright/test";

const USER = process.env.ADMIN_USERNAME || "admin";
const PASS = process.env.ADMIN_PASSWORD || "";

test("login -> create key -> playground redaction -> log trace", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/dashboard/);

  // create key; secret modal shows once
  await page.goto("/keys");
  await page.getByRole("button", { name: "Create key" }).first().click();
  await page.getByLabel("Name").fill("e2e key");
  await expect(page.getByLabel("Application")).not.toHaveValue("");
  await page.getByRole("button", { name: "Create key" }).last().click();
  const secret = page.getByTestId("secret");
  await expect(secret).toContainText("sk-gw-");
  await page.getByRole("button", { name: "I have saved it" }).click();
  await expect(page.getByTestId("secret")).toHaveCount(0);
  await expect(page.getByText("e2e key").first()).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("secret")).toHaveCount(0);

  // playground with an email in the prompt (streaming default)
  await page.goto("/playground");
  await expect(page.getByLabel("Model or route")).not.toHaveValue("");
  await page.getByLabel("User prompt").fill("Draft a reply to e2e.person@example.com please.");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("What the provider saw")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/EMAIL/).first()).toBeVisible();
  await expect(page.getByText("Gateway metadata")).toBeVisible();
  const rid = (await page.locator("dt:has-text('Request ID') + dd").innerText()).trim();
  expect(rid.length).toBeGreaterThan(5);

  // appears in logs with trace detail
  await page.goto("/logs");
  await page.getByRole("link", { name: rid }).click();
  await expect(page.getByText("Trace timeline")).toBeVisible();
  await expect(page.getByText("Provider attempts")).toBeVisible();
});
