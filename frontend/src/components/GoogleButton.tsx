import { useEffect, useRef } from "react";

const SCRIPT = "https://accounts.google.com/gsi/client";

type Gsi = {
  accounts: { id: {
    initialize: (o: { client_id: string; callback: (r: { credential?: string }) => void; ux_mode?: string }) => void;
    renderButton: (el: HTMLElement, o: Record<string, unknown>) => void;
  } };
};
declare global { interface Window { google?: Gsi } }

let loading: Promise<Gsi> | null = null;
/** Google's script is only downloaded when someone opens the sign-in window. */
function loadGoogle(): Promise<Gsi> {
  if (window.google?.accounts) return Promise.resolve(window.google);
  loading ??= new Promise<Gsi>((resolve, reject) => {
    const s = document.createElement("script");
    s.src = SCRIPT; s.async = true; s.defer = true;
    s.onload = () => (window.google?.accounts ? resolve(window.google) : reject(new Error("missing")));
    s.onerror = () => { loading = null; reject(new Error("blocked")); };
    document.head.appendChild(s);
  });
  return loading;
}

/** Google's own sign-in button. It hands us an ID token; the SERVER checks it (we never trust the browser's word). */
export default function GoogleButton({ clientId, onCredential, onError }: {
  clientId: string; onCredential: (credential: string) => void; onError: (message: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const cb = useRef(onCredential);
  cb.current = onCredential;
  useEffect(() => {
    let gone = false;
    loadGoogle().then((g) => {
      if (gone || !box.current) return;
      g.accounts.id.initialize({ client_id: clientId, callback: (r) => { if (r.credential) cb.current(r.credential); } });
      g.accounts.id.renderButton(box.current, { theme: "outline", size: "large", width: 320, text: "continue_with", shape: "pill" });
    }).catch(() => onError("Google sign-in could not load. Check your connection or ad blocker, or use another way to sign in."));
    return () => { gone = true; };
  }, [clientId, onError]);
  return <div ref={box} className="google-btn" aria-label="Continue with Google" />;
}
