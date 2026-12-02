"""How a musician of a band is doing with each passage of their part (2026-12-02): ready («lo tengo») or hard («me cuesta»)."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0032_passage_marks'
down_revision = '0031_band_musicians'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'passage_marks',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('musician_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('band_musicians.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('work_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('works.id', ondelete='CASCADE'), nullable=False),
        sa.Column('part', sa.String(200), nullable=False),
        sa.Column('measure_range', sa.String(40), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('musician_id', 'work_id', 'part', 'measure_range', name='uq_passage_marks_passage'),
        sa.CheckConstraint("status in ('ready', 'hard')", name='ck_passage_marks_status'),
    )
    op.create_index('ix_passage_marks_work_id', 'passage_marks', ['work_id'])


def downgrade():
    op.drop_index('ix_passage_marks_work_id', table_name='passage_marks')
    op.drop_table('passage_marks')
