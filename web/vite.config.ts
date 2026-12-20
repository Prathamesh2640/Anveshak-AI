/// <reference types="vitest/config" />
import { readFileSync } from "node:fs";
import { defineConfig, type Plugin } from "vite";

/** The headers Cloudflare Pages will send for every path, so that the preview server sends them too. */
function headers(): Record<string, string> {
  const block = /^\/\*\n((?: {2}.+\n)+)/.exec(readFileSync(new URL("public/_headers", import.meta.url), "utf8"));
  if (!block) throw new Error("public/_headers has no /* block");
  return Object.fromEntries(Array.from(block[1].matchAll(/^ {2}([^:]+): (.+)$/gm), ([, name, value]) => [name, value]));
}

/** A build without the public site key would show a bot-check that nobody can pass. */
const needsSiteKey: Plugin = {
  name: "needs-site-key",
  configResolved(config) {
    if (config.command === "build" && !config.env.VITE_TURNSTILE_SITE_KEY)
      throw new Error("VITE_TURNSTILE_SITE_KEY is not set: put the public Turnstile site key in web/.env.production");
  },
};

// The dev server forwards /v1 so that the page and the API share an origin, as they do when deployed.
// Start the API with PUBLIC_BASE_URL=http://localhost:5173: it accepts changes from our own origin only.
export default defineConfig({
  plugins: [needsSiteKey],
  // MIT and friends ask that their notice travels with the built page
  build: { license: { fileName: "licenses.md" } },
  server: { port: 5173, strictPort: true, proxy: { "/v1": "http://127.0.0.1:8000" } },
  preview: { headers: headers() },
  // the tests live beside the code; e2e belongs to Playwright
  test: { environment: "jsdom", include: ["src/**/*.test.{ts,tsx}", "functions/**/*.test.ts"] },
});
