"""Owned categories: list, create, update (archive/restore via PATCH). No DELETE.

Also hosts the small helpers every child router shares: constraint-name lookup,
commit with 409 mapping, and the locked owned-category check.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi import Path as PathParam
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth import current_user
from database import get_db
from models import Budget, Category, Template, Transaction, User
from schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    CategoryInput,
    CategoryOutput,
    Page,
    make_page,
)

router = APIRouter(prefix="/categories", tags=["categories"])

PathId = Annotated[int, PathParam(gt=0)]

NAME_UNIQUE_INDEX = "uq_categories_user_type_name_lower"


# --------------------------------------------------------------------------
# Shared helpers (imported by transactions, budgets and templates)
# --------------------------------------------------------------------------
def constraint_name(exc: IntegrityError) -> str | None:
    """Name of the violated constraint/index, if the driver reports it."""
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def commit_or_conflict(db: Session, conflicts: dict[str, str] | None = None) -> None:
    """Flush and commit once. Known constraint violations become 409; anything
    else is rolled back and re-raised (generic 500 at the app boundary)."""
    try:
        db.flush()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        name = constraint_name(exc)
        if conflicts and name in conflicts:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=conflicts[name]
            ) from None
        raise
    except Exception:
        db.rollback()
        raise


def lock_category(
    db: Session,
    user_id: int,
    category_id: int,
    *,
    active: bool = True,
    expense_only: bool = False,
) -> Category:
    """Lock (FOR SHARE) the caller's own category row and validate it.

    Missing or foreign -> 404. Archived (when `active`) -> 409. Non-expense
    (when `expense_only`) -> 409. FOR SHARE conflicts with the FOR UPDATE taken
    by update_category, so a type change cannot race new references.
    """
    category = db.execute(
        select(Category)
        .where(Category.id == category_id, Category.user_id == user_id)
        .with_for_update(read=True)
    ).scalar_one_or_none()
    if category is None:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found.")
    if active and category.is_archived:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This category is archived. Restore it or choose another category.",
        )
    if expense_only and category.type != "expense":
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Budgets can only be set for expense categories.",
        )
    return category


def _is_referenced(db: Session, user_id: int, category_id: int) -> bool:
    for model in (Transaction, Budget, Template):
        found = db.execute(
            select(
                exists().where(model.user_id == user_id, model.category_id == category_id)
            )
        ).scalar_one()
        if found:
            return True
    return False


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@router.get("", response_model=Page[CategoryOutput])
def list_categories(
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    offset: int = Query(0, ge=0),
    include_archived: bool = Query(False),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[CategoryOutput]:
    conditions = [Category.user_id == user.id]
    if not include_archived:
        conditions.append(Category.is_archived.is_(False))
    total = db.execute(
        select(func.count()).select_from(Category).where(*conditions)
    ).scalar_one()
    rows = (
        db.execute(
            select(Category)
            .where(*conditions)
            .order_by(Category.id)
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return make_page(CategoryOutput, rows, total)


@router.post("", status_code=status.HTTP_201_CREATED, response_class=Response)
def create_category(
    payload: CategoryInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    db.add(
        Category(
            user_id=user.id,
            name=payload.name,
            type=payload.type,
            icon_key=payload.icon_key,
            color_value=payload.color_value,
            is_archived=payload.is_archived,
        )
    )
    commit_or_conflict(
        db, {NAME_UNIQUE_INDEX: "A category with this name and type already exists."}
    )
    return Response(status_code=status.HTTP_201_CREATED)


@router.patch("/{category_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def update_category(
    category_id: PathId,
    payload: CategoryInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    category = db.execute(
        select(Category)
        .where(Category.id == category_id, Category.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if category is None:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found.")

    if payload.type != category.type and _is_referenced(db, user.id, category.id):
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The type of a category that is already used cannot be changed.",
        )

    category.name = payload.name
    category.type = payload.type
    category.icon_key = payload.icon_key
    category.color_value = payload.color_value
    category.is_archived = payload.is_archived
    commit_or_conflict(
        db, {NAME_UNIQUE_INDEX: "A category with this name and type already exists."}
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)