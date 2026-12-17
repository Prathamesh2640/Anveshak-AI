import { useEffect, useRef, useState } from "react";

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
/** Ours. Only a development server without one falls back to Cloudflare's published test key, which anyone passes. */
const siteKey = (): string =>
  import.meta.env.VITE_TURNSTILE_SITE_KEY || (import.meta.env.DEV ? "1x00000000000000000000AA" : "");

type Turnstile = {
  render: (into: Element, options: { sitekey: string; callback: (token: string) => void }) => string;
  remove: (widget: string) => void;
};
declare global {
  interface Window {
    turnstile?: Turnstile;
  }
}

/** The bot-check, the page's one dialog. Nothing of Cloudflare's is loaded until this is shown. */
export default function Challenge({ onToken, onCancel }: { onToken: (token: string) => void; onCancel: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const slot = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  const answer = useRef(onToken);
  answer.current = onToken;
  /** While a modal dialog is open the rest of the page cannot take the focus, so it closes before anyone is told. */
  const close = () => {
    dialog.current?.close();
    onCancel();
  };

  useEffect(() => {
    if (!dialog.current!.open) dialog.current!.showModal();
    let widget: string | undefined;
    const draw = () => {
      if (!window.turnstile) return setFailed(true);
      widget = window.turnstile.render(slot.current!, {
        sitekey: siteKey(),
        callback: (token) => {
          dialog.current?.close();
          answer.current(token);
        },
      });
    };
    let script = document.querySelector<HTMLScriptElement>(`script[src="${SCRIPT}"]`);
    if (window.turnstile) draw();
    else if (!script) {
      script = document.createElement("script");
      script.src = SCRIPT;
      document.head.append(script);
    }
    const broken = () => {
      script?.remove(); // so that the next check asks for it again
      setFailed(true);
    };
    script?.addEventListener("load", draw);
    script?.addEventListener("error", broken);
    return () => {
      script?.removeEventListener("load", draw);
      script?.removeEventListener("error", broken);
      if (widget !== undefined) window.turnstile?.remove(widget);
    };
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-labelledby="check"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <h2 id="check">One quick check</h2>
      <p>There have been a lot of requests from here. Show that you are a person and your search will run.</p>
      <div ref={slot} />
      {failed && <p role="alert">The check could not be loaded. Check your connection, then try again.</p>}
      <button type="button" onClick={close}>
        Cancel
      </button>
    </dialog>
  );
}
