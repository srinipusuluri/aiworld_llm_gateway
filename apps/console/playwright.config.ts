import { defineConfig } from "@playwright/test";

// Smoke test against a running console (CONSOLE_URL, default http://localhost:3055) wired to a real gateway.
// Env: ADMIN_USERNAME / ADMIN_PASSWORD for the gateway admin login.
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: 0,
  reporter: "list",
  use: { baseURL: process.env.CONSOLE_URL || "http://localhost:3055", trace: "retain-on-failure" },
});
