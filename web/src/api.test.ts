import { afterEach, describe, expect, test, vi } from "vitest";
import { call } from "./api";

// built in local time, so that the clock time expected is the same in every time zone
const NOW = new Date(2026, 11, 17, 14, 2, 0).getTime();

function refuse(status: number, code: string, retryAfter?: string) {
  vi.spyOn(Date, "now").mockReturnValue(NOW);
  const body = JSON.stringify({ error: { code, message: "The server's words.", trace_id: "trace-3" } });
  const headers: Record<string, string> = retryAfter === undefined ? {} : { "Retry-After": retryAfter };
  vi.stubGlobal("fetch", async () => new Response(body, { status, headers }));
  return call("/v1/search").catch((error) => error);
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("what a refused call says", () => {
  test.each([
    [429, "quota_exceeded", "7380", "You have reached today's limit. Try again after 16:05."],
    [429, "quota_exceeded", "7321", "You have reached today's limit. Try again after 16:05."], // never a minute early
    [429, "quota_exceeded", undefined, "You have reached today's limit. Try again tomorrow."],
    [429, "rate_limited", "12", "Please wait 12 seconds."],
    [429, "rate_limited", "1", "Please wait 1 second."],
    [429, "rate_limited", undefined, "The server's words."],
    [429, "rate_limited", "soon", "The server's words."],
    [403, "blocked", "3600", "Access is paused until 15:02."],
    [403, "blocked", undefined, "Access is paused. Try again later."],
    [403, "blocked", "9".repeat(30), "Access is paused. Try again later."],
    [503, "maintenance", "300", "Anveshak is paused for maintenance. Try again in a few minutes."],
    [503, "upstream_unavailable", "5", "The server's words."],
  ])("%i %s, Retry-After %s", async (status, code, retryAfter, said) => {
    expect(await refuse(status, code, retryAfter)).toMatchObject({ message: said, status, code, traceId: "trace-3" });
  });
});
