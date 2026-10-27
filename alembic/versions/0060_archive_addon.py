"""Archive of tenders by plan: add-on flag + age index (RED, additive)

Owner decision 22.10.2026: the archive window for cards/list/search (Free 4 months, Pro/trial 12,
Business/Enterprise: the whole archive); the "Archive and analytics" add-on lifts the window.

* ``tenants.archive_addon boolean NOT NULL DEFAULT false`` - add-on granted. Default
  false → after the migration is applied, plan behaviour does not change (except the archive window itself).
* ``ix_tn_age`` - index on the age expression
  ``COALESCE(deadline_at, published_at, first_seen_at)`` (src/domain/archive.py::AGE_EXPR,
  owner decision 23.10): the archive predicate uses the index. Rows without all three dates are in the index
  too (NULL in the expression) - the "archive" query searches them with ``IS NULL``. The migration is not
  applied: the expression is corrected here, there is no separate 0061.
  Plain CREATE INDEX (table ~61k rows, lock for seconds); CONCURRENTLY cannot
  run inside a migration transaction.

RLS on ``tenants`` exists (ENABLE+FORCE); cross-tenant work of the admin panel goes through
SECURITY DEFINER, like ``app_admin_set_tenant_ai`` (0059):
* ``app_admin_tenant_archive(uuid[])`` - current flag for a list of tenants;
* ``app_admin_set_archive_addon(uuid[], boolean)`` - writes the flag.

Revision ID: 0060
Revises: 0059
Create Date: 2026-10-23
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0060"
down_revision: Union[str, None] = "0059"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE tenants ADD COLUMN archive_addon boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "CREATE INDEX ix_tn_age ON tenders_normalized "
        "((COALESCE(deadline_at, published_at, first_seen_at)))"
    )
    op.execute("""
        CREATE FUNCTION app_admin_tenant_archive(p_tids uuid[])
        RETURNS TABLE(tenant_id uuid, archive_addon boolean)
        LANGUAGE SQL STABLE SECURITY DEFINER
        SET search_path = public
        AS $$
          SELECT t.id, t.archive_addon
            FROM tenants t
           WHERE t.id = ANY(p_tids)
        $$
        """)
    op.execute(
        "GRANT EXECUTE ON FUNCTION app_admin_tenant_archive(uuid[]) TO tendersrb_app"
    )
    op.execute("""
        CREATE FUNCTION app_admin_set_archive_addon(p_tids uuid[], p_on boolean)
        RETURNS int
        LANGUAGE SQL VOLATILE SECURITY DEFINER
        SET search_path = public
        AS $$
          WITH upd AS (
            UPDATE tenants
               SET archive_addon = p_on,
                   updated_at    = NOW()
             WHERE id = ANY(p_tids)
            RETURNING 1
          )
          SELECT COUNT(*)::int FROM upd
        $$
        """)
    op.execute(
        "GRANT EXECUTE ON FUNCTION app_admin_set_archive_addon(uuid[], boolean) "
        "TO tendersrb_app"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app_admin_set_archive_addon(uuid[], boolean)")
    op.execute("DROP FUNCTION IF EXISTS app_admin_tenant_archive(uuid[])")
    op.execute("DROP INDEX IF EXISTS ix_tn_age")
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS archive_addon")
