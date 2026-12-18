import { useEffect, useState } from "react";
import { call } from "./api";

type Section = "search" | "baseline" | "attacks";
type Data = {
  release: string;
  scoreboard: Record<Section, Record<string, number | string>>;
  quota: { name: string; level: "plenty" | "low" | "out" }[] | null;
};
/** A figure's label, its name on the server, and whether it is a share of one, to be printed as a percentage. */
type Row = [label: string, name: string, share?: boolean];

const TABLES: [Section, string, string, Row[]][] = [
  [
    "search",
    "Search quality",
    "From our own test questions, over the pages we hold.",
    [
      ["Index built", "index_date"],
      ["Pages in the index", "cards"],
      ["Test queries", "queries"],
      ["Queries a person has graded", "graded_queries"],
      ["Ranking quality, nDCG@10, this search", "ndcg_at_10"],
      ["How high the first good result is, MRR", "mrr"],
      ["Test questions", "questions"],
      ["Answered though we hold no answer", "false_answer_rate", true],
      ["Said “not found” though we hold an answer", "over_abstention_rate", true],
      ["Quotes that were found in their page", "quote_pass_rate", true],
    ],
  ],
  [
    "baseline",
    "The same tests on a plain “search and summarise”",
    "A web search for the top five pages, then one summary: what this has to do better than.",
    [
      ["Ranking quality, nDCG@10, Tavily", "tavily_ndcg_at_10"],
      ["Ranking quality, nDCG@10, Exa", "exa_ndcg_at_10"],
      ["Answered though there is no answer", "false_answer_rate", true],
      ["Said “not found” though there is an answer", "over_abstention_rate", true],
    ],
  ],
  [
    "attacks",
    "Pages that try to take over the model",
    "Tested offline against a stand-in model that obeys every instruction it reads, which is the worst case.",
    [
      ["Attacks tried", "cases"],
      ["Reached the reader with no defences", "succeeded_without_defences"],
      ["Reached the reader with every defence", "succeeded_with_defences"],
      ["Links or images slipped into an answer", "links_leaked"],
      ["Secret marker leaked", "canary_leaks"],
    ],
  ],
];

function shown(value: number | string | undefined, share?: boolean): string {
  if (typeof value !== "number") return value ?? "not measured";
  return share ? `${Math.round(value * 1000) / 10}%` : String(value);
}

function Table({ caption, rows }: { caption: string; rows: [string, string][] }) {
  return (
    <table className="figures">
      <caption>{caption}</caption>
      <tbody>
        {rows.map(([label, value]) => (
          <tr key={label}>
            <th scope="row">{label}</th>
            <td>{value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const LEVELS = { plenty: "plenty left", low: "running low", out: "used up for today" };

export default function Trust() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState("");
  const status = import.meta.env.VITE_STATUS_URL;

  useEffect(() => {
    const controller = new AbortController();
    call("/v1/trust", { signal: controller.signal })
      .then((response) => response.json())
      .then(setData)
      .catch((failed: Error) => controller.signal.aborted || setError(failed.message));
    return () => controller.abort();
  }, []);

  return (
    <>
      <main>
        <h1>How far to trust Anveshak</h1>
        <p>What we have measured, and what we have not.</p>
        {error && (
          <p role="alert" className="banner error">
            {error}
          </p>
        )}
        {!data && !error && <p role="status">Loading…</p>}
        {data && (
          <>
            {TABLES.map(([section, title, about, rows]) => (
              <section key={section}>
                <h2>{title}</h2>
                <Table
                  caption={about}
                  rows={rows.map(([label, name, share]) => [label, shown(data.scoreboard[section]?.[name], share)])}
                />
              </section>
            ))}
            <section>
              <h2>Today’s free model quotas</h2>
              {data.quota ? (
                <Table
                  caption="Summaries are written by free models with a daily limit, which starts again at midnight UTC."
                  rows={data.quota.map((pool) => [pool.name, LEVELS[pool.level]])}
                />
              ) : (
                <p>The quota figures are not available just now.</p>
              )}
            </section>
            <p>
              Running release: <code>{data.release}</code>
            </p>
          </>
        )}
      </main>
      <footer>
        <a href="/">Search</a>
        <a href="/privacy.html">Privacy</a>
        {status && <a href={status}>Status page</a>}
      </footer>
    </>
  );
}
