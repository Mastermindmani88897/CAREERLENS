"""add_india_eligibility_fields

Migration 0011: Adds structured India residency & geographic eligibility fields
to the opportunities table and deterministically classifies pre-existing rows
without guessing India eligibility from bare "remote" labels.

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-19 21:45:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.services.india_eligibility_classifier import classify_india_eligibility

# revision identifiers, used by Alembic.
revision: str = "d9e0f1a2b3c4"
down_revision: str | Sequence[str] | None = "c8d9e0f1a2b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add structured India eligibility columns, indexes, and backfill existing rows."""
    op.add_column(
        "opportunities",
        sa.Column(
            "eligible_countries",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "opportunities",
        sa.Column(
            "excluded_countries",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "opportunities",
        sa.Column("work_location", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "opportunities",
        sa.Column("remote_scope", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "opportunities",
        sa.Column(
            "india_eligible",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "opportunities",
        sa.Column(
            "india_eligibility_status",
            sa.String(length=40),
            server_default="eligibility_unknown",
            nullable=False,
        ),
    )
    op.add_column(
        "opportunities",
        sa.Column("eligibility_evidence", sa.Text(), nullable=True),
    )
    op.add_column(
        "opportunities",
        sa.Column("eligibility_source", sa.String(length=100), nullable=True),
    )

    op.create_index(
        "opportunities_india_eligible_idx",
        "opportunities",
        ["india_eligible"],
        unique=False,
    )
    op.create_index(
        "opportunities_india_eligibility_status_idx",
        "opportunities",
        ["india_eligibility_status"],
        unique=False,
    )
    op.create_index(
        "opportunities_active_india_idx",
        "opportunities",
        ["is_active", "india_eligible", sa.text("created_at DESC")],
        unique=False,
    )

    # Deterministically backfill pre-existing opportunities using the classifier
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, title, description, opportunity_type, work_mode, source, "
            "location_city, location_state, location_country, external_metadata "
            "FROM opportunities"
        )
    ).mappings()

    update_stmt = sa.text(
        """
        UPDATE opportunities
        SET
            eligible_countries = CAST(:eligible_countries AS jsonb),
            excluded_countries = CAST(:excluded_countries AS jsonb),
            work_location = :work_location,
            remote_scope = :remote_scope,
            india_eligible = :india_eligible,
            india_eligibility_status = :india_eligibility_status,
            eligibility_evidence = :eligibility_evidence,
            eligibility_source = :eligibility_source
        WHERE id = :id
        """
    )

    batch: list[dict[str, object]] = []
    for row in rows:
        ext_meta = row["external_metadata"]
        if isinstance(ext_meta, str):
            try:
                ext_meta = json.loads(ext_meta)
            except Exception:
                ext_meta = {}
        result = classify_india_eligibility(
            title=row["title"],
            description=row["description"],
            opportunity_type=row["opportunity_type"],
            work_mode=row["work_mode"],
            source=row["source"],
            location_city=row["location_city"],
            location_state=row["location_state"],
            location_country=row["location_country"],
            external_metadata=ext_meta if isinstance(ext_meta, dict) else None,
        )
        batch.append(
            {
                "id": row["id"],
                "eligible_countries": json.dumps(result.eligible_countries),
                "excluded_countries": json.dumps(result.excluded_countries),
                "work_location": result.work_location[:255] if result.work_location else None,
                "remote_scope": result.remote_scope[:64] if result.remote_scope else None,
                "india_eligible": result.india_eligible,
                "india_eligibility_status": result.india_eligibility_status.value,
                "eligibility_evidence": result.eligibility_evidence,
                "eligibility_source": (
                    result.eligibility_source[:100] if result.eligibility_source else None
                ),
            }
        )
        if len(batch) >= 500:
            conn.execute(update_stmt, batch)
            batch.clear()

    if batch:
        conn.execute(update_stmt, batch)


def downgrade() -> None:
    """Drop India eligibility indexes and columns cleanly."""
    op.drop_index("opportunities_active_india_idx", table_name="opportunities")
    op.drop_index("opportunities_india_eligibility_status_idx", table_name="opportunities")
    op.drop_index("opportunities_india_eligible_idx", table_name="opportunities")

    op.drop_column("opportunities", "eligibility_source")
    op.drop_column("opportunities", "eligibility_evidence")
    op.drop_column("opportunities", "india_eligibility_status")
    op.drop_column("opportunities", "india_eligible")
    op.drop_column("opportunities", "remote_scope")
    op.drop_column("opportunities", "work_location")
    op.drop_column("opportunities", "excluded_countries")
    op.drop_column("opportunities", "eligible_countries")
