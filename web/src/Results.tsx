import { useState } from "react";
import { type Card, sendFeedback, type Verdict } from "./api";

const EVIDENCE: Record<string, string> = {
  full_text: "Read from the full text",
  transcript: "Read from the transcript",
  show_notes: "Read from the show notes",
  metadata_only: "Judged from the title and description only",
};

/** A link only for a full http or https address: anything else from a server is shown as plain text. */
export function safeUrl(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

const VERDICTS: [Verdict, string, string][] = [
  ["up", "👍", "Helpful"],
  ["down", "👎", "Not helpful"],
  ["not_what_i_meant", "Not what I meant", "Not what I meant"],
];

/** One verdict for a card. The buttons stay focusable after a press, so the focus is not thrown away. */
function Feedback({ runId, card }: { runId: string; card: Card }) {
  const [sent, setSent] = useState<Verdict | null>(null);
  const [note, setNote] = useState("");

  async function press(kind: Verdict) {
    if (sent) return;
    setSent(kind);
    setNote("");
    try {
      await sendFeedback(runId, card.id, kind);
      setNote("Thanks");
    } catch {
      setSent(null);
      setNote("Not saved. Try again.");
    }
  }

  return (
    <div className="row feedback" role="group" aria-label={`Feedback on ${card.title}`}>
      {VERDICTS.map(([kind, face, label]) => (
        <button
          key={kind}
          type="button"
          aria-label={label}
          aria-pressed={sent === kind}
          aria-disabled={sent !== null}
          onClick={() => press(kind)}
        >
          {face}
        </button>
      ))}
      <small aria-live="polite">{note}</small>
    </div>
  );
}

function Result({ card, runId }: { card: Card; runId?: string }) {
  const url = safeUrl(card.url);
  return (
    <article>
      <h3>
        {url ? (
          <a href={url} target="_blank" rel="noopener noreferrer">
            {card.title} <span className="open">Open</span>
            <span aria-hidden="true"> ↗</span>
            <span className="hidden"> in a new tab</span>
          </a>
        ) : (
          card.title
        )}
      </h3>
      <ul className="meta">
        <li>{card.source}</li>
        <li>{card.type}</li>
        {card.level && <li>{card.level}</li>}
        {card.duration_min !== null && <li>{card.duration_min} min</li>}
        {card.published && (
          <li>
            <time dateTime={card.published}>{card.published}</time>
          </li>
        )}
        <li className="badge">{EVIDENCE[card.evidence_basis] ?? card.evidence_basis}</li>
      </ul>
      {card.why_matched && <p className="why">{card.why_matched}</p>}
      {card.summary && (
        <ul className="points">
          {card.summary.map((bullet, i) => (
            <li key={i}>
              <span>{bullet.text}</span>
              <q>{bullet.quote}</q>
            </li>
          ))}
        </ul>
      )}
      {runId && <Feedback key={runId} runId={runId} card={card} />}
    </article>
  );
}

/** `runId` is given once the search is kept: only then can it be answered with a verdict. */
export default function Results({ cards, runId }: { cards: Card[]; runId?: string }) {
  return (
    <ol className="results" aria-label="Results">
      {cards.map((card) => (
        <li key={card.id}>
          <Result card={card} runId={runId} />
        </li>
      ))}
    </ol>
  );
}
