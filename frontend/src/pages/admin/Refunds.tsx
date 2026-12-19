import { useState } from "react";
import { api, money, when } from "../../api";
import { ErrorBanner, Notice } from "../../components/ui";
import { errText, useLoad } from "../../hooks";

const RESULT_TEXT: Record<string, string> = {
  refunded: "Refunded. The money is on its way back.",
  already_refunded: "The bank had already returned this money. Marked as done.",
  failed: "Still could not reach the bank. Try again in a few minutes.",
};

/** Refunds the bank has not confirmed for a while. The background job keeps retrying; this is for a person to look. */
export default function Refunds() {
  const stuck = useLoad(api.stuckRefunds);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | "split" | null>(null);

  async function run(key: number | "split", fn: () => Promise<{ result: string }>) {
    setBusy(key); setError(null); setMsg(null);
    try { setMsg(RESULT_TEXT[(await fn()).result] ?? "Done."); stuck.reload(); } catch (e) { setError(errText(e)); } finally { setBusy(null); }
  }

  const d = stuck.data;
  const none = d && d.payments.length === 0 && d.split_money.length === 0;
  return (
    <>
      <Notice>
        A refund starts the moment a booking is cancelled or a late payment is found. If the bank has not confirmed it
        after {d?.threshold_minutes ?? 10} minutes, it is listed here. Retrying asks the bank first, so a refund is never made twice.
      </Notice>
      <ErrorBanner message={error ?? stuck.error} onClose={() => setError(null)} />
      {msg && <div className="banner info">{msg}</div>}
      {none && <p className="card muted">No stuck refunds. Everything that was refunded has been confirmed by the bank.</p>}

      {d && d.payments.length > 0 && (
        <div className="card">
          <h3>Booking refunds</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Booking</th><th>Customer</th><th className="num">Amount</th><th>Why</th><th>Problem</th><th>Since</th><th /></tr></thead>
              <tbody>{d.payments.map((p) => (
                <tr key={p.attempt_id}>
                  <td>#{p.booking_id}<div className="muted small">{p.provider} {p.charge_id}</div></td>
                  <td>{p.user_email ?? "phone sign-in"}</td>
                  <td className="num">{money(p.amount_cents)}</td>
                  <td className="small">{p.reason}</td>
                  <td className="small">{p.failures} failed {p.failures === 1 ? "try" : "tries"}{p.last_error && <div className="muted">{p.last_error}</div>}</td>
                  <td className="small">{when(p.since)}</td>
                  <td><button disabled={busy !== null} onClick={() => run(p.attempt_id, () => api.retryRefund(p.attempt_id))}>{busy === p.attempt_id ? "Trying..." : "Retry"}</button></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      )}

      {d && d.split_money.length > 0 && (
        <div className="card">
          <h3>Split-bill money</h3>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Entry</th><th>What</th><th className="num">Amount</th><th>Since</th></tr></thead>
              <tbody>{d.split_money.map((e) => (
                <tr key={e.entry_id}>
                  <td>#{e.entry_id} (share {e.share_id})</td>
                  <td>{e.kind === "refund" ? "Friend gets their share back" : "Booker is repaid what friends paid"}</td>
                  <td className="num">{money(e.amount_cents)}</td>
                  <td className="small">{when(e.since)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <button disabled={busy !== null} onClick={() => run("split", api.retrySplitRefunds)}>{busy === "split" ? "Trying..." : "Retry all split-bill refunds"}</button>
        </div>
      )}
      <p><button onClick={stuck.reload}>Refresh</button></p>
    </>
  );
}
