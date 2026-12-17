/** What the page shows for one search, and how each event of its stream changes it. */
import { ApiError, type Card, type Helpline, LOST, type PastRun, type State } from "./api";

export type View = {
  phase: "searching" | "check" | "done" | "stopped" | "failed";
  query: string;
  runId?: string;
  threadId?: string;
  /** what the server guessed because the request did not say */
  assumed: { audience_level?: string; formats?: string[] };
  state?: State;
  degraded: boolean;
  caution: boolean;
  cards: Card[];
  refusal?: string;
  resources?: Helpline[];
  /** opened from history rather than searched just now */
  saved?: boolean;
  error?: { message: string; traceId?: string; code?: string };
};

export const blank = (query: string, phase: View["phase"] = "searching"): View => ({
  phase,
  query,
  assumed: {},
  degraded: false,
  caution: false,
  cards: [],
});

export const reopened = (run: PastRun): View => ({
  ...blank(run.query, run.state === "CANCELLED" ? "stopped" : "done"),
  runId: run.run_id,
  threadId: run.thread_id,
  assumed: run.assumed,
  state: run.state ?? undefined,
  degraded: run.degraded,
  caution: run.caution ?? false,
  cards: run.results,
  saved: true,
});

const FAILURES: Record<string, string> = {
  timeout: "The search took too long. Try again.",
  upstream_unavailable: "Search is unavailable. Try again.",
};

export function apply(view: View, name: string, data: any): View {
  switch (name) {
    case "ack":
      return { ...view, runId: data.run_id, threadId: data.thread_id };
    case "assumptions":
      return { ...view, assumed: data.values };
    case "state":
      return { ...view, state: data.state, degraded: data.degraded, caution: data.caution };
    case "card":
      return { ...view, cards: [...view.cards, data] };
    case "summary":
      return {
        ...view,
        cards: view.cards.map((card) => (card.id === data.card_id ? { ...card, summary: data.bullets } : card)),
      };
    case "refusal":
      // no "done" follows a refusal
      return { ...view, phase: "done", refusal: data.message, resources: data.resources ?? [] };
    case "done":
      return { ...view, phase: data.cancelled ? "stopped" : "done", degraded: view.degraded || !!data.degraded };
    case "error":
      return {
        ...view,
        phase: "failed",
        error: { message: FAILURES[data.code] ?? "Something went wrong. Try again.", traceId: data.trace_id },
      };
    default:
      return view;
  }
}

export function failure(view: View, error: unknown): View {
  const known = error instanceof ApiError;
  return {
    ...view,
    phase: "failed",
    error: known ? { message: error.message, traceId: error.traceId, code: error.code } : { message: LOST },
  };
}

export const LABELS: Record<State, string> = {
  FOUND: "Good match",
  PARTIAL: "Partial match",
  NOT_FOUND: "Not found",
  CANCELLED: "Stopped",
};

/** The one line that a screen reader is told as the search moves on. */
export function announce(view: View): string {
  const count = `${view.cards.length} ${view.cards.length === 1 ? "result" : "results"}`;
  if (view.refusal) return view.refusal;
  if (view.phase === "check") return "One quick check is needed before this search can run.";
  if (view.phase === "searching") return view.cards.length ? `Searching. ${count} so far.` : "Searching…";
  if (view.phase === "stopped") return `Stopped. ${count}.`;
  if (view.phase === "failed") return "";
  const answer =
    view.state === "NOT_FOUND" ? "Not found." : view.state ? `${count}. ${LABELS[view.state]}.` : `${count}.`;
  return view.saved ? `Saved search. ${answer}` : answer;
}
