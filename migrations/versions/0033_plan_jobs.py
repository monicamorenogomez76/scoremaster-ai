"""The queue of rehearsal proposals and concert plans (2026-12-29): calculated in turn outside the request, and kept here
so that a plan asked before a restart or a deploy is calculated after it. A finished plan is deleted minutes later."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0033_plan_jobs'
down_revision = '0032_passage_marks'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'plan_jobs',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('seq', sa.BigInteger, sa.Identity(), nullable=False, unique=True),
        sa.Column('owner_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('request', postgresql.JSONB, nullable=False),
        sa.Column('state', sa.String(10), nullable=False),
        sa.Column('result', postgresql.JSONB, nullable=True),
        sa.Column('error', sa.String(300), nullable=True),
        sa.Column('attempts', sa.Integer, nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind in ('rehearsal', 'concert')", name='ck_plan_jobs_kind'),
        sa.CheckConstraint("state in ('waiting', 'running', 'done', 'failed')", name='ck_plan_jobs_state'),
    )
    op.create_index('ix_plan_jobs_state_seq', 'plan_jobs', ['state', 'seq'])
    op.create_index('ix_plan_jobs_owner_id', 'plan_jobs', ['owner_id'])


def downgrade():
    op.drop_index('ix_plan_jobs_owner_id', table_name='plan_jobs')
    op.drop_index('ix_plan_jobs_state_seq', table_name='plan_jobs')
    op.drop_table('plan_jobs')
