import { defineConfig } from "@playwright/test";

// The built page, served by Vite's preview server; the API is stubbed in each test.
export default defineConfig({
  testDir: "e2e",
  forbidOnly: !!process.env.CI,
  workers: 1,
  reporter: "list",
  // locally the Edge that Windows already has, so that no browser is downloaded; CI installs Chromium
  use: { baseURL: "http://localhost:4173", channel: process.env.CI ? undefined : "msedge" },
  webServer: {
    command: "npm run build && npx vite preview --port 4173 --strictPort",
    url: "http://localhost:4173",
    reuseExistingServer: false,
  },
});
