"""Owned monthly budgets: list, create, update, delete. Limits only; spending is
computed by the client from transactions."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi import Path as PathParam
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from auth import current_user
from categories import commit_or_conflict, lock_category
from database import get_db
from models import Budget, User
from schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    BudgetInput,
    BudgetOutput,
    Page,
    make_page,
)

router = APIRouter(prefix="/budgets", tags=["budgets"])

PathId = Annotated[int, PathParam(gt=0)]

UNIQUE_BUDGET = "uq_budgets_user_category_month"
DUPLICATE_MESSAGE = (
    "A budget for this category and month already exists. Edit the existing limit instead."
)


def _not_found(db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget not found.")


@router.get("", response_model=Page[BudgetOutput])
def list_budgets(
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    offset: int = Query(0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[BudgetOutput]:
    total = db.execute(
        select(func.count()).select_from(Budget).where(Budget.user_id == user.id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Budget)
            .where(Budget.user_id == user.id)
            .order_by(Budget.month_start, Budget.id)
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return make_page(BudgetOutput, rows, total)


@router.post("", status_code=status.HTTP_201_CREATED, response_class=Response)
def create_budget(
    payload: BudgetInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    # Owned, active, expense category (404 / 409) before insert.
    lock_category(db, user.id, payload.category_id, expense_only=True)
    db.add(
        Budget(
            user_id=user.id,
            category_id=payload.category_id,
            month_start=payload.month_start,
            limit_amount=payload.limit_amount,
        )
    )
    commit_or_conflict(db, {UNIQUE_BUDGET: DUPLICATE_MESSAGE})
    return Response(status_code=status.HTTP_201_CREATED)


@router.patch("/{budget_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def update_budget(
    budget_id: PathId,
    payload: BudgetInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    budget = db.execute(
        select(Budget)
        .where(Budget.id == budget_id, Budget.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if budget is None:
        raise _not_found(db)

    # The original category may remain even if archived; a new one must be an
    # owned, active expense category.
    if payload.category_id != budget.category_id:
        lock_category(db, user.id, payload.category_id, expense_only=True)

    budget.category_id = payload.category_id
    budget.month_start = payload.month_start
    budget.limit_amount = payload.limit_amount
    commit_or_conflict(db, {UNIQUE_BUDGET: DUPLICATE_MESSAGE})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{budget_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_budget(
    budget_id: PathId,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    result = db.execute(
        delete(Budget).where(Budget.id == budget_id, Budget.user_id == user.id)
    )
    if result.rowcount == 0:
        raise _not_found(db)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)