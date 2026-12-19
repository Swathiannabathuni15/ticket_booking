"""Viewer reviews for the movie page. Anyone can read; only someone who has a PAID booking for a show of that movie
that has already started can write one, so ratings come from people who could actually have watched it."""

from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user, get_current_user_optional, require_admin
from app.models import Booking, Movie, Review, Showtime, User
from app.rate_limit_deps import limit_reviews_per_user
from app.schemas import ReviewIn, ReviewOut, ReviewsOut

router = APIRouter(tags=["reviews"])


def author_name(user: User) -> str:
    """A masked name for the page: part of the email, never the whole address."""
    if user.email:
        local = user.email.split("@")[0]
        return local[:2] + "***"
    return "Viewer"


def rating_summary(db: Session, movie_id: int) -> tuple[float | None, int]:
    row = db.execute(select(func.avg(Review.stars), func.count(Review.id)).where(Review.movie_id == movie_id)).one()
    avg: Decimal | None = row[0]
    count: int = row[1]
    return (round(float(avg), 1) if avg is not None else None), count


def has_watched(db: Session, user_id: int, movie_id: int, now: datetime | None = None) -> bool:
    """A paid booking for a show of this movie that has started."""
    return (
        db.scalar(
            select(Booking.id)
            .join(Showtime, Showtime.id == Booking.showtime_id)
            .where(
                Booking.user_id == user_id,
                Booking.status == "confirmed",
                Showtime.movie_id == movie_id,
                Showtime.starts_at <= (now or datetime.now(UTC)),
            )
            .limit(1)
        )
        is not None
    )


def _out(review: Review, author: User, viewer_id: int | None) -> ReviewOut:
    return ReviewOut(
        id=review.id,
        stars=review.stars,
        text=review.body,
        author=author_name(author),
        created_at=review.created_at,
        mine=viewer_id == review.user_id,
    )


def _movie_or_404(db: Session, movie_id: int) -> Movie:
    movie = db.get(Movie, movie_id)
    if movie is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Movie not found")
    return movie


@router.get("/movies/{movie_id}/reviews", response_model=ReviewsOut)
def list_reviews(
    movie_id: int,
    limit: int = 20,
    offset: int = 0,
    db: Session = Depends(get_db),
    viewer: User | None = Depends(get_current_user_optional),
):
    _movie_or_404(db, movie_id)
    rows = db.execute(
        select(Review, User)
        .join(User, User.id == Review.user_id)
        .where(Review.movie_id == movie_id)
        .order_by(Review.updated_at.desc(), Review.id.desc())
        .limit(max(1, min(limit, 50)))
        .offset(max(offset, 0))
    ).all()
    average, count = rating_summary(db, movie_id)
    mine = None
    if viewer is not None:
        own = db.scalar(select(Review).where(Review.movie_id == movie_id, Review.user_id == viewer.id))
        mine = _out(own, viewer, viewer.id) if own else None
    return ReviewsOut(
        average=average,
        count=count,
        can_review=viewer is not None and has_watched(db, viewer.id, movie_id),
        mine=mine,
        items=[_out(r, u, viewer.id if viewer else None) for r, u in rows],
    )


@router.put("/movies/{movie_id}/reviews/mine", response_model=ReviewOut, dependencies=[Depends(limit_reviews_per_user)])
def write_review(movie_id: int, body: ReviewIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Write your review, or replace the one you wrote."""
    _movie_or_404(db, movie_id)
    if not has_watched(db, user.id, movie_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "You can review a movie after you have watched it (a paid booking whose show has started).",
        )
    review = db.scalar(select(Review).where(Review.movie_id == movie_id, Review.user_id == user.id))
    if review is None:
        review = Review(movie_id=movie_id, user_id=user.id, stars=body.stars, body=body.text.strip())
        db.add(review)
    else:
        review.stars, review.body = body.stars, body.text.strip()
    db.commit()
    db.refresh(review)
    return _out(review, user, user.id)


@router.delete("/movies/{movie_id}/reviews/mine", status_code=status.HTTP_204_NO_CONTENT)
def delete_my_review(movie_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    review = db.scalar(select(Review).where(Review.movie_id == movie_id, Review.user_id == user.id))
    if review is not None:
        db.delete(review)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/admin/reviews/{review_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_review(review_id: int, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Moderation: an admin can take down any review."""
    review = db.get(Review, review_id)
    if review is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review not found")
    db.delete(review)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
