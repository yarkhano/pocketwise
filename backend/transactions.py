"""Owned transactions: list, create, update, delete."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi import Path as PathParam
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from auth import current_user
from categories import commit_or_conflict, lock_category
from database import get_db
from models import Transaction, User
from schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    Page,
    TransactionInput,
    TransactionOutput,
    make_page,
)

router = APIRouter(prefix="/transactions", tags=["transactions"])

PathId = Annotated[int, PathParam(gt=0)]


def _not_found(db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")


@router.get("", response_model=Page[TransactionOutput])
def list_transactions(
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    offset: int = Query(0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[TransactionOutput]:
    total = db.execute(
        select(func.count()).select_from(Transaction).where(Transaction.user_id == user.id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Transaction)
            .where(Transaction.user_id == user.id)
            .order_by(Transaction.transaction_date, Transaction.id)
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return make_page(TransactionOutput, rows, total)


@router.post("", status_code=status.HTTP_201_CREATED, response_class=Response)
def create_transaction(
    payload: TransactionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    # Owner-checked, active category (404 foreign/missing, 409 archived) before insert.
    lock_category(db, user.id, payload.category_id)
    db.add(
        Transaction(
            user_id=user.id,
            category_id=payload.category_id,
            amount=payload.amount,
            transaction_date=payload.transaction_date,
            note=payload.note,
        )
    )
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_201_CREATED)


@router.patch("/{transaction_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def update_transaction(
    transaction_id: PathId,
    payload: TransactionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    transaction = db.execute(
        select(Transaction)
        .where(Transaction.id == transaction_id, Transaction.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if transaction is None:
        raise _not_found(db)

    # The existing (possibly archived) category may stay; a newly chosen one
    # must be owned and active.
    if payload.category_id != transaction.category_id:
        lock_category(db, user.id, payload.category_id)

    transaction.category_id = payload.category_id
    transaction.amount = payload.amount
    transaction.transaction_date = payload.transaction_date
    transaction.note = payload.note
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{transaction_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_transaction(
    transaction_id: PathId,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    result = db.execute(
        delete(Transaction).where(
            Transaction.id == transaction_id, Transaction.user_id == user.id
        )
    )
    if result.rowcount == 0:
        raise _not_found(db)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)