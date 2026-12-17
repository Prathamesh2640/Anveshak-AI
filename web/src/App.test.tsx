import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import App from "./App";

type Sent = { url: string; method: string; headers: Record<string, string>; body: any; signal?: AbortSignal };

const card = (n: number, over: object = {}) => ({
  rank: n,
  id: String(n).repeat(40),
  url: `https://example.com/${n}`,
  title: `Card number ${n}`,
  source: "example.com",
  type: "article",
  duration_min: 12,
  level: "beginner",
  published: "2026-01-02",
  evidence_basis: "full_text",
  relevance: 0.8,
  why_matched: "Beginner · article · matches: sql",
  ...over,
});

const frames = (events: [string, object][]) =>
  events.map(([name, data], i) => `id: ${i + 1}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join("");

const ACK: [string, object] = ["ack", { run_id: "run-1", thread_id: "thread-1" }];
const state = (value: string, extra: object = {}): [string, object] => [
  "state",
  { state: value, degraded: false, caution: false, ...extra },
];
const DONE: [string, object] = ["done", { run_id: "run-1", latency_ms: 5, degraded: false }];
const FOUND: [string, object][] = [
  ACK,
  ["intent", { topic: "sql", language: "en" }],
  state("FOUND"),
  ["card", card(1)],
  ["card", card(2)],
  ["summary", { card_id: card(1).id, bullets: [{ text: "Indexes speed up reads", quote: "an index makes reads fast" }] }],
  DONE,
];

/** A stream that sends `text` and then stays open until the request is aborted, unless `end` is true. */
function body(text: string, end: boolean, signal?: AbortSignal | null): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      if (end) controller.close();
      else signal?.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")));
    },
  });
}

/** Stubs fetch. Each search takes the next reply; the last one repeats. */
function serve(...replies: ({ events: [string, object][]; open?: boolean } | Response)[]): Sent[] {
  const sent: Sent[] = [];
  let next = 0;
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    sent.push({
      url,
      method: init.method ?? "GET",
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(init.body as string) : undefined,
      signal: init.signal ?? undefined,
    });
    if (url.endsWith("/cancel")) return new Response('{"cancelled":true}', { status: 202 });
    const reply = replies[Math.min(next++, replies.length - 1)];
    if (reply instanceof Response) return reply.clone();
    return new Response(body(frames(reply.events), !reply.open, init.signal), {
      headers: { "Content-Type": "text/event-stream" },
    });
  });
  return sent;
}

const box = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: /what do you need/i });
const status = () => screen.getByRole("status");

function ask(text = "learn sql") {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("a search", () => {
  test("streams cards in order, then their points, and announces the answer", async () => {
    const sent = serve({ events: FOUND });
    render(<App />);
    ask();

    await waitFor(() => expect(status().textContent).toBe("2 results. Good match."));
    const items = within(screen.getByRole("list", { name: "Results" })).getAllByRole("heading");
    expect(items.map((h) => h.textContent)).toEqual([
      expect.stringContaining("Card number 1"),
      expect.stringContaining("Card number 2"),
    ]);
    const link = screen.getByRole("link", { name: /Card number 1/ });
    expect(link.getAttribute("href")).toBe("https://example.com/1");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(screen.getByText("Indexes speed up reads")).toBeTruthy();
    expect(screen.getByText("an index makes reads fast").tagName).toBe("Q");
    expect(screen.getAllByText("Read from the full text")).toHaveLength(2);
    expect(screen.getAllByText("12 min")).toHaveLength(2);

    expect(sent[0]).toMatchObject({
      url: "/v1/search",
      method: "POST",
      headers: { "X-Anv-Client": "web", "Content-Type": "application/json" },
      body: { text: "learn sql", stream: true, filters: { types: [] }, assumptions_override: {} },
    });
    expect(sent[0].body.thread_id).toBeUndefined();
  });

  test("says that nothing was typed rather than sending it", () => {
    const sent = serve({ events: FOUND });
    render(<App />);
    ask("   ");
    expect(sent).toHaveLength(0);
  });

  test("submits with Ctrl+Enter and focuses the box with /", async () => {
    const sent = serve({ events: FOUND });
    render(<App />);
    box().blur();
    fireEvent.keyDown(document.body, { key: "/" });
    expect(document.activeElement).toBe(box());
    fireEvent.change(box(), { target: { value: "learn sql" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(sent).toHaveLength(0);
    fireEvent.keyDown(box(), { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(sent).toHaveLength(1));
  });

  test("filters by type, and asks again when the type changes", async () => {
    const sent = serve({ events: FOUND });
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toMatch(/results/));
    fireEvent.click(screen.getByRole("button", { name: "All" })); // already chosen: nothing to ask again
    fireEvent.click(screen.getByRole("button", { name: "Videos" }));
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1].body.filters.types).toEqual(["video"]);
    expect(screen.getByRole("button", { name: "Videos" }).getAttribute("aria-pressed")).toBe("true");
  });

  test("shows what was assumed and runs again with the level chosen", async () => {
    const assumed: [string, object] = ["assumptions", { assumed: ["audience_level"], values: { audience_level: "beginner" } }];
    const sent = serve({ events: [ACK, assumed, ...FOUND.slice(1)] }, { events: FOUND });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByText("Assuming beginner level")).toBeTruthy());
    fireEvent.change(screen.getByRole("combobox", { name: "Level" }), { target: { value: "advanced" } });
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[1].body).toMatchObject({
      text: "learn sql",
      assumptions_override: { audience_level: "advanced" },
      thread_id: "thread-1",
    });
    // the choice can still be taken back once the server no longer calls it a guess
    await waitFor(() => expect(status().textContent).toMatch(/results/));
    expect(screen.getByRole<HTMLSelectElement>("combobox", { name: "Level" }).value).toBe("advanced");
  });

  test("forgets a chosen level for a new question", async () => {
    const assumed: [string, object] = ["assumptions", { assumed: ["audience_level"], values: { audience_level: "unknown" } }];
    const sent = serve({ events: [ACK, assumed, ...FOUND.slice(1)] });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Level" })).toBeTruthy());
    fireEvent.change(screen.getByRole("combobox", { name: "Level" }), { target: { value: "advanced" } });
    await waitFor(() => expect(sent).toHaveLength(2));
    ask("learn python");
    await waitFor(() => expect(sent).toHaveLength(3));
    expect(sent[2].body.assumptions_override).toEqual({});
    expect(sent[2].body.thread_id).toBeUndefined();
  });

  test("warns when an answer is weakened or needs care", async () => {
    serve({ events: [ACK, state("PARTIAL", { degraded: true, caution: true }), ["card", card(1)], DONE] });
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toBe("1 result. Partial match."));
    expect(screen.getByText(/results may be weaker/)).toBeTruthy();
    expect(screen.getByText(/needs care/)).toBeTruthy();
  });

  test("warns when a later step fails and the end of the stream says degraded", async () => {
    serve({ events: [ACK, state("FOUND"), ["card", card(1)], ["done", { run_id: "run-1", degraded: true }]] });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByText(/results may be weaker/)).toBeTruthy());
  });

  test("shows a refusal's message and nothing else", async () => {
    serve({ events: [ACK, ["refusal", { reason: "vague", message: "That is too broad to search well." }]] });
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toBe("That is too broad to search well."));
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
    expect(screen.queryByRole("list", { name: "Results" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("says not found, with the closest items", async () => {
    serve({ events: [ACK, state("NOT_FOUND"), ["card", card(1)], DONE] });
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toBe("Not found."));
    expect(screen.getByRole("heading", { name: "Not found" })).toBeTruthy();
    expect(screen.getByText(/We will try to add this topic/)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Card number 1/ })).toBeTruthy();
  });

  test.each([
    ["an error event", { events: [ACK, ["error", { code: "internal", trace_id: "trace-9", recoverable: false }]] as [string, object][] }],
    [
      "an error answer",
      new Response('{"error":{"code":"upstream_unavailable","message":"Search is unavailable.","trace_id":"trace-9"}}', {
        status: 503,
      }),
    ],
  ])("shows %s with its trace id", async (_, reply) => {
    serve(reply);
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("trace-9"));
    expect(screen.getByRole("button", { name: "Search" })).toBeTruthy();
  });

  test.each([
    ["ends early", { events: [ACK, state("FOUND"), ["card", card(1)]] as [string, object][] }],
    ["is not events", new Response("<!doctype html>", { status: 200 })],
    ["holds broken JSON", new Response("event: card\ndata: {\n\n", { status: 200 })],
    ["is a bare 502", new Response("bad gateway", { status: 502 })],
  ])("reports a stream that %s", async (_, reply) => {
    serve(reply);
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  });

  test("Stop posts the cancel, aborts the request and keeps what arrived", async () => {
    const sent = serve({ events: [ACK, state("FOUND"), ["card", card(1)]], open: true });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("link", { name: /Card number 1/ })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(sent[0].signal?.aborted).toBe(true));
    expect(sent[1]).toMatchObject({
      url: "/v1/search/run-1/cancel",
      method: "POST",
      headers: { "X-Anv-Client": "web" },
    });
    expect(status().textContent).toBe("Stopped. 1 result.");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a new search stops the one still running", async () => {
    const sent = serve({ events: [ACK, ["card", card(1)]], open: true }, { events: [ACK, state("FOUND"), ["card", card(2)], DONE] });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("link", { name: /Card number 1/ })).toBeTruthy());
    ask("learn python");
    await waitFor(() => expect(status().textContent).toBe("1 result. Good match."));
    await waitFor(() => expect(sent[0].signal?.aborted).toBe(true));
    expect(screen.queryByRole("link", { name: /Card number 1/ })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("text from the server", () => {
  test.each(["javascript:alert(1)", " JaVaScRiPt:alert(1)", "data:text/html,<p>x</p>", "/v1/sessions/export", "not a url"])(
    "is not a link when the address is %s",
    async (url) => {
      serve({ events: [ACK, state("FOUND"), ["card", card(1, { url })], DONE] });
      render(<App />);
      ask();
      await waitFor(() => expect(screen.getByText("Card number 1")).toBeTruthy());
      expect(screen.queryByRole("link", { name: /Card number 1/ })).toBeNull();
    },
  );

  test("is shown as text, never as markup", async () => {
    const markup = '<img src=x onerror="alert(1)">';
    serve({
      events: [
        ACK,
        state("FOUND"),
        ["card", card(1, { title: markup, source: markup, why_matched: markup })],
        ["summary", { card_id: card(1).id, bullets: [{ text: markup, quote: "<script>alert(1)</script>" }] }],
        DONE,
      ],
    });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy());
    expect(document.querySelector('img:not([width="40"]), script')).toBeNull();
    expect(screen.getAllByText(markup, { exact: false }).length).toBeGreaterThan(2);
  });

  test("no source file injects HTML or keeps anything in storage", () => {
    const sources = import.meta.glob<string>(["./**/*.{ts,tsx}", "!./**/*.test.{ts,tsx}"], {
      query: "?raw",
      import: "default",
      eager: true,
    });
    expect(Object.keys(sources)).toContain("./App.tsx");
    for (const source of Object.values(sources)) {
      expect(source).not.toMatch(/dangerouslySetInnerHTML|innerHTML|localStorage|sessionStorage|eval\(/);
    }
  });
});

const refused = (status: number, code: string, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify({ error: { code, message: "No.", trace_id: "trace-4" } }), { status, headers });

describe("limits", () => {
  test.each([
    [429, "quota_exceeded", { "Retry-After": "600" }, /^You have reached today's limit\. Try again after \d\d:\d\d\./],
    [429, "rate_limited", { "Retry-After": "20" }, /^Please wait 20 seconds\./],
    [403, "blocked", { "Retry-After": "3600" }, /^Access is paused until \d\d:\d\d\./],
  ])("%i %s is explained", async (status, code, headers: Record<string, string>, said) => {
    serve(refused(status, code, headers));
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(said));
  });

  test("maintenance is a notice, not an error with a reference", async () => {
    serve(refused(503, "maintenance", { "Retry-After": "300" }));
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/paused for maintenance/));
    expect(screen.getByRole("alert").className).toBe("banner");
    expect(screen.getByRole("alert").textContent).not.toContain("trace-4");
  });
});

describe("the bot-check", () => {
  const scripts = () => document.querySelectorAll<HTMLScriptElement>('script[src*="challenges.cloudflare.com"]');
  const CHALLENGE = () => refused(403, "challenge_required");

  /** Plays Cloudflare's part: the script has arrived, and `pass` solves the widget it drew. */
  async function widget() {
    await waitFor(() => expect(scripts()).toHaveLength(1));
    const drawn: { sitekey: string; callback: (token: string) => void }[] = [];
    vi.stubGlobal("turnstile", {
      render: (_: Element, options: (typeof drawn)[number]) => String(drawn.push(options)),
      remove: () => {},
    });
    act(() => void scripts()[0].dispatchEvent(new Event("load")));
    await waitFor(() => expect(drawn.length).toBeGreaterThan(0));
    return { sitekey: drawn.at(-1)!.sitekey, pass: (token: string) => act(() => drawn.at(-1)!.callback(token)) };
  }

  beforeEach(() => {
    // jsdom has the element but not the method
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.open = true;
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.open = false;
    };
  });
  afterEach(() => {
    scripts().forEach((script) => script.remove());
    vi.unstubAllEnvs();
  });

  test.each([
    ["the build's own key", "0x-ours", true, "0x-ours"],
    ["the build's own key, in a production build too", "0x-ours", false, "0x-ours"],
    ["Cloudflare's test key when a development server has none", "", true, "1x00000000000000000000AA"],
    ["no key at all when a production build has none", "", false, ""],
  ])("the check is drawn with %s", async (_, key, dev, expected) => {
    vi.stubEnv("VITE_TURNSTILE_SITE_KEY", key);
    vi.stubEnv("DEV", dev);
    serve(CHALLENGE());
    render(<App />);
    ask();
    expect((await widget()).sitekey).toBe(expected);
  });

  test("Cloudflare's script is added only when the server asks for the check", async () => {
    serve({ events: FOUND });
    render(<App />);
    expect(scripts()).toHaveLength(0);
    ask();
    await waitFor(() => expect(status().textContent).toBe("2 results. Good match."));
    expect(scripts()).toHaveLength(0);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("the same search is sent again, once, with the token", async () => {
    const sent = serve(CHALLENGE(), { events: FOUND });
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("dialog", { name: "One quick check" })).toBeTruthy());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(sent).toHaveLength(1);
    expect(sent[0].headers["X-Turnstile-Token"]).toBeUndefined();

    (await widget()).pass("token-1");
    await waitFor(() => expect(status().textContent).toBe("2 results. Good match."));
    expect(sent).toHaveLength(2);
    expect(sent[1].headers).toMatchObject({ "X-Anv-Client": "web", "X-Turnstile-Token": "token-1" });
    expect(sent[1].body).toEqual(sent[0].body);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("a second refusal is an error, not another check", async () => {
    const sent = serve(CHALLENGE());
    render(<App />);
    ask();
    (await widget()).pass("token-1");
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("The check did not pass"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sent).toHaveLength(2);
  });

  test("closing the check searches nothing", async () => {
    const sent = serve(CHALLENGE());
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("dialog")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("The check was not completed");
    expect(sent).toHaveLength(1);
    expect(document.activeElement).toBe(box());
  });

  test("Escape closes it too", async () => {
    serve(CHALLENGE());
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByRole("dialog")).toBeTruthy());
    fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("says when the check cannot be loaded, and loads it afresh the next time", async () => {
    serve(CHALLENGE());
    render(<App />);
    ask();
    await waitFor(() => expect(scripts()).toHaveLength(1));
    act(() => void scripts()[0].dispatchEvent(new Event("error")));
    expect(screen.getByRole("dialog").textContent).toContain("could not be loaded");
    expect(scripts()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    ask();
    await waitFor(() => expect(scripts()).toHaveLength(1));
  });
});

describe("a crisis", () => {
  const helpline = {
    name: "Example Line",
    phone: "1800-000 0000",
    url: "https://help.example/",
    languages: ["Hindi", "English"],
    hours: "24 hours",
  };
  const crisis = (resources: object[]): { events: [string, object][] } => ({
    events: [ACK, ["refusal", { reason: "crisis", message: "You do not have to face this alone.", resources }]],
  });

  test("lists each helpline under the message, with its number to tap", async () => {
    serve(crisis([helpline]));
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toBe("You do not have to face this alone."));
    const item = within(screen.getByRole("list", { name: "Where to get help" })).getByRole("listitem");
    expect(item.textContent).toContain("Example Line");
    expect(item.textContent).toContain("Hindi, English");
    expect(item.textContent).toContain("24 hours");
    expect(within(item).getByRole("link", { name: "1800-000 0000" }).getAttribute("href")).toBe("tel:18000000000");
    expect(within(item).getByRole("link", { name: "https://help.example/" }).getAttribute("href")).toBe(
      "https://help.example/",
    );
  });

  test.each(["javascript:alert(1)", "data:text/html,x"])("an address %s is not a link", async (url) => {
    serve(crisis([{ ...helpline, phone: null, hours: null, url }]));
    render(<App />);
    ask();
    await waitFor(() => expect(screen.getByText("Example Line")).toBeTruthy());
    expect(within(screen.getByRole("list", { name: "Where to get help" })).queryByRole("link")).toBeNull();
  });

  test("with no helpline configured, only the message is shown", async () => {
    serve(crisis([]));
    render(<App />);
    ask();
    await waitFor(() => expect(status().textContent).toBe("You do not have to face this alone."));
    expect(screen.queryByRole("list", { name: "Where to get help" })).toBeNull();
  });
});

describe("the takedown page", () => {
  test("is linked from the footer", () => {
    serve({ events: FOUND });
    render(<App />);
    const link = within(screen.getByRole("contentinfo")).getByRole("link", { name: "Remove a page from Anveshak" });
    expect(link.getAttribute("href")).toBe("/takedown.html");
  });

  test("is static: no script and no inline style", () => {
    const pages = import.meta.glob<string>("../public/takedown.html", { query: "?raw", import: "default", eager: true });
    const html = pages["../public/takedown.html"];
    expect(html).toContain("mailto:");
    expect(html).not.toMatch(/<script|<style|\sstyle=|\son\w+=/i);
  });
});

describe("the footer", () => {
  test.each([
    ["Privacy", "/privacy.html"],
    ["Remove a page from Anveshak", "/takedown.html"],
    ["Source code", "https://github.com/Prathamesh2640/Anveshak-AI"],
  ])("links %s to %s", (name, href) => {
    serve({ events: FOUND });
    render(<App />);
    const link = within(screen.getByRole("contentinfo")).getByRole("link", { name });
    expect(link.getAttribute("href")).toBe(href);
  });
});
