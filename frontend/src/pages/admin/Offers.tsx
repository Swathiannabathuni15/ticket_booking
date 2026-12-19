import { useState, type FormEvent } from "react";
import { api, money, type Coupon, type CouponIn, type SnackAdmin } from "../../api";
import { ErrorBanner, Notice } from "../../components/ui";
import { errText, useLoad } from "../../hooks";

const NEW_COUPON: { code: string; description: string; kind: "percent" | "flat"; value: string; cap: string; min: string; uses: string; perUser: string } = { code: "", description: "", kind: "percent", value: "10", cap: "", min: "", uses: "", perUser: "1" };

const rupeesToCents = (v: string): number | null => (v.trim() === "" ? null : Math.round(Number(v) * 100));

function couponText(c: Coupon): string {
  const what = c.kind === "percent" ? `${c.value}% off${c.max_discount_cents ? ` (up to ${money(c.max_discount_cents)})` : ""}` : `${money(c.value)} off`;
  const rules = [c.min_order_cents ? `min ${money(c.min_order_cents)}` : "", c.max_uses ? `${c.max_uses} uses` : "", `${c.per_user_limit} per person`].filter(Boolean);
  return `${what} · ${rules.join(" · ")}`;
}

function Coupons() {
  const list = useLoad(api.adminCoupons);
  const [f, setF] = useState(NEW_COUPON);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function add(e: FormEvent) {
    e.preventDefault(); setBusy(true); setError(null);
    const body: CouponIn = {
      code: f.code.trim().toUpperCase(), description: f.description.trim(), kind: f.kind,
      value: f.kind === "percent" ? Number(f.value) : Math.round(Number(f.value) * 100),
      max_discount_cents: rupeesToCents(f.cap), min_order_cents: rupeesToCents(f.min) ?? 0,
      valid_from: null, valid_until: null, max_uses: f.uses ? Number(f.uses) : null, per_user_limit: Number(f.perUser) || 1, active: true,
    };
    try { await api.createCoupon(body); setF(NEW_COUPON); list.reload(); } catch (err) { setError(errText(err)); } finally { setBusy(false); }
  }
  async function toggle(c: Coupon) {
    setError(null);
    const { id, used: _used, ...rest } = c; void _used;
    try { await api.updateCoupon(id, { ...rest, active: !c.active }); list.reload(); } catch (err) { setError(errText(err)); }
  }

  return (
    <div className="card">
      <h3>Offer codes</h3>
      <ErrorBanner message={error ?? list.error} onClose={() => setError(null)} />
      {list.data?.length === 0 && <p className="muted">No codes yet.</p>}
      <ul className="rule-list">
        {list.data?.map((c) => (
          <li key={c.id} className={c.active ? "" : "off"}>
            <div><strong>{c.code}</strong> <span className="muted small">used {c.used}×</span>
              <div className="muted small">{c.description && `${c.description} — `}{couponText(c)}</div></div>
            <div className="actions"><button onClick={() => toggle(c)}>{c.active ? "Turn off" : "Turn on"}</button></div>
          </li>
        ))}
      </ul>
      <form className="form" onSubmit={add}>
        <h4>New code</h4>
        <div className="row">
          <label>Code<input value={f.code} onChange={(e) => setF({ ...f, code: e.target.value.toUpperCase() })} placeholder="WELCOME10" required minLength={3} maxLength={40} pattern="[A-Za-z0-9_\-]+" /></label>
          <label>Description<input value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} placeholder="10% off your first booking" maxLength={200} /></label>
        </div>
        <div className="row">
          <label>Type<select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value as "percent" | "flat" })}><option value="percent">Percent</option><option value="flat">Flat amount</option></select></label>
          <label>{f.kind === "percent" ? "Percent off" : "Rupees off"}<input type="number" min={1} max={f.kind === "percent" ? 100 : undefined} step="any" value={f.value} onChange={(e) => setF({ ...f, value: e.target.value })} required /></label>
          {f.kind === "percent" && <label>Most it can take off (₹, optional)<input type="number" min={1} step="any" value={f.cap} onChange={(e) => setF({ ...f, cap: e.target.value })} /></label>}
        </div>
        <div className="row">
          <label>Minimum ticket total (₹, optional)<input type="number" min={0} step="any" value={f.min} onChange={(e) => setF({ ...f, min: e.target.value })} /></label>
          <label>Total uses (optional)<input type="number" min={1} value={f.uses} onChange={(e) => setF({ ...f, uses: e.target.value })} /></label>
          <label>Uses per person<input type="number" min={1} max={100} value={f.perUser} onChange={(e) => setF({ ...f, perUser: e.target.value })} /></label>
        </div>
        <button className="primary" disabled={busy}>{busy ? "Saving..." : "Add code"}</button>
      </form>
    </div>
  );
}

function Menu() {
  const list = useLoad(api.adminSnacks);
  const [name, setName] = useState("");
  const [price, setPrice] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function act(fn: () => Promise<unknown>) { setError(null); try { await fn(); list.reload(); } catch (e) { setError(errText(e)); } }
  const save = (s: SnackAdmin, changes: Partial<SnackAdmin>) =>
    act(() => api.updateSnack(s.id, { name: s.name, description: s.description, price_cents: s.price_cents, active: s.active, ...changes }));

  return (
    <div className="card">
      <h3>Food menu</h3>
      <Notice>A price change only affects new orders. Food already ordered keeps the name and price it was sold at.</Notice>
      <ErrorBanner message={error ?? list.error} onClose={() => setError(null)} />
      <ul className="rule-list">
        {list.data?.map((s) => (
          <li key={s.id} className={s.active ? "" : "off"}>
            <div><strong>{s.name}</strong> <span className="muted">{money(s.price_cents)}</span></div>
            <div className="actions">
              <button onClick={() => { const v = prompt(`New price for ${s.name} (₹)`, String(s.price_cents / 100)); if (v && Number(v) > 0) save(s, { price_cents: Math.round(Number(v) * 100) }); }}>Change price</button>
              <button onClick={() => save(s, { active: !s.active })}>{s.active ? "Remove from menu" : "Put back"}</button>
            </div>
          </li>
        ))}
      </ul>
      <form className="form row" onSubmit={(e) => { e.preventDefault(); act(async () => { await api.createSnack({ name: name.trim(), description: "", price_cents: Math.round(Number(price) * 100), active: true }); setName(""); setPrice(""); }); }}>
        <label>Item<input value={name} onChange={(e) => setName(e.target.value)} placeholder="Large popcorn" required maxLength={100} /></label>
        <label>Price (₹)<input type="number" min={1} step="any" value={price} onChange={(e) => setPrice(e.target.value)} required /></label>
        <button className="primary">Add item</button>
      </form>
    </div>
  );
}

export default function Offers() {
  return (<><Coupons /><Menu /></>);
}
