// @vitest-environment node
/** The only public way to the API: what goes to our origin, what never does, and what comes back. */
import { readdirSync } from "node:fs";
import { describe, expect, test } from "vitest";
import { type Env, proxy } from "./_lib/proxy";

const env: Env = { ORIGIN_URL: "https://origin.example", ORIGIN_AUTH_SECRET: "the-real-secret" };

function origin(answer: () => Response = () => new Response("{}")) {
  const sent: { url: string; init: RequestInit; headers: Headers }[] = [];
  const fetchImpl = async (url: string, init: RequestInit) => {
    sent.push({ url, init, headers: new Headers(init.headers) });
    return answer();
  };
  return { sent, fetchImpl };
}

const get = (path: string, headers: Record<string, string> = {}) =>
  new Request(`https://anveshak.example${path}`, { headers });

describe("what reaches the origin", () => {
  test("only the headers we name, our secret, and the address Cloudflare saw", async () => {
    const { sent, fetchImpl } = origin();
    const kept = {
      Cookie: "anv_s=abc",
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      "Last-Event-ID": "3",
      Origin: "https://anveshak.example",
      "X-Turnstile-Token": "token-1",
      "X-Request-Id": "request-1",
      "X-Anv-Client": "web",
      "X-Session-Token": "session-1",
    };
    await proxy(
      get("/v1/history", {
        ...kept,
        "X-Origin-Auth": "a guess",
        "X-Client-IP": "10.0.0.1",
        "X-Forwarded-For": "10.0.0.2",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "http",
        Forwarded: "for=10.0.0.3",
        "CF-Connecting-IP": "203.0.113.7",
        "X-Anything-Else": "no",
      }),
      env,
      fetchImpl,
    );
    const lowered = Object.fromEntries(Object.entries(kept).map(([name, value]) => [name.toLowerCase(), value]));
    expect(Object.fromEntries(sent[0].headers)).toEqual({
      ...lowered,
      "x-origin-auth": "the-real-secret",
      "x-client-ip": "203.0.113.7",
    });
  });

  test("without CF-Connecting-IP there is no X-Client-IP, whatever the client says", async () => {
    const { sent, fetchImpl } = origin();
    await proxy(get("/healthz", { "X-Client-IP": "10.0.0.1" }), env, fetchImpl);
    expect(sent[0].headers.has("x-client-ip")).toBe(false);
  });

  test("path, query, method and body", async () => {
    const { sent, fetchImpl } = origin();
    const request = new Request("https://anveshak.example/v1/search?a=1&b=%2F", { method: "POST", body: '{"text":"sql"}' });
    await proxy(request, env, fetchImpl);
    expect(sent[0].url).toBe("https://origin.example/v1/search?a=1&b=%2F");
    expect(sent[0].init.method).toBe("POST");
    expect(sent[0].init.body).toBe(request.body);
    expect(sent[0].init.redirect).toBe("manual"); // a redirect must not take the secret anywhere else
  });

  test.each(["/v1/search", "/v1/runs/0193-ab", "/v1/sessions/me", "/healthz", "/openapi.json", "/docs"])(
    "%s is forwarded",
    async (path) => {
      const { sent, fetchImpl } = origin();
      expect((await proxy(get(path), env, fetchImpl)).status).toBe(200);
      expect(sent.map((call) => call.url)).toEqual([`https://origin.example${path}`]);
    },
  );
});

describe("what never does", () => {
  test.each([
    "/metrics",
    "/readyz",
    "/",
    "/v1",
    "/v1/../metrics",
    "/v1/%2e%2e/metrics",
    "/v1/%2E%2E/readyz",
    "/v1/..%2fmetrics",
    "/v1/%2e%2e%2fmetrics",
    "/v1/..%5cmetrics",
    "/v1/..\\metrics",
    "/v1/%252e%252e/metrics",
    "/v1/..;/metrics",
    "/docs/../metrics",
    "/healthz/x",
  ])("%s", async (path) => {
    const { sent, fetchImpl } = origin();
    const response = await proxy(get(path), env, fetchImpl);
    expect(response.status).toBe(404);
    expect(sent).toEqual([]);
  });

  test("only these files are routes, so /metrics and /readyz have no Function at all", () => {
    const files = readdirSync("functions", { recursive: true, encoding: "utf8" })
      .map((name) => name.replaceAll("\\", "/"))
      .filter((name) => name.endsWith(".ts") && !name.startsWith("_lib/") && !name.includes(".test."));
    expect(files.sort()).toEqual(["docs.ts", "healthz.ts", "openapi.json.ts", "v1/[[path]].ts"]);
  });

  test.each([
    ["docs", "/docs"],
    ["healthz", "/healthz"],
    ["openapi.json", "/openapi.json"],
    ["v1/[[path]]", "/v1/search"],
  ])("%s hands its request to the proxy", async (file, path) => {
    const route = await import(/* @vite-ignore */ `./${file}.ts`);
    const response: Response = await route.onRequest({ request: get(path), env: {} });
    expect(response.status).toBe(503);
  });
});

