"""Step-by-step AI analysis and the number of files per analysis: tenant settings (RED, additive)

Owner decision 21.10: the step-by-step mode (``off|auto|on``) and the cap on the number of files
that go into analysis are set PER TENANT (user card in the admin) and in bulk.

* ``tenants.ai_stepwise text NULL`` — NULL = inherit env ``AI_STEPWISE``; otherwise
  ``off|auto|on`` (CHECK).
* ``tenants.ai_max_files smallint NULL`` — NULL = no limit beyond what was uploaded; otherwise
  1..30 (CHECK).

Both columns default to NULL → production behaviour is unchanged after rollout (env ``off``).
RLS on ``tenants`` already exists (policy on ``id``, ENABLE+FORCE — 0001/0021): a tenant
reads its own row under its own GUC. Cross-tenant admin writes/reads go only through
SECURITY DEFINER (like ``app_admin_set_tier``, 0025):

* ``app_admin_tenant_ai(uuid[])`` — current values for a list of tenants;
* ``app_admin_set_tenant_ai(uuid[], bool, text, bool, int)`` — bulk write; the ``p_set_*``
  flags tell "leave alone" apart from "reset to NULL".

Revision ID: 0059
Revises: 0058
Create Date: 2026-10-21
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0059"
down_revision: Union[str, None] = "0058"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE tenants ADD COLUMN ai_stepwise text NULL")
    op.execute("ALTER TABLE tenants ADD COLUMN ai_max_files smallint NULL")
    op.execute(
        "ALTER TABLE tenants ADD CONSTRAINT ck_tenants_ai_stepwise "
        "CHECK (ai_stepwise IS NULL OR ai_stepwise IN ('off', 'auto', 'on'))"
    )
    op.execute(
        "ALTER TABLE tenants ADD CONSTRAINT ck_tenants_ai_max_files "
        "CHECK (ai_max_files IS NULL OR ai_max_files BETWEEN 1 AND 30)"
    )
    op.execute("""
        CREATE FUNCTION app_admin_tenant_ai(p_tids uuid[])
        RETURNS TABLE(tenant_id uuid, ai_stepwise text, ai_max_files smallint)
        LANGUAGE SQL STABLE SECURITY DEFINER
        SET search_path = public
        AS $$
          SELECT t.id, t.ai_stepwise, t.ai_max_files
            FROM tenants t
           WHERE t.id = ANY(p_tids)
        $$
        """)
    op.execute(
        "GRANT EXECUTE ON FUNCTION app_admin_tenant_ai(uuid[]) TO tendersrb_app"
    )
    op.execute("""
        CREATE FUNCTION app_admin_set_tenant_ai(
            p_tids uuid[], p_set_mode boolean, p_mode text,
            p_set_files boolean, p_files int
        )
        RETURNS int
        LANGUAGE SQL VOLATILE SECURITY DEFINER
        SET search_path = public
        AS $$
          WITH upd AS (
            UPDATE tenants
               SET ai_stepwise  = CASE WHEN p_set_mode  THEN p_mode            ELSE ai_stepwise  END,
                   ai_max_files = CASE WHEN p_set_files THEN p_files::smallint ELSE ai_max_files END,
                   updated_at   = NOW()
             WHERE id = ANY(p_tids)
            RETURNING 1
          )
          SELECT COUNT(*)::int FROM upd
        $$
        """)
    op.execute(
        "GRANT EXECUTE ON FUNCTION "
        "app_admin_set_tenant_ai(uuid[], boolean, text, boolean, int) TO tendersrb_app"
    )


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "app_admin_set_tenant_ai(uuid[], boolean, text, boolean, int)"
    )
    op.execute("DROP FUNCTION IF EXISTS app_admin_tenant_ai(uuid[])")
    op.execute("ALTER TABLE tenants DROP CONSTRAINT IF EXISTS ck_tenants_ai_max_files")
    op.execute("ALTER TABLE tenants DROP CONSTRAINT IF EXISTS ck_tenants_ai_stepwise")
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS ai_max_files")
    op.execute("ALTER TABLE tenants DROP COLUMN IF EXISTS ai_stepwise")
