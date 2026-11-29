"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-01 00:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---- users ---------------------------------------------------------
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("reminders_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_normalized"),
        sa.CheckConstraint("char_length(email) BETWEEN 3 AND 254", name="ck_users_email_length"),
        sa.CheckConstraint("char_length(full_name) BETWEEN 1 AND 80", name="ck_users_full_name_length"),
    )

    # ---- categories ----------------------------------------------------
    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("icon_key", sa.Text(), nullable=False),
        sa.Column("color_value", sa.BigInteger(), nullable=False),
        sa.Column("is_archived", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_categories"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_categories_user_id_users", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_categories_user_id_id"),
        sa.CheckConstraint("type IN ('income', 'expense')", name="ck_categories_type"),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 40", name="ck_categories_name_length"),
        sa.CheckConstraint("char_length(icon_key) BETWEEN 1 AND 40", name="ck_categories_icon_key_length"),
        sa.CheckConstraint("color_value BETWEEN 0 AND 4294967295", name="ck_categories_color_value_range"),
    )
    op.create_index(
        "uq_categories_user_type_name_lower",
        "categories",
        ["user_id", "type", sa.text("lower(name)")],
        unique=True,
    )

    # ---- transactions --------------------------------------------------
    op.create_table(
        "transactions",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("transaction_date", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_transactions"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_transactions_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "category_id"],
            ["categories.user_id", "categories.id"],
            name="fk_transactions_category_owner",
        ),
        sa.CheckConstraint("amount > 0 AND amount <= 999999999999.99", name="ck_transactions_amount_range"),
        sa.CheckConstraint("char_length(note) <= 250", name="ck_transactions_note_length"),
    )
    op.create_index("ix_transactions_user_date_id", "transactions", ["user_id", "transaction_date", "id"])
    op.create_index("ix_transactions_user_category", "transactions", ["user_id", "category_id"])

    # ---- budgets -------------------------------------------------------
    op.create_table(
        "budgets",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("month_start", sa.Date(), nullable=False),
        sa.Column("limit_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_budgets"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_budgets_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "category_id"],
            ["categories.user_id", "categories.id"],
            name="fk_budgets_category_owner",
        ),
        sa.UniqueConstraint("user_id", "category_id", "month_start", name="uq_budgets_user_category_month"),
        sa.CheckConstraint(
            "limit_amount > 0 AND limit_amount <= 999999999999.99", name="ck_budgets_limit_amount_range"
        ),
        sa.CheckConstraint("EXTRACT(DAY FROM month_start) = 1", name="ck_budgets_month_start_first_day"),
    )
    op.create_index("ix_budgets_user_month", "budgets", ["user_id", "month_start"])

    # ---- reminders -----------------------------------------------------
    op.create_table(
        "reminders",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("repeat_type", sa.Text(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_reminders"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_reminders_user_id_users", ondelete="CASCADE"
        ),
        sa.CheckConstraint("char_length(title) BETWEEN 1 AND 120", name="ck_reminders_title_length"),
        sa.CheckConstraint("char_length(timezone) BETWEEN 1 AND 64", name="ck_reminders_timezone_length"),
        sa.CheckConstraint("repeat_type IN ('once', 'monthly')", name="ck_reminders_repeat_type"),
    )
    op.create_index("ix_reminders_user_id_id", "reminders", ["user_id", "id"])

    # ---- quick_templates -----------------------------------------------
    op.create_table(
        "quick_templates",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("note", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_quick_templates"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_quick_templates_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "category_id"],
            ["categories.user_id", "categories.id"],
            name="fk_quick_templates_category_owner",
        ),
        sa.CheckConstraint("amount > 0 AND amount <= 999999999999.99", name="ck_quick_templates_amount_range"),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 60", name="ck_quick_templates_name_length"),
        sa.CheckConstraint("char_length(note) <= 250", name="ck_quick_templates_note_length"),
    )
    op.create_index("ix_quick_templates_user_id_id", "quick_templates", ["user_id", "id"])

    # ---- auth_sessions -------------------------------------------------
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Integer(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("refresh_token_hash", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_auth_sessions"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_auth_sessions_user_id_users", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("refresh_token_hash", name="uq_auth_sessions_refresh_token_hash"),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")

    op.drop_index("ix_quick_templates_user_id_id", table_name="quick_templates")
    op.drop_table("quick_templates")

    op.drop_index("ix_reminders_user_id_id", table_name="reminders")
    op.drop_table("reminders")

    op.drop_index("ix_budgets_user_month", table_name="budgets")
    op.drop_table("budgets")

    op.drop_index("ix_transactions_user_category", table_name="transactions")
    op.drop_index("ix_transactions_user_date_id", table_name="transactions")
    op.drop_table("transactions")

    op.drop_index("uq_categories_user_type_name_lower", table_name="categories")
    op.drop_table("categories")

    op.drop_table("users")