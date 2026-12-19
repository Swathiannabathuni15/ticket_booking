import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ApiError, money, when, type ShareView } from "../api";
import { payWithRazorpay } from "../razorpay";
import { ErrorBanner, Loading, StatusBadge } from "../components/ui";
import { errText } from "../hooks";

/** Public page: a friend opens their signed link. No login. */
export default function SharePayPage() {
  const token = useParams().token!;
  const [view, setView] = useState<ShareView | null>(null);
  const [fatal, setFatal] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [razorpay, setRazorpay] = useState(false);     // real (test-mode) payment through Razorpay's window
  const [waiting, setWaiting] = useState(false);       // paid in Razorpay's window; our confirmation is still on its way
  useEffect(() => { api.config().then((c) => setRazorpay(c.payment_provider === "razorpay")).catch(() => setRazorpay(false)); }, []);
  // If our confirmation call was lost, the webhook settles the share: keep looking until it shows as paid.
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => { api.viewShare(token).then((v) => { setView(v); if (v.status !== "unpaid") setWaiting(false); }).catch(() => {}); }, 3000);
    return () => clearInterval(t);
  }, [waiting, token]);

  useEffect(() => {
    api.viewShare(token).then(setView).catch((e) => {
      setFatal(e instanceof ApiError && e.status === 410 ? "This payment link has expired. Ask your friend for a new one."
        : e instanceof ApiError && e.status === 404 ? "This payment link isn't valid. Check you copied the whole link."
        : errText(e));
    });
  }, [token]);

  async function payWithWindow() {
    const order = await api.shareOrder(token);                  // the same order every time for this share
    const r = await payWithRazorpay(order);
    if (r.kind === "closed") { if (r.failure) setError(`${r.failure} Nothing was charged. You can try again.`); return; }
    try {
      const s = await api.shareVerify(token, { razorpay_order_id: r.orderId, razorpay_payment_id: r.paymentId, razorpay_signature: r.signature });
      setView((v) => v && { ...v, status: s.status });
    } catch (e) {
      if (e instanceof ApiError && e.status === 400) { setError(errText(e)); return; }
      setWaiting(true);                                           // can't tell: the webhook will settle it
    }
  }

  async function pay() {
    setBusy(true); setError(null);
    try {
      if (razorpay) { await payWithWindow(); return; }
      const s = await api.payShare(token); setView((v) => v && { ...v, status: s.status });
    } catch (e) { setError(e instanceof ApiError ? e.message : e instanceof Error ? e.message : "Unexpected error"); }
    finally { setBusy(false); }
  }

  if (fatal) return <div className="card narrow"><h1>Link problem</h1><p className="error-text">{fatal}</p></div>;
  if (!view) return <Loading />;
  return (
    <div className="card narrow">
      <h1>Pay your share</h1>
      <h3>{view.movie_title}</h3>
      <p className="muted">{when(view.starts_at)} - seats {view.seats.join(", ")}</p>
      <p>Hi {view.name}, your share is</p>
      <p className="total">{money(view.amount_cents)} <StatusBadge status={view.status} /></p>
      <ErrorBanner message={error} />
      {waiting && view.status === "unpaid" && <p className="muted">Confirming your payment... it's safe to close this page.</p>}
      {view.status === "unpaid" && !waiting && <button className="primary" disabled={busy} onClick={pay}>{busy ? "Processing..." : `Pay ${money(view.amount_cents)}`}</button>}
      {view.status === "paid" && <p className="success">Paid - thank you!</p>}
      {view.status === "cancelled" && <p className="error-text">This split was cancelled. Nothing to pay.</p>}
      <p className="muted small">{razorpay ? "Payments are handled securely by Razorpay (test mode: no real money)." : "Demo payment: no real card is charged."}</p>
    </div>
  );
}
