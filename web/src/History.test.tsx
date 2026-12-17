import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import App from "./App";

const CARD = {
  rank: 1,
  id: "a".repeat(40),
  url: "https://example.com/1",
  title: "Card one",
  source: "example.com",
  type: "article",
  duration_min: null,
  level: null,
  published: null,
  evidence_basis: "show_notes",
  relevance: 0.5,
  why_matched: "article",
  summary: [{ text: "A point", quote: "the words" }],
};
const ITEM = {
  run_id: "run-old",
  thread_id: "thread-old",
  query: "how to read a paper",
  state: "PARTIAL",
  created_at: "2026-12-01T10:00:00Z",
  results: 1,
};
const RUN = { ...ITEM, degraded: false, intent: null, assumed: {}, results: [CARD] };

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const refused = (status: number) => json({ error: { message: "No.", trace_id: "trace-7" } }, status);
const stream = [
  ["ack", { run_id: "run-new", thread_id: "thread-new" }],
  ["state", { state: "FOUND", degraded: false, caution: false }],
  ["card", { ...CARD, summary: undefined }],
  ["done", { run_id: "run-new", degraded: false }],
]
  .map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`)
  .join("");

type Sent = { call: string; headers: Record<string, string>; body: any };

/** Stubs fetch with one answer for each "METHOD path"; anything not named is a 404. */
function serve(routes: Record<string, () => Response | Promise<Response>>): Sent[] {
  const sent: Sent[] = [];
  const all: typeof routes = {
    "POST /v1/search": () => new Response(stream),
    "GET /v1/history?limit=20": () => json({ runs: [ITEM] }),
    "GET /v1/runs/run-old": () => json(RUN),
    "POST /v1/feedback": () => json({ id: "f1" }, 201),
    "DELETE /v1/sessions/me": () => new Response(null, { status: 204 }),
    ...routes,
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const call = `${init.method ?? "GET"} ${url}`;
    sent.push({
      call,
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? JSON.parse(init.body as string) : undefined,
    });
    return all[call] ? all[call]() : refused(404);
  });
  return sent;
}

const button = (name: string | RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
const status = () => screen.getByRole("status");
const box = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: /what do you need/i });
const panel = () => screen.getByRole("region", { name: "History" });
const openHistory = () => fireEvent.click(button("History"));

async function search(text = "learn sql") {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.click(button("Search"));
  await waitFor(() => expect(status().textContent).toBe("1 result. Good match."));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("history", () => {
  test("is empty without a session, and offers nothing to export or delete", async () => {
    serve({ "GET /v1/history?limit=20": () => refused(403) });
    render(<App />);
    expect(button("History").getAttribute("aria-expanded")).toBe("false");
    openHistory();
    await waitFor(() => expect(panel().textContent).toContain("No searches yet."));
    expect(screen.queryByRole("button", { name: /export|delete/i })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("says when it cannot be read", async () => {
    serve({ "GET /v1/history?limit=20": () => refused(503) });
    render(<App />);
    openHistory();
    await waitFor(() => expect(panel().textContent).toContain("trace-7"));
  });

  test("lists past searches and reopens one, with its points", async () => {
    serve({});
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("how to read a paper")).toBeTruthy());
    expect(panel().textContent).toContain("Partial match");
    fireEvent.click(button("how to read a paper"));

    await waitFor(() => expect(status().textContent).toBe("Saved search. 1 result. Partial match."));
    expect(screen.getByText("A point")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Card one/ })).toBeTruthy();
    expect(document.activeElement?.textContent).toBe("how to read a paper");
    expect(button("Helpful")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "History" })).toBeNull();
  });

  test("keeps the caution of a search that needed care", async () => {
    serve({ "GET /v1/runs/run-old": () => json({ ...RUN, caution: true }) });
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("how to read a paper")).toBeTruthy());
    fireEvent.click(button("how to read a paper"));
    await waitFor(() => expect(screen.getByText(/needs care/)).toBeTruthy());
  });

  test("a search started while one is being reopened wins", async () => {
    let answer: (response: Response) => void = () => {};
    serve({ "GET /v1/runs/run-old": () => new Promise<Response>((resolve) => (answer = resolve)) });
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("how to read a paper")).toBeTruthy());
    fireEvent.click(button("how to read a paper"));
    await search();
    answer(json(RUN));
    await new Promise((done) => setTimeout(done, 20));
    expect(screen.getByRole("heading", { level: 2 }).textContent).toBe("learn sql");
  });

  test("closes with Escape and gives the focus back", async () => {
    serve({});
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("how to read a paper")).toBeTruthy());
    fireEvent.keyDown(button("how to read a paper"), { key: "Escape" });
    expect(screen.queryByRole("region", { name: "History" })).toBeNull();
    expect(document.activeElement).toBe(button("History"));
  });
});

describe("a session's data", () => {
  test("is exported as a file", async () => {
    const sent = serve({ "GET /v1/sessions/export": () => json({ runs: [] }) });
    URL.createObjectURL = vi.fn(() => "blob:export");
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect([this.href, this.download]).toEqual(["blob:export", "anveshak-export.json"]);
    });
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("Export my data")).toBeTruthy());
    fireEvent.click(button("Export my data"));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(sent.at(-1)?.call).toBe("GET /v1/sessions/export");
  });

  test("is deleted only after a yes, and the page is cleared", async () => {
    const sent = serve({});
    render(<App />);
    await search();
    openHistory();
    await waitFor(() => expect(button("Delete my data")).toBeTruthy());

    fireEvent.click(button("Delete my data"));
    expect(document.activeElement).toBe(button("Keep"));
    fireEvent.click(button("Keep"));
    expect(document.activeElement).toBe(button("Delete my data"));
    expect(sent.some(({ call }) => call.startsWith("DELETE"))).toBe(false);

    fireEvent.click(button("Delete my data"));
    fireEvent.click(button("Delete everything"));
    await waitFor(() => expect(status().textContent).toBe("Your data was deleted."));
    expect(sent.at(-1)).toMatchObject({ call: "DELETE /v1/sessions/me", headers: { "X-Anv-Client": "web" } });
    expect(screen.queryByRole("link", { name: /Card one/ })).toBeNull();
    expect(screen.queryByRole("region", { name: "History" })).toBeNull();
    expect(box().value).toBe("");
    expect(document.activeElement).toBe(box());
  });

  test("is kept on screen when the delete fails", async () => {
    serve({ "DELETE /v1/sessions/me": () => refused(503) });
    render(<App />);
    await search();
    openHistory();
    await waitFor(() => expect(button("Delete my data")).toBeTruthy());
    fireEvent.click(button("Delete my data"));
    fireEvent.click(button("Delete everything"));
    await waitFor(() => expect(panel().textContent).toContain("trace-7"));
    expect(screen.getByRole("link", { name: /Card one/ })).toBeTruthy();
  });
});

describe("a refused delete", () => {
  async function erase() {
    render(<App />);
    openHistory();
    await waitFor(() => expect(button("Delete my data")).toBeTruthy());
    fireEvent.click(button("Delete my data"));
    fireEvent.click(button("Delete everything"));
  }

  test("is not called a success while the history can still be read", async () => {
    const sent = serve({ "DELETE /v1/sessions/me": () => refused(403) });
    await erase();
    await waitFor(() => expect(panel().textContent).toContain("trace-7"));
    expect(sent.at(-1)?.call).toBe("GET /v1/history?limit=20");
    expect(status().textContent).not.toContain("deleted");
  });

  test.each([500, 503])("is not called a success when the history then answers %i", async (code) => {
    let reads = 0;
    serve({
      "GET /v1/history?limit=20": () => (reads++ ? refused(code) : json({ runs: [ITEM] })),
      "DELETE /v1/sessions/me": () => refused(403),
    });
    await erase();
    await waitFor(() => expect(panel().textContent).toContain("trace-7"));
    expect(status().textContent).not.toContain("deleted");
  });

  test("is not called a success when access is paused", async () => {
    let reads = 0;
    const paused = () => json({ error: { code: "blocked", message: "No.", trace_id: "trace-7" } }, 403);
    serve({
      "GET /v1/history?limit=20": () => (reads++ ? paused() : json({ runs: [ITEM] })),
      "DELETE /v1/sessions/me": paused,
    });
    await erase();
    await waitFor(() => expect(panel().textContent).toContain("trace-7"));
    expect(status().textContent).not.toContain("deleted");
  });

  test("is a success when there is no session left to read either", async () => {
    let reads = 0;
    serve({
      "GET /v1/history?limit=20": () => (reads++ ? refused(403) : json({ runs: [ITEM] })),
      "DELETE /v1/sessions/me": () => refused(403),
    });
    await erase();
    await waitFor(() => expect(status().textContent).toBe("Your data was deleted."));
  });
});

describe("feedback", () => {
  test.each([
    ["Helpful", "up"],
    ["Not helpful", "down"],
    ["Not what I meant", "not_what_i_meant"],
  ])("%s is sent once", async (label, kind) => {
    const sent = serve({});
    render(<App />);
    await search();
    const group = screen.getByRole("group", { name: "Feedback on Card one" });
    const pressed = within(group).getByRole("button", { name: label });
    pressed.focus();
    fireEvent.click(pressed);
    fireEvent.click(pressed);
    await waitFor(() => expect(group.textContent).toContain("Thanks"));
    expect(pressed.getAttribute("aria-pressed")).toBe("true");
    for (const other of within(group).getAllByRole("button")) expect(other.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(pressed);
    const posts = sent.filter(({ call }) => call === "POST /v1/feedback");
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({ run_id: "run-new", card_id: CARD.id, kind });
    expect(posts[0].headers["X-Anv-Client"]).toBe("web");
  });

  test("can be sent again when it was not saved", async () => {
    let status = 503;
    const sent = serve({ "POST /v1/feedback": () => (status === 503 ? refused(503) : json({ id: "f" }, 201)) });
    render(<App />);
    await search();
    fireEvent.click(button("Helpful"));
    await waitFor(() => expect(screen.getByText("Not saved. Try again.")).toBeTruthy());
    expect(button("Helpful").getAttribute("aria-pressed")).toBe("false");
    status = 201;
    fireEvent.click(button("Helpful"));
    await waitFor(() => expect(screen.getByText("Thanks")).toBeTruthy());
    expect(sent.filter(({ call }) => call === "POST /v1/feedback")).toHaveLength(2);
  });

  test("is not offered until the search is kept", async () => {
    serve({
      "POST /v1/search": () =>
        new Response(new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode(stream.split("event: done")[0])) })),
    });
    render(<App />);
    fireEvent.change(box(), { target: { value: "learn sql" } });
    fireEvent.click(button("Search"));
    await waitFor(() => expect(screen.getByRole("link", { name: /Card one/ })).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Helpful" })).toBeNull();
  });
});
