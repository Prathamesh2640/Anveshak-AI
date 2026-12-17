/** The API as the page uses it: same origin, the session in a cookie no script can read. */

export type Level = "beginner" | "intermediate" | "advanced";
export type Format = "article" | "video" | "podcast";
export type Bullet = { text: string; quote: string };
export type State = "FOUND" | "PARTIAL" | "NOT_FOUND" | "CANCELLED";

export type Card = {
  rank: number;
  id: string;
  url: string;
  title: string;
  source: string;
  type: string;
  duration_min: number | null;
  level: string | null;
  published: string | null;
  evidence_basis: string;
  why_matched: string;
  summary?: Bullet[] | null;
};

export type SearchIn = {
  text: string;
  stream: true;
  filters: { types: Format[] };
  assumptions_override: { audience_level?: Level };
  thread_id?: string;
};

/** A helpline shown with a crisis, as configured on the server. */
export type Helpline = {
  name: string;
  phone: string | null;
  url: string | null;
  languages: string[];
  hours: string | null;
};

export type Frame = { id?: string; event: string; data: string };

export const LOST = "The connection was lost before the answer was complete. Try again.";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly traceId?: string,
    readonly status?: number,
    readonly code?: string,
  ) {
    super(message);
  }
}

/** What we say for a refusal that the person can wait out; the server's own words for anything else. */
function explain(code: string | undefined, headers: Headers): string | undefined {
  const header = headers.get("retry-after");
  const wait = header && /^\d{1,7}$/.test(header) ? Number(header) : null;
  // the person's own clock time, rounded up so that they are not sent back a minute early
  const until = () => {
    const at = new Date(Math.ceil((Date.now() + wait! * 1000) / 60_000) * 60_000);
    return [at.getHours(), at.getMinutes()].map((part) => String(part).padStart(2, "0")).join(":");
  };
  switch (code) {
    case "quota_exceeded":
      return `You have reached today's limit. Try again ${wait === null ? "tomorrow" : `after ${until()}`}.`;
    case "rate_limited":
      return wait === null ? undefined : `Please wait ${wait} ${wait === 1 ? "second" : "seconds"}.`;
    case "blocked":
      return wait === null ? "Access is paused. Try again later." : `Access is paused until ${until()}.`;
    case "maintenance":
      return "Anveshak is paused for maintenance. Try again in a few minutes.";
  }
}

/** Yields the whole frames of `buffer` and returns what is left of an unfinished one. Comments are skipped. */
export function* parseSSE(buffer: string): Generator<Frame, string> {
  const blocks = buffer.split(/\r?\n\r?\n/);
  const rest = blocks.pop() ?? "";
  for (const block of blocks) {
    const frame: Frame = { event: "message", data: "" };
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (field === "data") data.push(value);
      else if (field === "event") frame.event = value;
      else if (field === "id") frame.id = value;
    }
    if (data.length) yield { ...frame, data: data.join("\n") };
  }
  return rest;
}

/** Every call of the page: our header, our cookie, and one error shape. */
export async function call(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers: { "X-Anv-Client": "web", ...(init.body ? { "Content-Type": "application/json" } : {}), ...init.headers },
  });
  if (response.ok) return response;
  const body = await response.json().catch(() => null);
  throw new ApiError(
    explain(body?.error?.code, response.headers) ?? body?.error?.message ?? `The server answered ${response.status}.`,
    body?.error?.trace_id ?? response.headers.get("x-request-id") ?? undefined,
    response.status,
    body?.error?.code,
  );
}

/** A plain 403 is how a caller without a session is answered. A ban is a 403 too, and says nothing about that. */
export function noSession(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && (error.code ?? "forbidden") === "forbidden";
}

/** Streams one search to `onEvent`. Throws when the stream ends before it has said how it ended. */
export async function search(
  body: SearchIn,
  onEvent: (name: string, data: any) => void,
  signal: AbortSignal,
  token?: string,
): Promise<void> {
  const headers: Record<string, string> = token ? { "X-Turnstile-Token": token } : {};
  const response = await call("/v1/search", { method: "POST", body: JSON.stringify(body), headers, signal });
  if (!response.body) throw new ApiError(LOST);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  let ended = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    const frames = parseSSE(rest + decoder.decode(value, { stream: true }));
    let next = frames.next();
    for (; !next.done; next = frames.next()) {
      const { event, data } = next.value;
      onEvent(event, JSON.parse(data));
      ended ||= event === "done" || event === "refusal" || event === "error";
    }
    rest = next.value;
  }
  if (!ended) throw new ApiError(LOST);
}

/** Asks the server to stop working. The page has already stopped listening, so a failure changes nothing. */
export async function cancel(runId: string): Promise<void> {
  try {
    await call(`/v1/search/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
      signal: AbortSignal.timeout(3000),
    });
  } catch {
    // closing the connection, which comes next, also stops the search
  }
}

export type HistoryItem = { run_id: string; query: string; state: State | null; created_at: string };
export type PastRun = {
  run_id: string;
  thread_id: string;
  query: string;
  state: State | null;
  degraded: boolean;
  /** absent from a server that does not keep it with the run */
  caution?: boolean;
  assumed: { audience_level?: string; formats?: string[] };
  results: Card[];
};
export type Verdict = "up" | "down" | "not_what_i_meant";

export async function history(): Promise<HistoryItem[]> {
  return (await (await call("/v1/history?limit=20")).json()).runs;
}

export async function pastRun(runId: string, signal: AbortSignal): Promise<PastRun> {
  return (await call(`/v1/runs/${encodeURIComponent(runId)}`, { signal })).json();
}

export async function exportData(): Promise<Blob> {
  return (await call("/v1/sessions/export")).blob();
}

export async function deleteData(): Promise<void> {
  try {
    await call("/v1/sessions/me", { method: "DELETE" });
  } catch (error) {
    if (!noSession(error)) throw error;
    // a request from a foreign origin is refused the same way: only a history that is refused too means nothing is held
    const held = await history().then(
      () => true,
      (again) => !noSession(again),
    );
    if (held) throw error;
  }
}

export async function sendFeedback(runId: string, cardId: string, kind: Verdict): Promise<void> {
  await call("/v1/feedback", { method: "POST", body: JSON.stringify({ run_id: runId, card_id: cardId, kind }) });
}
