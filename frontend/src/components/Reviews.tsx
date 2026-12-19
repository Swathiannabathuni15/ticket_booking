import { useState, type FormEvent } from "react";
import { api, when } from "../api";
import { useAuth } from "../auth";
import { ErrorBanner } from "./ui";
import { errText, useLoad } from "../hooks";

const Stars = ({ n }: { n: number }) => <span className="stars" role="img" aria-label={`${n} out of 5 stars`}>{"★".repeat(n)}{"☆".repeat(5 - n)}</span>;

/** What viewers think. Anyone can read; only someone who has watched the movie (a paid booking whose show has started) can
 *  write one: the server decides, and this form only appears when it says so. Text is shown as plain text (React escapes it). */
export default function Reviews({ movieId, onChanged }: { movieId: number; onChanged: () => void }) {
  const { user, openSignIn } = useAuth();
  const data = useLoad(() => api.reviews(movieId), [movieId, user?.id]);
  const [stars, setStars] = useState(0);
  const [text, setText] = useState("");
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const d = data.data;

  async function save(e: FormEvent) {
    e.preventDefault();
    if (stars < 1) { setError("Choose 1 to 5 stars."); return; }
    setBusy(true); setError(null);
    try { await api.writeReview(movieId, stars, text.trim()); setEditing(false); data.reload(); onChanged(); }
    catch (err) { setError(errText(err)); } finally { setBusy(false); }
  }
  async function remove() {
    if (!confirm("Delete your review?")) return;
    try { await api.deleteReview(movieId); setStars(0); setText(""); data.reload(); onChanged(); } catch (err) { setError(errText(err)); }
  }
  function startEdit() { setStars(d?.mine?.stars ?? 0); setText(d?.mine?.text ?? ""); setEditing(true); }

  return (
    <section className="reviews" aria-label="Viewer reviews">
      <h2>Viewer reviews{d && d.count > 0 && <span className="muted small"> ★ {d.average?.toFixed(1)}/5 · {d.count}</span>}</h2>
      <ErrorBanner message={error ?? data.error} onClose={() => setError(null)} />
      {!user && <p className="muted"><button className="link" onClick={() => openSignIn()}>Sign in</button> to write a review after you have watched the movie.</p>}
      {user && d && !d.can_review && !d.mine && <p className="muted small">You can review this movie after you have watched it.</p>}
      {d?.can_review && (!d.mine || editing) && (
        <form className="card form review-form" onSubmit={save}>
          <div className="star-pick" role="radiogroup" aria-label="Your rating">
            {[1, 2, 3, 4, 5].map((n) => (
              <button type="button" key={n} role="radio" aria-checked={stars === n} aria-label={`${n} star${n > 1 ? "s" : ""}`}
                className={`star ${n <= stars ? "on" : ""}`} onClick={() => setStars(n)}>★</button>
            ))}
          </div>
          <label>Your review (optional)<textarea rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} placeholder="What did you think?" /></label>
          <div className="actions"><button className="primary" disabled={busy}>{busy ? "Saving..." : "Post review"}</button>
            {editing && <button type="button" onClick={() => setEditing(false)}>Cancel</button>}</div>
        </form>
      )}
      {d && d.items.length === 0 && <p className="muted">No reviews yet.</p>}
      <ul className="review-list">
        {d?.items.map((r) => (
          <li key={r.id} className={r.mine ? "mine" : ""}>
            <div><Stars n={r.stars} /> <strong>{r.mine ? "You" : r.author}</strong> <span className="muted small">{when(r.created_at)}</span></div>
            {r.text && <p>{r.text}</p>}
            {r.mine && !editing && <div className="actions"><button onClick={startEdit}>Edit</button><button onClick={remove}>Delete</button></div>}
          </li>
        ))}
      </ul>
    </section>
  );
}
