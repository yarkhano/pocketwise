"""Owned quick-entry templates: list, create, update, delete.

A template is only a stored definition. It never creates a transaction; the
client opens the transaction form and posts only after the user confirms.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi import Path as PathParam
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from auth import current_user
from categories import commit_or_conflict, lock_category
from database import get_db
from models import Template, User
from schemas import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    Page,
    TemplateInput,
    TemplateOutput,
    make_page,
)

router = APIRouter(prefix="/templates", tags=["templates"])

PathId = Annotated[int, PathParam(gt=0)]


def _not_found(db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found.")


@router.get("", response_model=Page[TemplateOutput])
def list_templates(
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    offset: int = Query(0, ge=0),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Page[TemplateOutput]:
    # Templates whose category was later archived are still returned.
    total = db.execute(
        select(func.count()).select_from(Template).where(Template.user_id == user.id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Template)
            .where(Template.user_id == user.id)
            .order_by(Template.id)
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return make_page(TemplateOutput, rows, total)


@router.post("", status_code=status.HTTP_201_CREATED, response_class=Response)
def create_template(
    payload: TemplateInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    lock_category(db, user.id, payload.category_id)  # owned + active
    db.add(
        Template(
            user_id=user.id,
            category_id=payload.category_id,
            name=payload.name,
            amount=payload.amount,
            note=payload.note,
        )
    )
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_201_CREATED)


@router.patch("/{template_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def update_template(
    template_id: PathId,
    payload: TemplateInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    template = db.execute(
        select(Template)
        .where(Template.id == template_id, Template.user_id == user.id)
        .with_for_update()
    ).scalar_one_or_none()
    if template is None:
        raise _not_found(db)

    # The target category must always be owned and active, including when an
    # old template still points at an archived category and is being reassigned.
    lock_category(db, user.id, payload.category_id)

    template.category_id = payload.category_id
    template.name = payload.name
    template.amount = payload.amount
    template.note = payload.note
    commit_or_conflict(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_template(
    template_id: PathId,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Response:
    result = db.execute(
        delete(Template).where(Template.id == template_id, Template.user_id == user.id)
    )
    if result.rowcount == 0:
        raise _not_found(db)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)