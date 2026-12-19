"""Coupons and food: the public menu, checking a code, putting extras on a booking, and the admin forms for both.
The rules (and why the price is always decided by the server) are in app/services/offers_service.py."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user, require_admin
from app.models import Booking, Coupon, SnackItem, User
from app.observability import ApiError
from app.rate_limit_deps import limit_bookings_per_user
from app.schemas import (
    BookingOut,
    CouponCheckIn,
    CouponCheckOut,
    CouponIn,
    CouponOut,
    ExtrasIn,
    SnackAdminOut,
    SnackIn,
    SnackOut,
)
from app.services import offers_service as svc
from app.services.booking_service import BookingNotFound

router = APIRouter(tags=["offers"])


@router.get("/snacks", response_model=list[SnackOut])
def menu(db: Session = Depends(get_db)):
    return db.scalars(select(SnackItem).where(SnackItem.active.is_(True)).order_by(SnackItem.id)).all()


@router.post("/coupons/check", response_model=CouponCheckOut, dependencies=[Depends(limit_bookings_per_user)])
def check_coupon(body: CouponCheckIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What a code would take off THIS booking. Nothing is saved: PUT /bookings/{id}/extras applies it."""
    booking = db.get(Booking, body.booking_id)
    if booking is None or booking.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found")
    try:
        q = svc.quote_coupon(db, user.id, body.code, booking.seats_cents, booking_id=booking.id)
    except svc.CouponInvalid as exc:
        raise ApiError(400, exc.args[0], code="coupon_invalid") from None
    return CouponCheckOut(code=q.coupon.code, description=q.coupon.description, discount_cents=q.discount_cents)


@router.put("/bookings/{booking_id}/extras", response_model=BookingOut, dependencies=[Depends(limit_bookings_per_user)])
def set_extras(booking_id: int, body: ExtrasIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        return svc.set_extras(db, user.id, booking_id, body.coupon_code, [(s.snack_id, s.qty) for s in body.snacks])
    except BookingNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Booking not found") from None
    except svc.ExtrasLocked as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.args[0]) from None
    except svc.CouponInvalid as exc:
        raise ApiError(400, exc.args[0], code="coupon_invalid") from None
    except svc.SnackInvalid as exc:
        raise ApiError(400, exc.args[0], code="snack_invalid") from None


# ---- admin ---------------------------------------------------------------------------------------------------


def _coupon_out(db: Session, c: Coupon) -> CouponOut:
    out = CouponOut.model_validate(c)
    out.used = svc._uses(db, c.id)
    return out


@router.get("/admin/coupons", response_model=list[CouponOut])
def list_coupons(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    return [_coupon_out(db, c) for c in db.scalars(select(Coupon).order_by(Coupon.id.desc()))]


@router.post("/admin/coupons", response_model=CouponOut, status_code=status.HTTP_201_CREATED)
def create_coupon(body: CouponIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    coupon = Coupon(**body.model_dump())
    db.add(coupon)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A coupon with that code already exists") from None
    return _coupon_out(db, coupon)


@router.put("/admin/coupons/{coupon_id}", response_model=CouponOut)
def update_coupon(coupon_id: int, body: CouponIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    coupon = db.get(Coupon, coupon_id)
    if coupon is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Coupon not found")
    for field, value in body.model_dump().items():
        setattr(coupon, field, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A coupon with that code already exists") from None
    return _coupon_out(db, coupon)


@router.get("/admin/snacks", response_model=list[SnackAdminOut])
def list_snacks(db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    return db.scalars(select(SnackItem).order_by(SnackItem.id)).all()


@router.post("/admin/snacks", response_model=SnackAdminOut, status_code=status.HTTP_201_CREATED)
def create_snack(body: SnackIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    item = SnackItem(**body.model_dump())
    db.add(item)
    db.commit()
    return item


@router.put("/admin/snacks/{snack_id}", response_model=SnackAdminOut)
def update_snack(snack_id: int, body: SnackIn, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Change a price or switch an item off. Bookings already made keep the name and price they were sold at."""
    item = db.get(SnackItem, snack_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Item not found")
    for field, value in body.model_dump().items():
        setattr(item, field, value)
    db.commit()
    return item
