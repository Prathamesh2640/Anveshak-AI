/** The one way from the public site to our API. Cloudflare Pages does not route files under `_lib`. */

export type Env = { ORIGIN_URL?: string; ORIGIN_AUTH_SECRET?: string };
type Fetch = (url: string, init: RequestInit) => Promise<Response>;

// An allow-list: X-Origin-Auth, X-Client-IP, X-Forwarded-* and Forwarded from a client are never copied.
const COPIED = [
  "cookie",
  "content-type",
  "accept",
  "last-event-id",
  "origin",
  "x-turnstile-token",
  "x-request-id",
  "x-anv-client", // the API gives a cookie, and accepts changes with it, only to our own page
  "x-session-token", // the session of a caller that is not a browser
];
// No "%", "\" or ";": nothing here can turn into another path once the origin decodes it.
const PATHS = /^\/(v1\/[\w./-]*|healthz|openapi\.json|docs)$/;
const HEADERS_WITHIN_MS = 60_000; // until the answer starts; a stream may then run as long as it needs
// The API never answers these: they are Cloudflare or the tunnel speaking for a machine that is off.
const unreached = (status: number) => status === 502 || status === 504 || status >= 520;
const OFFLINE = "Anveshak is offline right now. It runs on a computer that is not always on. Try again later.";

function refuse(status: number, code: string, message: string): Response {
  const error = { code, message, details: null, trace_id: crypto.randomUUID() };
  return Response.json({ error }, { status, headers: { "Cache-Control": "no-store" } });
}

function originOf(env: Env): URL | null {
  try {
    const url = new URL(env.ORIGIN_URL ?? "");
    return url.protocol === "https:" ? url : null; // the secret never travels in the clear
  } catch {
    return null;
  }
}

export async function proxy(request: Request, env: Env, fetchImpl: Fetch): Promise<Response> {
  const asked = new URL(request.url);
  if (!PATHS.test(asked.pathname)) return refuse(404, "not_found", "Not Found");
  const target = originOf(env);
  if (!target || !env.ORIGIN_AUTH_SECRET) return refuse(503, "upstream_unavailable", "Anveshak is not available here.");
  target.pathname = asked.pathname;
  target.search = asked.search;

  const headers = new Headers();
  for (const name of COPIED) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  headers.set("X-Origin-Auth", env.ORIGIN_AUTH_SECRET);
  const address = request.headers.get("cf-connecting-ip");
  if (address) headers.set("X-Client-IP", address);

  const offline = () => refuse(502, "upstream_unavailable", OFFLINE);
  const slow = new AbortController();
  const timer = setTimeout(() => slow.abort(), HEADERS_WITHIN_MS);
  try {
    const answer = await fetchImpl(target.href, {
      method: request.method,
      headers,
      body: request.body,
      redirect: "manual",
      signal: AbortSignal.any([request.signal, slow.signal]), // a client that leaves stops the search too
      duplex: "half", // needed by Node to send a stream; Workers ignore it
    } as RequestInit);
    if (unreached(answer.status)) return offline();
    // A redirect from the origin names the origin's host, and could send the body and token there in the clear.
    if (answer.status >= 300 && answer.status < 400) return refuse(404, "not_found", "Not Found");
    const response = new Response(answer.body, answer);
    response.headers.set("Cache-Control", "no-store");
    return response;
  } catch {
    return offline();
  } finally {
    clearTimeout(timer);
  }
}
