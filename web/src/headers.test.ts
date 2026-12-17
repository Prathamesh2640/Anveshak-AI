// @vitest-environment node
/** What Cloudflare Pages sends with every static file, and that the preview server sends the same. */
import { readFileSync } from "node:fs";
import { resolveConfig } from "vite";
import { expect, test } from "vitest";

const file = readFileSync("public/_headers", "utf8");
const sent = (name: string) => new RegExp(`^  ${name}: (.+)$`, "m").exec(file)?.[1];

test("the content security policy allows our own origin and the bot-check, and nothing else", () => {
  expect(file.startsWith("/*\n")).toBe(true);
  expect(sent("Content-Security-Policy")?.split("; ")).toEqual([
    "default-src 'self'",
    "script-src 'self' https://challenges.cloudflare.com",
    "frame-src https://challenges.cloudflare.com",
    "connect-src 'self'",
    "img-src 'self' data:",
    "style-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ]);
  expect(file).not.toMatch(/unsafe-inline|unsafe-eval/);
});

test("the other security headers", () => {
  expect(sent("X-Content-Type-Options")).toBe("nosniff");
  expect(sent("Referrer-Policy")).toBe("no-referrer");
  expect(sent("Permissions-Policy")).toBe("geolocation=(), camera=(), microphone=()");
});

test("the preview server sends the same headers, so the end-to-end tests run under them", async () => {
  const config = await resolveConfig({ logLevel: "silent" }, "serve", "production", "production", true);
  expect(config.preview.headers).toEqual({
    "Content-Security-Policy": sent("Content-Security-Policy"),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
  });
});
