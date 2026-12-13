import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import mark from "../../brand/icon-192.png";
import { cancel, type Format, type Level, search } from "./api";
import Results from "./Results";
import { announce, apply, blank, failure, type View } from "./view";

const TYPES: [string, Format | ""][] = [
  ["All", ""],
  ["Articles", "article"],
  ["Videos", "video"],
  ["Podcasts", "podcast"],
];
const LEVELS: Level[] = ["beginner", "intermediate", "advanced"];

type Running = { controller: AbortController; runId?: string };

export default function App() {
  const [text, setText] = useState("");
  const [type, setType] = useState<Format | "">("");
  const [level, setLevel] = useState<Level | "">("");
  const [view, setView] = useState<View | null>(null);
  const running = useRef<Running | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    function focusBox(event: globalThis.KeyboardEvent) {
      const typing = event.target instanceof Element && event.target.closest("input, textarea, select");
      if (event.key !== "/" || typing || event.ctrlKey || event.metaKey || event.altKey) return;
      event.preventDefault();
      box.current?.focus();
    }
    document.addEventListener("keydown", focusBox);
    return () => document.removeEventListener("keydown", focusBox);
  }, []);

  /** Ends the search in flight, if any: the server is told first, then the connection is closed. */
  function halt() {
    const current = running.current;
    if (!current) return;
    running.current = null;
    const close = () => current.controller.abort();
    if (current.runId) void cancel(current.runId).finally(close);
    else close();
  }

  async function run(query: string, types: Format | "", chosen: Level | "", threadId?: string) {
    halt();
    const mine: Running = { controller: new AbortController() };
    running.current = mine;
    setView(blank(query));
    try {
      await search(
        {
          text: query,
          stream: true,
          filters: { types: types ? [types] : [] },
          assumptions_override: chosen ? { audience_level: chosen } : {},
          thread_id: threadId,
        },
        (name, data) => {
          if (running.current !== mine) return; // a search that was stopped or replaced
          if (name === "ack") mine.runId = data.run_id;
          setView((now) => now && apply(now, name, data));
        },
        mine.controller.signal,
      );
      if (running.current === mine) running.current = null;
    } catch (error) {
      if (running.current !== mine) return;
      running.current = null;
      mine.controller.abort();
      setView((now) => now && failure(now, error));
    }
  }

  function submit(event?: FormEvent) {
    event?.preventDefault();
    const query = text.trim();
    if (!query) return box.current?.focus();
    setLevel(""); // a level chosen for the last question says nothing about this one
    void run(query, type, "");
  }

  function stop() {
    halt();
    setView((now) => now && { ...now, phase: "stopped" });
    box.current?.focus(); // the Stop button is about to go
  }

  function shortcuts(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) submit(event);
  }

  function chooseType(chosen: Format | "") {
    if (chosen === type) return;
    setType(chosen);
    if (view) void run(view.query, chosen, level, view.threadId);
  }

  function chooseLevel(chosen: Level | "") {
    if (chosen === level) return;
    setLevel(chosen);
    if (view) void run(view.query, type, chosen, view.threadId);
  }

  const guess = view?.assumed.audience_level;
  const formats = view?.assumed.formats;
  const answered = view && !view.refusal;

  return (
    <main className={view ? undefined : "start"}>
      <header>
        <h1>
          <img src={mark} alt="" width="40" height="40" />
          <span lang="hi">अन्वेषक</span> ANVESHAK
        </h1>
        <p>Describe what you need. Get the few best sources, or an honest “not found”.</p>
      </header>

      <form role="search" onSubmit={submit}>
        <label htmlFor="need">What do you need?</label>
        <textarea
          id="need"
          ref={box}
          rows={2}
          value={text}
          placeholder="Learn SQL joins in a weekend · SQL कैसे सीखें"
          aria-describedby="keys"
          onChange={(event) => setText(event.target.value)}
          onKeyDown={shortcuts}
        />
        <div className="row">
          <small id="keys">Ctrl+Enter searches. Press / to type.</small>
          {view?.phase === "searching" && (
            <button type="button" onClick={stop}>
              Stop
            </button>
          )}
          <button type="submit" className="primary">
            Search
          </button>
        </div>
        <div className="row tabs" role="group" aria-label="Type">
          {TYPES.map(([label, value]) => (
            <button key={label} type="button" aria-pressed={type === value} onClick={() => chooseType(value)}>
              {label}
            </button>
          ))}
        </div>
      </form>

      {view && <h2 className="query">{view.query}</h2>}

      {(guess !== undefined || level) && answered && (
        <div className="row chip">
          {guess !== undefined && <span>Assuming {guess === "unknown" ? "any" : guess} level</span>}
          <label>
            Level
            <select
              value={level || (LEVELS.includes(guess as Level) ? guess : "")}
              onChange={(event) => chooseLevel(event.target.value as Level | "")}
            >
              <option value="">Let Anveshak guess</option>
              {LEVELS.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          </label>
        </div>
      )}
      {!!formats?.length && answered && <p className="chip">Assuming you want: {formats.join(", ")}</p>}

      <p role="status" aria-live="polite" className={view?.refusal ? "banner" : "status"}>
        {view ? announce(view) : ""}
      </p>

      {view?.error && (
        <div role="alert" className="banner error">
          <p>{view.error.message}</p>
          {view.error.traceId && (
            <p>
              Reference: <code>{view.error.traceId}</code>
            </p>
          )}
        </div>
      )}
      {view?.caution && <p className="banner">This topic needs care. Check important points with a qualified person.</p>}
      {view?.degraded && <p className="banner">Some checks could not run, so results may be weaker than usual.</p>}

      {view?.state === "NOT_FOUND" && (
        <>
          <h2>Not found</h2>
          <p>
            {view.cards.length ? "Nothing we hold answers this well. These are the closest." : "We hold nothing close."}{" "}
            We will try to add this topic.
          </p>
        </>
      )}
      {!!view?.cards.length && <Results cards={view.cards} />}
    </main>
  );
}
