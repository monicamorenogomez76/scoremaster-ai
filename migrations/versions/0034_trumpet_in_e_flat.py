"""The trumpet in E♭ (2026-12-29, «Parade of the Charioteers»): a minor third above written, it was taken for one in B♭.
A database created from the seed after this change already has it (0015 reads the seed); this one adds it, never twice."""
from alembic import op
import sqlalchemy as sa

from backend.domain.instrument_catalog import normalize_instrument_name, seed_instruments

revision = '0034_trumpet_in_e_flat'
down_revision = '0033_plan_jobs'
branch_labels = None
depends_on = None

FIELDS = ('section', 'family', 'variant', 'transposition', 'label_es', 'label_en', 'sound', 'rehearsal_group')
NEW = 'trumpet.eb'


def upgrade():
    connection = op.get_bind()
    [seed] = [item for item in seed_instruments() if item['id'] == NEW]
    if not connection.execute(sa.text("SELECT 1 FROM instruments WHERE id = :id"), {'id': NEW}).first():
        position = connection.execute(sa.text('SELECT COALESCE(MAX(position), -1) + 1 FROM instruments')).scalar()
        connection.execute(sa.text('INSERT INTO instruments (id, position, ' + ', '.join(FIELDS) + ') VALUES (:id, :position, '
                                   + ', '.join(':' + field for field in FIELDS) + ')'),
                           {'id': NEW, 'position': position, **{field: seed.get(field) for field in FIELDS}})
    for alias in seed['aliases']:
        connection.execute(sa.text("INSERT INTO instrument_names (instrument_id, name, name_key) "
                                   "SELECT CAST(:instrument AS VARCHAR), CAST(:name AS VARCHAR), CAST(:key AS VARCHAR) "
                                   "WHERE NOT EXISTS (SELECT 1 FROM instrument_names "
                                   "WHERE name_key = CAST(:key AS VARCHAR) AND owner_id IS NULL)"),
                           {'instrument': NEW, 'name': alias, 'key': normalize_instrument_name(alias)})


def downgrade():
    op.execute("DELETE FROM instrument_names WHERE instrument_id = 'trumpet.eb' AND owner_id IS NULL")
    op.execute("DELETE FROM instruments WHERE id = 'trumpet.eb'")
