import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { ApiError, cancel, type Format, type Helpline, type Level, pastRun, search } from "./api";
import Challenge from "./Challenge";
import History from "./History";
import Results, { safeUrl } from "./Results";
import Trust from "./Trust";
import { announce, apply, blank, failure, reopened, type View } from "./view";

const TYPES: [string, Format | ""][] = [
  ["All", ""],
  ["Articles", "article"],
  ["Videos", "video"],
  ["Podcasts", "podcast"],
];
const LEVELS: Level[] = ["beginner", "intermediate", "advanced"];

type Running = { controller: AbortController; runId?: string };

/** A saved search takes the focus when it appears: the button that opened it is gone. */
const focusHeading = (heading: HTMLElement | null) => heading?.focus();

function Helplines({ items }: { items: Helpline[] }) {
  return (
    <ul className="helplines" aria-label="Where to get help">
      {items.map((line, i) => {
        const digits = line.phone?.replace(/[^\d+]/g, "");
        const url = line.url && safeUrl(line.url);
        return (
          <li key={i}>
            <strong>{line.name}</strong>
            {line.phone && <span>{digits ? <a href={`tel:${digits}`}>{line.phone}</a> : line.phone}</span>}
            {line.url && <span>{url ? <a href={url} target="_blank" rel="noopener noreferrer">{line.url}</a> : line.url}</span>}
            {line.languages.length > 0 && <span>{line.languages.join(", ")}</span>}
            {line.hours && <span>{line.hours}</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** Two pages, and links between them that load afresh: no router to add. */
export default function App() {
  return window.location.pathname === "/trust" ? <Trust /> : <Home />;
}

function Home() {
  const [text, setText] = useState("");
  const [type, setType] = useState<Format | "">("");
  const [level, setLevel] = useState<Level | "">("");
  const [view, setView] = useState<View | null>(null);
  const [notice, setNotice] = useState(""); // said when there is no search on the page
  /** repeats the search that the server wants a bot-check for, with the token */
  const [check, setCheck] = useState<((token: string) => void) | null>(null);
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
    setCheck(null);
    const current = running.current;
    if (!current) return;
    running.current = null;
    const close = () => current.controller.abort();
    if (current.runId) void cancel(current.runId).finally(close);
    else close();
  }

  async function run(query: string, types: Format | "", chosen: Level | "", threadId?: string, token?: string) {
    halt();
    const mine: Running = { controller: new AbortController() };
    running.current = mine;
    setNotice("");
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
        token,
      );
      if (running.current === mine) running.current = null;
    } catch (error) {
      if (running.current !== mine) return;
      running.current = null;
      mine.controller.abort();
      if (error instanceof ApiError && error.code === "challenge_required") {
        if (!token) {
          setCheck(() => (passed: string) => {
            box.current?.focus(); // the dialog is about to go
            void run(query, types, chosen, threadId, passed);
          });
          return setView((now) => now && { ...now, phase: "check" });
        }
        error = new ApiError("The check did not pass. Try again later.", (error as ApiError).traceId);
      }
      setView((now) => now && failure(now, error));
    }
  }

  function dismiss() {
    setCheck(null);
    setView((now) => now && failure(now, new ApiError("The check was not completed, so nothing was searched.")));
    box.current?.focus();
  }

  /** Reopening uses the same slot as a search, so whichever a person asked for last is what they see. */
  async function openRun(runId: string) {
    halt();
    const mine: Running = { controller: new AbortController() };
    running.current = mine;
    setView(null);
    setNotice("Opening the saved search…");
    try {
      const run = await pastRun(runId, mine.controller.signal);
      if (running.current !== mine) return;
      running.current = null;
      setType("");
      setLevel("");
      setView(reopened(run));
    } catch (error) {
      if (running.current !== mine) return;
      running.current = null;
      setView(failure(blank(""), error));
    }
  }

  function clearAll() {
    halt();
    setText("");
    setType("");
    setLevel("");
    setView(null);
    setNotice("Your data was deleted.");
    box.current?.focus();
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
    if (view?.query) void run(view.query, chosen, level, view.threadId);
  }

  function chooseLevel(chosen: Level | "") {
    if (chosen === level) return;
    setLevel(chosen);
    if (view?.query) void run(view.query, type, chosen, view.threadId);
  }

  const guess = view?.assumed.audience_level;
  const formats = view?.assumed.formats;
  const answered = view && !view.refusal;

  return (
    <>
    <main className={view ? undefined : "start"}>
      <History
        latest={view?.phase === "done" && !view.saved ? view.runId : undefined}
        onOpen={openRun}
        onDeleted={clearAll}
      />

      <header>
        <h1>
          <img src="/icon-192.png" alt="" width="40" height="40" />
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

      {view?.query && (
        <h2 key={view.saved ? view.runId : "live"} tabIndex={-1} ref={view.saved ? focusHeading : undefined}>
          {view.query}
        </h2>
      )}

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
        {view ? announce(view) : notice}
      </p>

      {!!view?.resources?.length && <Helplines items={view.resources} />}
      {check && <Challenge onToken={check} onCancel={dismiss} />}

      {view?.error && (
        <div role="alert" className={view.error.code === "maintenance" ? "banner" : "banner error"}>
          <p>{view.error.message}</p>
          {view.error.traceId && view.error.code !== "maintenance" && (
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
      {!!view?.cards.length && (
        <Results cards={view.cards} runId={view.phase === "done" || view.saved ? view.runId : undefined} />
      )}
    </main>
    <footer>
      <a href="/trust">Trust</a>
      <a href="/privacy.html">Privacy</a>
      <a href="/takedown.html">Remove a page from Anveshak</a>
      <a href="https://github.com/Prathamesh2640/Anveshak-AI">Source code</a>
    </footer>
    </>
  );
}