describe("what comes back", () => {
  test("a stream is passed on as it is, not read first", async () => {
    const stream = new ReadableStream<Uint8Array>(); // never says anything and never ends
    const upstream = new Response(stream, { headers: { "Content-Type": "text/event-stream" } });
    const response = await proxy(get("/v1/search"), env, origin(() => upstream).fetchImpl);
    expect(response.body).toBe(upstream.body);
    expect(response.headers.get("content-type")).toBe("text/event-stream");
  });

  test("status and cookies come back, and nothing may be cached", async () => {
    const headers = new Headers({ "Cache-Control": "public, max-age=600" });
    headers.append("Set-Cookie", "anv_s=abc; HttpOnly; Secure");
    headers.append("Set-Cookie", "other=1");
    const upstream = () => new Response('{"error":{}}', { status: 429, headers });
    const response = await proxy(get("/v1/history"), env, origin(upstream).fetchImpl);
    expect(response.status).toBe(429);
    expect(response.headers.getSetCookie()).toEqual(["anv_s=abc; HttpOnly; Secure", "other=1"]);
    expect(response.headers.get("cache-control")).toBe("no-store");
  });

  test.each([
    ["no secret", { ORIGIN_URL: env.ORIGIN_URL }],
    ["no origin", { ORIGIN_AUTH_SECRET: env.ORIGIN_AUTH_SECRET }],
    ["an origin that is not an address", { ...env, ORIGIN_URL: "soon" }],
    ["an origin without TLS", { ...env, ORIGIN_URL: "http://origin.example" }],
  ])("%s: 503 in our error shape, and nothing is sent", async (_, broken: Env) => {
    const { sent, fetchImpl } = origin();
    const response = await proxy(get("/v1/search"), broken, fetchImpl);
    expect(response.status).toBe(503);
    expect(response.headers.get("cache-control")).toBe("no-store");
    const { error } = (await response.json()) as { error: Record<string, string> };
    expect(error).toEqual({ code: "upstream_unavailable", message: expect.any(String), details: null, trace_id: expect.any(String) });
    expect(sent).toEqual([]);
  });

  test.each([301, 302, 303, 307, 308])("an origin redirect (%i) is not passed on: it names the origin", async (status) => {
    const location = "http://origin.example/v1/history";
    const { fetchImpl } = origin(() => new Response(null, { status, headers: { Location: location } }));
    const response = await proxy(get("/v1/history/"), env, fetchImpl);
    expect(response.status).toBe(404);
    expect(response.headers.has("location")).toBe(false);
    expect(await response.text()).not.toContain("origin.example");
  });

  test("an origin that cannot be reached: 502 in our error shape, without the reason", async () => {
    const down = async () => {
      throw new TypeError("connect ECONNREFUSED 100.64.0.1:443");
    };
    const response = await proxy(get("/v1/search"), env, down);
    expect(response.status).toBe(502);
    const text = await response.text();
    expect(JSON.parse(text).error.code).toBe("upstream_unavailable");
    expect(JSON.parse(text).error.message).toContain("offline right now");
    expect(text).not.toContain("100.64");
  });

  // Cloudflare and the tunnel answer for a machine that is off, with a page of their own instead of an error
  test.each([502, 504, 521, 522, 525, 530])("an edge error %i says that Anveshak is offline", async (status) => {
    const { fetchImpl } = origin(() => new Response("<html>edge.example</html>", { status }));
    const response = await proxy(get("/v1/search"), env, fetchImpl);
    expect(response.status).toBe(502);
    const text = await response.text();
    expect(JSON.parse(text).error.message).toContain("offline right now");
    expect(text).not.toContain("edge.example");
  });

  test("our own 503 is passed on with its words", async () => {
    const { fetchImpl } = origin(() => new Response("ours", { status: 503 }));
    const response = await proxy(get("/v1/search"), env, fetchImpl);
    expect([response.status, await response.text()]).toEqual([503, "ours"]);
  });
});
