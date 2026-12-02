"""Musicians of a band with an account of their own (2026-12-02): invited by the email of their account, with their
instrument of the band's template and part number."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0031_band_musicians'
down_revision = '0030_edited_titles'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'band_musicians',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('ensemble_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('ensembles.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('email', sa.String(254), nullable=False),
        sa.Column('instrument', sa.String(80), nullable=False),
        sa.Column('part_number', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('ensemble_id', 'email', name='uq_band_musicians_email'),
    )
    op.create_index('ix_band_musicians_email', 'band_musicians', ['email'])


def downgrade():
    op.drop_index('ix_band_musicians_email', table_name='band_musicians')
    op.drop_table('band_musicians')
