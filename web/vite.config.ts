/// <reference types="vitest/config" />
import { defineConfig } from "vite";

// The dev server forwards /v1 so that the page and the API share an origin, as they do when deployed.
// Start the API with PUBLIC_BASE_URL=http://localhost:5173: it accepts changes from our own origin only.
export default defineConfig({
  server: { port: 5173, strictPort: true, proxy: { "/v1": "http://127.0.0.1:8000" } },
  // the tests live in src; e2e belongs to Playwright
  test: { environment: "jsdom", include: ["src/**/*.test.{ts,tsx}"] },
});
