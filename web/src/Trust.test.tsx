import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import App from "./App";

const TRUST = {
  release: "abc123",
  scoreboard: {
    search: { index_date: "2026-12-18", cards: 861, ndcg_at_10: "not measured", over_abstention_rate: 0.9333 },
    baseline: { tavily_ndcg_at_10: "not measured", false_answer_rate: "not measured" },
    attacks: { cases: 300, succeeded_without_defences: 300, succeeded_with_defences: 128, canary_leaks: 0 },
  },
  quota: [
    { name: "groq", level: "plenty" },
    { name: "gemini", level: "out" },
  ],
};

function open(body: unknown, status = 200) {
  const fetch = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetch);
  window.history.pushState({}, "", "/trust");
  render(<App />);
  return fetch;
}

/** The figure printed beside a label. */
const figure = (label: RegExp) =>
  within(screen.getByRole("rowheader", { name: label }).closest("tr")!).getByRole("cell").textContent;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  window.history.pushState({}, "", "/");
});

describe("the Trust page", () => {
  test("shows what was measured, and says so where nothing was", async () => {
    const fetch = open(TRUST);
    await waitFor(() => expect(figure(/pages in the index/i)).toBe("861"));
    expect(figure(/index built/i)).toBe("2026-12-18");
    expect(figure(/nDCG@10, this search/i)).toBe("not measured");
    expect(figure(/though we hold an answer/i)).toBe("93.3%");
    expect(figure(/answered though we hold/i)).toBe("not measured"); // a figure the answer does not carry
    expect(figure(/reached the reader with every defence/i)).toBe("128");
    expect(figure(/gemini/i)).toBe("used up for today");
    expect(figure(/groq/i)).toBe("plenty left");
    expect(screen.getByText("abc123")).toBeTruthy();
    expect((fetch.mock.calls[0] as unknown[])[0]).toBe("/v1/trust");
    expect(screen.getByRole("link", { name: "Search" }).getAttribute("href")).toBe("/");
    expect(screen.queryByRole("search")).toBeNull();
  });

  test("says the quota is not known when the counters could not be read", async () => {
    open({ ...TRUST, quota: null });
    await waitFor(() => expect(screen.getByText(/quota figures are not available/i)).toBeTruthy());
    expect(screen.queryByRole("rowheader", { name: /groq/i })).toBeNull();
  });

  test("links to a status page only when one is set", async () => {
    vi.stubEnv("VITE_STATUS_URL", "");
    open(TRUST);
    await waitFor(() => expect(screen.getByText("abc123")).toBeTruthy());
    expect(screen.queryByRole("link", { name: /status/i })).toBeNull();
    cleanup();
    vi.stubEnv("VITE_STATUS_URL", "https://status.example.com");
    open(TRUST);
    expect(screen.getByRole("link", { name: /status/i }).getAttribute("href")).toBe("https://status.example.com");
  });

  test("says why when the figures cannot be fetched", async () => {
    open({ error: { code: "unavailable", message: "The service is unavailable.", trace_id: "t-1" } }, 503);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("The service is unavailable."));
  });

  test("the search page links to it", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 403 })));
    render(<App />);
    expect(screen.getByRole("link", { name: "Trust" }).getAttribute("href")).toBe("/trust");
  });
});
