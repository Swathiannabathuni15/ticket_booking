import { useEffect, useState } from "react";
import { api, money, type Booking, type Snack } from "../api";
import { ErrorBanner } from "./ui";
import { errText } from "../hooks";

/** At checkout, before paying: add food and an offer code. The server works out every price; this only sends the code and
 *  the quantities. Once payment has started the price is fixed and the server says so. */
export default function Extras({ booking, onChange }: { booking: Booking; onChange: (b: Booking) => void }) {
  const [menu, setMenu] = useState<Snack[]>([]);
  const [qty, setQty] = useState<Record<number, number>>({});
  const [code, setCode] = useState(booking.coupon_code ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => { api.snacks().then(setMenu).catch(() => setMenu([])); }, []);
  // what the booking already has (a reload, or coming back from another tab)
  useEffect(() => {
    const have: Record<number, number> = {};
    for (const x of booking.snacks) { const m = menu.find((s) => s.name === x.name); if (m) have[m.id] = x.qty; }
    setQty(have);
  }, [booking.snacks, menu]);

  const lines = Object.entries(qty).filter(([, q]) => q > 0).map(([id, q]) => ({ snack_id: Number(id), qty: q }));
  const foodTotal = lines.reduce((sum, l) => sum + l.qty * (menu.find((s) => s.id === l.snack_id)?.price_cents ?? 0), 0);

  async function apply() {
    setBusy(true); setError(null); setSaved(null);
    try {
      const b = await api.setExtras(booking.id, code.trim() || null, lines);
      onChange(b);
      setSaved(b.discount_cents > 0 ? `Offer applied: you save ${money(b.discount_cents)}.` : "Updated.");
    } catch (e) { setError(errText(e)); } finally { setBusy(false); }
  }

  if (menu.length === 0 && !booking.coupon_code) {
    return (
      <details className="extras"><summary>Have an offer code?</summary>
        <ErrorBanner message={error} onClose={() => setError(null)} />
        <CodeRow code={code} setCode={setCode} busy={busy} apply={apply} />{saved && <p className="success small">{saved}</p>}
      </details>
    );
  }
  return (
    <section className="extras card" aria-label="Food and offers">
      <h3>Add food 🍿 <span className="muted small">(collect at the counter)</span></h3>
      <ErrorBanner message={error} onClose={() => setError(null)} />
      <ul className="menu">
        {menu.map((s) => (
          <li key={s.id}>
            <div><strong>{s.name}</strong>{s.description && <div className="muted small">{s.description}</div>}</div>
            <span>{money(s.price_cents)}</span>
            <span className="stepper">
              <button type="button" aria-label={`Fewer ${s.name}`} disabled={!qty[s.id]} onClick={() => setQty({ ...qty, [s.id]: Math.max(0, (qty[s.id] ?? 0) - 1) })}>−</button>
              <output aria-label={`${s.name} quantity`}>{qty[s.id] ?? 0}</output>
              <button type="button" aria-label={`More ${s.name}`} disabled={(qty[s.id] ?? 0) >= 10} onClick={() => setQty({ ...qty, [s.id]: (qty[s.id] ?? 0) + 1 })}>+</button>
            </span>
          </li>
        ))}
      </ul>
      <CodeRow code={code} setCode={setCode} busy={busy} apply={apply} />
      <p className="muted small">Food now: {money(foodTotal)}. Press Apply to add it to your total.</p>
      {saved && <p className="success small">{saved}</p>}
    </section>
  );
}

function CodeRow({ code, setCode, busy, apply }: { code: string; setCode: (c: string) => void; busy: boolean; apply: () => void }) {
  return (
    <div className="code-row">
      <input value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} placeholder="Offer code" maxLength={40} aria-label="Offer code" autoCapitalize="characters" />
      <button type="button" disabled={busy} onClick={apply}>{busy ? "..." : "Apply"}</button>
    </div>
  );
}
