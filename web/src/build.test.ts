// @vitest-environment node
/** Without a site key of its own a production build would show a bot-check that nobody can pass. */
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { resolveConfig } from "vite";
import { afterEach, expect, test, vi } from "vitest";

afterEach(() => void vi.unstubAllEnvs());

async function configure(command: "build" | "serve", env: string) {
  vi.stubEnv("VITE_TURNSTILE_SITE_KEY", undefined);
  const envDir = mkdtempSync(join(tmpdir(), "anveshak-env-"));
  try {
    writeFileSync(join(envDir, ".env.production"), env);
    await resolveConfig({ envDir, logLevel: "silent" }, command, "production", "production");
  } finally {
    rmSync(envDir, { recursive: true });
  }
}

test.each(["", "VITE_TURNSTILE_SITE_KEY=\n"])("a production build without the site key fails (%j)", async (env) => {
  await expect(configure("build", env)).rejects.toThrow("VITE_TURNSTILE_SITE_KEY");
});

test("a production build with the site key is allowed", async () => {
  await expect(configure("build", "VITE_TURNSTILE_SITE_KEY=0x-ours\n")).resolves.toBeUndefined();
});

test("a server needs no site key", async () => {
  await expect(configure("serve", "")).resolves.toBeUndefined();
});
