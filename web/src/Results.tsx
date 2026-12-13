import type { Card } from "./api";

const EVIDENCE: Record<string, string> = {
  full_text: "Read from the full text",
  transcript: "Read from the transcript",
  show_notes: "Read from the show notes",
  metadata_only: "Judged from the title and description only",
};

/** A link only for a full http or https address: anything else from a server is shown as plain text. */
function safeUrl(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function Result({ card }: { card: Card }) {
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
    </article>
  );
}

export default function Results({ cards }: { cards: Card[] }) {
  return (
    <ol className="results" aria-label="Results">
      {cards.map((card) => (
        <li key={card.id}>
          <Result card={card} />
        </li>
      ))}
    </ol>
  );
}
