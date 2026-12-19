"""Movie pages (story, cast, trailer) and viewer reviews (app/routers/reviews.py)."""

from datetime import UTC, datetime, timedelta

from app.models import Booking, Review, Showtime
from tests.conftest import admin_headers, book_seat_pending, make_showtime_with_seats, signup_and_login


def _watched(client, db, email="viewer@example.com", started=True):
    """A user with a PAID booking for a show that has (or has not yet) started. Returns (headers, movie_id)."""
    h = signup_and_login(client, email)
    st = make_showtime_with_seats(client, rows=1, seats_per_row=2)
    b = book_seat_pending(client, h, st["seats"][0]["id"])
    assert (
        client.post(
            "/payments", json={"booking_id": b["id"]}, headers={**h, "Idempotency-Key": f"k-{email}"}
        ).status_code
        == 201
    )
    show = db.get(Showtime, st["showtime_id"])
    show.starts_at = datetime.now(UTC) + timedelta(hours=-3 if started else 3)
    db.commit()
    return h, show.movie_id


def test_the_movie_page_shows_story_cast_and_trailer_set_by_an_admin(client):
    admin = admin_headers(client)
    mid = (
        make_showtime_with_seats(client)["movie_id"]
        if False
        else client.post("/movies", json={"title": "Page Test", "duration_minutes": 100}, headers=admin).json()["id"]
    )
    plain = client.get(f"/movies/{mid}").json()
    assert plain["overview"] is None and plain["cast"] == [] and plain["trailer_youtube_id"] is None
    r = client.patch(
        f"/movies/{mid}",
        headers=admin,
        json={
            "overview": "A heist in the rain.",
            "trailer_youtube_id": "dQw4w9WgXcQ",
            "cast": [{"name": "Actor One", "character": "Raju"}, {"name": "Actor Two"}],
        },
    )
    assert r.status_code == 200
    got = client.get(f"/movies/{mid}").json()
    assert got["overview"] == "A heist in the rain." and got["trailer_youtube_id"] == "dQw4w9WgXcQ"
    assert got["cast"] == [{"name": "Actor One", "character": "Raju"}, {"name": "Actor Two", "character": ""}]
    assert got["review_count"] == 0 and got["viewer_rating"] is None


def test_only_a_plain_youtube_id_is_accepted_as_a_trailer(client):
    admin = admin_headers(client)
    mid = client.post("/movies", json={"title": "T", "duration_minutes": 90}, headers=admin).json()["id"]
    for bad in ["https://evil.example/x", "javascript:alert(1)", "short", "dQw4w9WgXcQ&autoplay=1"]:
        assert client.patch(f"/movies/{mid}", headers=admin, json={"trailer_youtube_id": bad}).status_code == 422


def test_people_cannot_edit_the_movie_page(client):
    admin = admin_headers(client)
    mid = client.post("/movies", json={"title": "T", "duration_minutes": 90}, headers=admin).json()["id"]
    user = signup_and_login(client, "u@example.com")
    assert client.patch(f"/movies/{mid}", headers=user, json={"overview": "x"}).status_code == 403


def test_someone_who_watched_can_review_and_the_average_updates(client, db):
    h, mid = _watched(client, db)
    assert client.get(f"/movies/{mid}/reviews", headers=h).json()["can_review"] is True
    r = client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 4, "text": "  Loved it  "})
    assert r.status_code == 200 and r.json()["text"] == "Loved it" and r.json()["author"] == "vi***"
    page = client.get(f"/movies/{mid}/reviews").json()
    assert page["count"] == 1 and page["average"] == 4.0 and page["items"][0]["author"] == "vi***"
    assert "viewer@example.com" not in str(page)  # never the whole address
    assert client.get(f"/movies/{mid}").json()["viewer_rating"] == 4.0


def test_a_second_review_replaces_the_first(client, db):
    h, mid = _watched(client, db)
    client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 2})
    client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 5, "text": "Grew on me"})
    page = client.get(f"/movies/{mid}/reviews", headers=h).json()
    assert page["count"] == 1 and page["average"] == 5.0 and page["mine"]["text"] == "Grew on me"
    assert page["items"][0]["mine"] is True


def test_you_cannot_review_a_movie_you_have_not_watched(client, db):
    h, mid = _watched(client, db, started=False)  # paid, but the show is still ahead
    assert client.get(f"/movies/{mid}/reviews", headers=h).json()["can_review"] is False
    assert client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 5}).status_code == 403
    stranger = signup_and_login(client, "stranger@example.com")
    assert client.put(f"/movies/{mid}/reviews/mine", headers=stranger, json={"stars": 5}).status_code == 403
    assert client.put(f"/movies/{mid}/reviews/mine", json={"stars": 5}).status_code == 401


def test_a_cancelled_booking_does_not_count_as_watched(client, db):
    h, mid = _watched(client, db)
    db.query(Booking).update({"status": "cancelled"})
    db.commit()
    assert client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 5}).status_code == 403


def test_stars_and_length_are_validated(client, db):
    h, mid = _watched(client, db)
    for bad in [{"stars": 0}, {"stars": 6}, {"stars": 3, "text": "x" * 1001}]:
        assert client.put(f"/movies/{mid}/reviews/mine", headers=h, json=bad).status_code == 422


def test_html_in_a_review_is_stored_as_plain_text(client, db):
    h, mid = _watched(client, db)
    client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 3, "text": "<script>alert(1)</script>"})
    assert (
        client.get(f"/movies/{mid}/reviews").json()["items"][0]["text"] == "<script>alert(1)</script>"
    )  # the page escapes it


def test_you_can_delete_your_review_and_an_admin_can_delete_any(client, db):
    h, mid = _watched(client, db)
    client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 1, "text": "rude words"})
    rid = client.get(f"/movies/{mid}/reviews").json()["items"][0]["id"]
    admin = admin_headers(client)
    assert client.delete(f"/admin/reviews/{rid}", headers=h).status_code == 403
    assert client.delete(f"/admin/reviews/{rid}", headers=admin).status_code == 204
    assert client.delete(f"/admin/reviews/{rid}", headers=admin).status_code == 404
    client.put(f"/movies/{mid}/reviews/mine", headers=h, json={"stars": 4})
    assert client.delete(f"/movies/{mid}/reviews/mine", headers=h).status_code == 204
    assert client.delete(f"/movies/{mid}/reviews/mine", headers=h).status_code == 204  # repeatable
    assert db.query(Review).count() == 0


def test_unknown_movie_is_404(client):
    assert client.get("/movies/99999/reviews").status_code == 404
