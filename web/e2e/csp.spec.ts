/** The built page under the headers it is served with: nothing it does may be blocked by its own policy. */
import { expect, type Page, test } from "@playwright/test";

/** Everything the browser says about the content security policy, from the console and from the page itself. */
async function watch(page: Page) {
  const seen: string[] = [];
  page.on("console", (message) => {
    if (/content.security.policy/i.test(message.text())) seen.push(message.text());
  });
  await page.exposeFunction("cspViolation", (what: string) => void seen.push(what));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) => {
      (window as any).cspViolation(`${event.violatedDirective} ${event.blockedURI}`);
    });
  });
  return seen;
}

const events = (list: [string, object][]) => ({
  contentType: "text/event-stream",
  body: list.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
});
const found = events([
  ["ack", { run_id: "run-1", thread_id: "thread-1" }],
  ["state", { state: "FOUND", degraded: false, caution: false }],
  [
    "card",
    {
      rank: 1,
      id: "a".repeat(40),
      url: "https://example.com/sql",
      title: "SQL joins explained",
      source: "example.com",
      type: "article",
      duration_min: 12,
      level: "beginner",
      published: "2026-01-02",
      evidence_basis: "full_text",
      why_matched: "matches: sql",
    },
  ],
  ["done", { run_id: "run-1", degraded: false }],
]);

async function search(page: Page) {
  await page.getByRole("textbox", { name: "What do you need?" }).fill("learn sql joins");
  await page.getByRole("button", { name: "Search", exact: true }).click();
}

test("the page is served with the policy", async ({ page }) => {
  const response = await page.goto("/");
  expect(response?.headers()["content-security-policy"]).toContain("default-src 'self'");
});

test("the policy is enforced: a script from elsewhere is blocked", async ({ page }) => {
  const seen = await watch(page);
  await page.goto("/");
  await page.evaluate(() => {
    const script = document.createElement("script");
    script.src = "https://elsewhere.example/x.js";
    document.head.append(script);
  });
  await expect.poll(() => seen.join("\n")).toContain("https://elsewhere.example/x.js");
});

test("home and a search: nothing is blocked", async ({ page }) => {
  const seen = await watch(page);
  await page.route("**/v1/search", (route) => route.fulfill(found));
  await page.goto("/");
  await expect(page.locator("header img")).toHaveJSProperty("complete", true);
  await search(page);
  await expect(page.getByRole("status")).toHaveText("1 result. Good match.");
  expect(seen).toEqual([]);
});

test("the bot-check dialog, its script and its frame: nothing is blocked", async ({ page }) => {
  const seen = await watch(page);
  await page.route("https://challenges.cloudflare.com/**", (route) =>
    route.request().resourceType() === "script"
      ? route.fulfill({
          contentType: "text/javascript",
          body: `window.turnstile = {
            render(into, options) {
              const frame = document.createElement("iframe");
              frame.src = "https://challenges.cloudflare.com/widget";
              frame.onload = () => {
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = "I am a person";
                button.onclick = () => options.callback("token-1");
                into.append(button);
              };
              into.append(frame);
              return "widget";
            },
            remove() {},
          };`,
        })
      : route.fulfill({ contentType: "text/html", body: "<!doctype html><title>widget</title>" }),
  );
  await page.route("**/v1/search", (route) =>
    route.request().headers()["x-turnstile-token"]
      ? route.fulfill(found)
      : route.fulfill({ status: 403, json: { error: { code: "challenge_required", message: "No." } } }),
  );
  await page.goto("/");
  await search(page);
  await expect(page.getByRole("dialog", { name: "One quick check" })).toBeVisible();
  await page.getByRole("button", { name: "I am a person" }).click();
  await expect(page.getByRole("status")).toHaveText("1 result. Good match.");
  expect(seen).toEqual([]);
});
