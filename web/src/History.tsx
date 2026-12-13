import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { ApiError, deleteData, exportData, history, type HistoryItem, LOST } from "./api";
import { LABELS } from "./view";

type Props = {
  /** the last search that was kept: the list is read again when it changes */
  latest?: string;
  onOpen: (runId: string) => void;
  onDeleted: () => void;
};

function explain(error: unknown): string {
  if (!(error instanceof ApiError)) return LOST;
  return error.traceId ? `${error.message} Reference: ${error.traceId}` : error.message;
}

/** Keyboard focus follows the question that has just appeared. */
const focus = (element: HTMLElement | null) => element?.focus();

/** This session's searches, and what a person may do with everything it holds. */
export default function History({ latest, onOpen, onDeleted }: Props) {
  const [open, setOpen] = useState(false);
  /** null while it is read, "none" without a session: there is then nothing to export or delete */
  const [runs, setRuns] = useState<HistoryItem[] | "none" | null>(null);
  const [note, setNote] = useState("");
  const [asking, setAsking] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const remove = useRef<HTMLButtonElement>(null);
  const wasAsking = useRef(false);

  useEffect(() => {
    if (wasAsking.current && !asking) remove.current?.focus(); // back to where the question was asked from
    wasAsking.current = asking;
  }, [asking]);

  useEffect(() => {
    if (!open) return;
    let current = true;
    history().then(
      (read) => current && setRuns(read),
      (error) => {
        if (!current) return;
        setRuns("none");
        if (!(error instanceof ApiError && error.status === 403)) setNote(explain(error));
      },
    );
    return () => {
      current = false;
    };
  }, [open, latest]);

  function show(next: boolean) {
    setOpen(next);
    setRuns(null);
    setNote("");
    setAsking(false);
  }

  function escape(event: KeyboardEvent) {
    if (event.key !== "Escape" || !open) return;
    show(false);
    toggle.current?.focus();
  }

  async function download() {
    setNote("");
    try {
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await exportData());
      link.download = "anveshak-export.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
    } catch (error) {
      setNote(explain(error));
    }
  }

  async function erase() {
    setNote("");
    try {
      await deleteData();
      show(false);
      onDeleted();
    } catch (error) {
      setAsking(false);
      setNote(explain(error));
    }
  }

  return (
    <nav aria-label="Your searches" onKeyDown={escape}>
      <button ref={toggle} type="button" aria-expanded={open} onClick={() => show(!open)}>
        History
      </button>
      {open && (
        <section className="panel" aria-label="History">
          {runs === null && <p>Loading…</p>}
          {(runs === "none" || runs?.length === 0) && !note && <p>No searches yet.</p>}
          {Array.isArray(runs) && (
            <>
              <ul className="runs">
                {runs.map((run) => (
                  <li key={run.run_id}>
                    <button
                      type="button"
                      onClick={() => {
                        show(false);
                        onOpen(run.run_id);
                      }}
                    >
                      {run.query}
                    </button>
                    <small>
                      {run.state && `${LABELS[run.state]} · `}
                      {new Date(run.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })}
                    </small>
                  </li>
                ))}
              </ul>
              <div className="row">
                <button type="button" onClick={download}>
                  Export my data
                </button>
                {asking ? (
                  <>
                    <span>Delete your searches and feedback? This cannot be undone.</span>
                    <button type="button" className="danger" onClick={erase}>
                      Delete everything
                    </button>
                    <button type="button" ref={focus} onClick={() => setAsking(false)}>
                      Keep
                    </button>
                  </>
                ) : (
                  <button ref={remove} type="button" className="danger" onClick={() => setAsking(true)}>
                    Delete my data
                  </button>
                )}
              </div>
            </>
          )}
          <p aria-live="polite">{note}</p>
        </section>
      )}
    </nav>
  );
}
