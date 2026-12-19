import { useEffect, useRef } from "react";

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";

type Turnstile = {
  render: (el: HTMLElement, opts: { sitekey: string; callback: (t: string) => void; "expired-callback": () => void; "error-callback": () => void }) => string;
  remove: (id: string) => void;
};
declare global { interface Window { turnstile?: Turnstile } }

let loading: Promise<Turnstile> | null = null;
/** Download Cloudflare's script only when a captcha is actually needed (most people never see one). */
export function loadTurnstile(): Promise<Turnstile> {
  if (window.turnstile) return Promise.resolve(window.turnstile);
  loading ??= new Promise<Turnstile>((resolve, reject) => {
    const s = document.createElement("script");
    s.src = SCRIPT; s.async = true;
    s.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("captcha missing")));
    s.onerror = () => { loading = null; reject(new Error("captcha blocked")); };
    document.head.appendChild(s);
  });
  return loading;
}

/** The "are you human" box. `onToken(null)` when the answer expires, so the form can disable Log in. */
export default function Captcha({ siteKey, onToken }: { siteKey: string; onToken: (token: string | null) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const failed = useRef(false);
  useEffect(() => {
    let id: string | null = null;
    let gone = false;
    loadTurnstile().then((ts) => {
      if (gone || !box.current) return;
      id = ts.render(box.current, {
        sitekey: siteKey,
        callback: (t) => onToken(t),
        "expired-callback": () => onToken(null),
        "error-callback": () => onToken(null),
      });
    }).catch(() => { failed.current = true; if (box.current) box.current.textContent = "The captcha could not load. Check your connection or ad blocker and try again."; });
    return () => { gone = true; if (id && window.turnstile) window.turnstile.remove(id); };
  }, [siteKey, onToken]);
  return <div ref={box} className="captcha" aria-label="Captcha" />;
}
