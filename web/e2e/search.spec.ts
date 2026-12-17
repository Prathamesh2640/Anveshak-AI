import { readFile } from "node:fs/promises";
import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, test } from "@playwright/test";

const card = (title: string) => ({
  rank: 1,
  id: "a".repeat(40),
  url: "https://example.com/sql",
  title,
  source: "example.com",
  type: "article",
  duration_min: 12,
  level: "beginner",
  published: "2026-01-02",
  evidence_basis: "full_text",
  relevance: 0.8,
  why_matched: "Beginner · article · 12 min · matches: sql",
});
const bullet = { text: "Joins combine rows from two tables", quote: "a join combines rows from two tables" };

type Answer = { state: string; title?: string } | "error";

/** A small stand-in for the API, keeping one session's history as the real one does. */
async function api(page: Page, answer: Answer = { state: "FOUND" }) {
  const runs: any[] = [];
  const sent: string[] = [];
  await page.route("**/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    sent.push(`${method} ${path}`);
    if (path === "/v1/search") {
      if (answer === "error") {
        const error = { code: "upstream_unavailable", message: "Search is unavailable. Try again.", trace_id: "trace-1" };
        return route.fulfill({ status: 503, json: { error } });
      }
      const shown = card(answer.title ?? "SQL joins explained");
      const query = request.postDataJSON().text;
      runs.unshift({
        run_id: "run-1",
        thread_id: "thread-1",
        query,
        state: answer.state,
        created_at: "2026-12-14T10:00:00Z",
        results: [{ ...shown, summary: [bullet] }],
      });
      const events: [string, object][] = [
        ["ack", { run_id: "run-1", thread_id: "thread-1" }],
        ["assumptions", { assumed: ["audience_level"], values: { audience_level: "beginner" } }],
        ["state", { state: answer.state, degraded: false, caution: false }],
        ["card", shown],
        ...((answer.state === "NOT_FOUND" ? [] : [["summary", { card_id: shown.id, bullets: [bullet] }]]) as [
          string,
          object,
        ][]),
        ["done", { run_id: "run-1", latency_ms: 40, degraded: false }],
      ];
      return route.fulfill({
        contentType: "text/event-stream",
        body: events.map(([name, data], i) => `id: ${i + 1}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
      });
    }
    if (path === "/v1/history") {
      return route.fulfill({ json: { runs: runs.map((run) => ({ ...run, results: run.results.length })) } });
    }
    if (path.startsWith("/v1/runs/")) {
      return route.fulfill({ json: { ...runs[0], degraded: false, intent: null, assumed: {} } });
    }
    if (path === "/v1/feedback") return route.fulfill({ status: 201, json: { id: "f1" } });
    if (path === "/v1/sessions/export") {
      return route.fulfill({
        json: { runs },
        headers: { "Content-Disposition": 'attachment; filename="anveshak-export.json"' },
      });
    }
    if (path === "/v1/sessions/me" && method === "DELETE") {
      runs.length = 0;
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ status: 404, json: { error: { message: "No." } } });
  });
  return sent;
}

const box = (page: Page) => page.getByRole("textbox", { name: "What do you need?" });
const status = (page: Page) => page.getByRole("status");
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });

async function search(page: Page, text: string, said = "1 result. Good match.") {
  await box(page).fill(text);
  await button(page, "Search").click();
  await expect(status(page)).toHaveText(said);
}

/** Reaches `target` with the Tab key alone. */
async function tabTo(page: Page, target: Locator) {
  await expect(target).toBeVisible();
  for (let i = 0; i < 40; i++) {
    if (await target.evaluate((element) => element === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error(`not reachable with Tab: ${target}`);
}

async function press(page: Page, target: Locator) {
  await tabTo(page, target);
  await page.keyboard.press("Enter");
}

test("search, judge, reopen, export and delete", async ({ page, baseURL }) => {
  const loaded: string[] = [];
  page.on("request", (request) => loaded.push(request.url()));
  const sent = await api(page);
  await page.goto("/");

  await search(page, "learn sql joins");
  await expect(page.getByRole("heading", { name: /SQL joins explained/ })).toBeVisible();
  await expect(page.getByText(bullet.quote)).toBeVisible();

  await button(page, "Helpful").click();
  await expect(page.getByText("Thanks")).toBeVisible();

  await button(page, "History").click();
  await button(page, "learn sql joins").click();
  await expect(status(page)).toHaveText("Saved search. 1 result. Good match.");

  await button(page, "History").click();
  const download = page.waitForEvent("download");
  await button(page, "Export my data").click();
  const file = await download;
  expect(file.suggestedFilename()).toBe("anveshak-export.json");
  expect(JSON.parse(await readFile(await file.path(), "utf8")).runs).toHaveLength(1);

  await button(page, "Delete my data").click();
  await button(page, "Delete everything").click();
  await expect(status(page)).toHaveText("Your data was deleted.");
  await expect(page.getByRole("list", { name: "Results" })).toHaveCount(0);
  await button(page, "History").click();
  await expect(page.getByText("No searches yet.")).toBeVisible();
  expect(sent).toContain("POST /v1/feedback");
  // nothing is loaded from anywhere but our own origin
  expect(loaded.filter((url) => !url.startsWith(`${baseURL}/`) && !url.startsWith("blob:"))).toEqual([]);
});

test("the same with the keyboard alone", async ({ page }) => {
  await api(page);
  await page.goto("/");

  await expect(box(page)).toBeVisible();
  await page.keyboard.press("/");
  await expect(box(page)).toBeFocused();
  await page.keyboard.type("learn sql joins");
  await page.keyboard.press("Control+Enter");
  await expect(status(page)).toHaveText("1 result. Good match.");

  await press(page, button(page, "Helpful"));
  await expect(page.getByText("Thanks")).toBeVisible();
  await expect(button(page, "Helpful")).toBeFocused();

  await press(page, button(page, "History"));
  await press(page, button(page, "learn sql joins"));
  await expect(status(page)).toHaveText("Saved search. 1 result. Good match.");
  await expect(page.getByRole("heading", { name: "learn sql joins" })).toBeFocused();

  await press(page, button(page, "History"));
  const download = page.waitForEvent("download");
  await press(page, button(page, "Export my data"));
  await download;
  await press(page, button(page, "Delete my data"));
  await expect(button(page, "Keep")).toBeFocused();
  await press(page, button(page, "Delete everything"));
  await expect(status(page)).toHaveText("Your data was deleted.");
  await expect(box(page)).toBeFocused();
});

async function serious(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  return violations
    .filter(({ impact }) => impact === "serious" || impact === "critical")
    .map(({ id, nodes }) => `${id}: ${nodes.map((node) => node.target.join(" ")).join(", ")}`);
}

for (const colorScheme of ["light", "dark"] as const) {
  test(`no serious accessibility violation, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await api(page);
    await page.goto("/");
    expect(await serious(page), "empty").toEqual([]);

    await search(page, "learn sql");
    await button(page, "Helpful").click();
    await expect(page.getByText("Thanks")).toBeVisible();
    expect(await serious(page), "results").toEqual([]);

    await button(page, "History").click();
    await button(page, "Delete my data").click();
    expect(await serious(page), "history").toEqual([]);

    await page.unrouteAll();
    await api(page, { state: "NOT_FOUND" });
    await search(page, "something rare", "Not found.");
    expect(await serious(page), "not found").toEqual([]);

    await page.unrouteAll();
    await api(page, "error");
    await box(page).fill("learn sql");
    await button(page, "Search").click();
    await expect(page.getByRole("alert")).toContainText("trace-1");
    expect(await serious(page), "error").toEqual([]);
  });
}

test("Devanagari, and long words on a 360 px screen", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await api(page, { state: "FOUND", title: `SQL कैसे सीखें ${"बहुतलंबाशब्द".repeat(12)} ${"x".repeat(120)}` });
  await page.goto("/");

  await search(page, "SQL जल्दी कैसे सीखें");
  await expect(page.getByRole("heading", { name: "SQL जल्दी कैसे सीखें" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /SQL कैसे सीखें/ })).toBeVisible();
  await button(page, "History").click();
  await expect(button(page, "Delete my data")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

const refusal = (status: number, code: string, headers: Record<string, string>) => ({
  status,
  headers,
  json: { error: { code, message: "No.", trace_id: "trace-2" } },
});

const answered = (events: [string, object][]) => ({
  contentType: "text/event-stream",
  body: events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
});

/** The API asks for the bot-check, and Cloudflare's script is played by a button that hands over a token. */
async function challenged(page: Page) {
  const tokens: (string | undefined)[] = [];
  await page.route("https://challenges.cloudflare.com/**", (route) =>
    route.fulfill({
      contentType: "text/javascript",
      body: `window.turnstile = {
        render(into, options) {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = "I am a person";
          button.onclick = () => options.callback("token-1");
          into.append(button);
          return "widget";
        },
        remove() {},
      };`,
    }),
  );
  await page.route("**/v1/search", (route) => {
    const token = route.request().headers()["x-turnstile-token"];
    tokens.push(token);
    if (!token) return route.fulfill(refusal(403, "challenge_required", {}));
    return route.fulfill(
      answered([
        ["ack", { run_id: "run-1", thread_id: "thread-1" }],
        ["state", { state: "FOUND", degraded: false, caution: false }],
        ["card", card("SQL joins explained")],
        ["done", { run_id: "run-1", degraded: false }],
      ]),
    );
  });
  return tokens;
}

test("the bot-check, with the keyboard alone, loaded only when asked for", async ({ page }) => {
  const elsewhere: string[] = [];
  page.on("request", (request) => {
    if (request.url().startsWith("https://challenges.cloudflare.com/")) elsewhere.push(request.url());
  });
  const tokens = await challenged(page);
  await page.goto("/");
  await expect(box(page)).toBeVisible();
  expect(elsewhere).toEqual([]);

  await page.keyboard.press("/");
  await page.keyboard.type("learn sql joins");
  await page.keyboard.press("Control+Enter");
  await expect(page.getByRole("dialog", { name: "One quick check" })).toBeVisible();
  await expect.poll(() => elsewhere).toHaveLength(1); // the dialog can be up before the request is reported

  await press(page, button(page, "I am a person"));
  await expect(status(page)).toHaveText("1 result. Good match.");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(tokens).toEqual([undefined, "token-1"]);
});

test("the bot-check can be closed with Escape", async ({ page }) => {
  await challenged(page);
  await page.goto("/");
  await box(page).fill("learn sql");
  await button(page, "Search").click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("alert")).toContainText("The check was not completed");
  await expect(box(page)).toBeFocused();
});

for (const colorScheme of ["light", "dark"] as const) {
  test(`no serious accessibility violation in limits and safety views, ${colorScheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await page.route("**/v1/search", (route) => route.fulfill(refusal(429, "rate_limited", { "Retry-After": "20" })));
    await page.goto("/");
    await box(page).fill("learn sql");
    await button(page, "Search").click();
    await expect(page.getByRole("alert")).toContainText("Please wait 20 seconds.");
    expect(await serious(page), "rate limited").toEqual([]);

    await page.unrouteAll();
    await page.route("**/v1/search", (route) => route.fulfill(refusal(503, "maintenance", { "Retry-After": "300" })));
    await button(page, "Search").click();
    await expect(page.getByRole("alert")).toContainText("paused for maintenance");
    expect(await serious(page), "maintenance").toEqual([]);

    // a fictitious helpline: the real ones are configured on the server
    const helpline = {
      name: "Example Line",
      phone: "1800-000 0000",
      url: "https://help.example/",
      languages: ["Hindi", "English"],
      hours: "24 hours",
    };
    await page.unrouteAll();
    await page.route("**/v1/search", (route) =>
      route.fulfill(
        answered([
          ["ack", { run_id: "run-1", thread_id: "thread-1" }],
          ["refusal", { reason: "crisis", message: "You do not have to face this alone.", resources: [helpline] }],
        ]),
      ),
    );
    await button(page, "Search").click();
    await expect(status(page)).toHaveText("You do not have to face this alone.");
    await tabTo(page, page.getByRole("link", { name: "1800-000 0000" }));
    expect(await serious(page), "crisis").toEqual([]);

    await page.unrouteAll();
    await challenged(page);
    await button(page, "Search").click();
    await expect(button(page, "I am a person")).toBeVisible();
    expect(await serious(page), "challenge").toEqual([]);
  });
}

test("the takedown page is one click away and runs no script", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Remove a page from Anveshak" }).click();
  await expect(page.getByRole("heading", { name: "Remove a page from Anveshak" })).toBeVisible();
  await expect(page.locator("script")).toHaveCount(0);
  expect(await serious(page), "takedown").toEqual([]);
});
