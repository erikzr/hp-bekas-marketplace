"""add quantity to order table

Revision ID: 99d778a95358
Revises: 128807e589cc
Create Date: 2026-01-05 21:18:31.637420

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '99d778a95358'
down_revision = '128807e589cc'
branch_labels = None
depends_on = None


def upgrade():
    # Tambah kolom quantity dengan default value 1 untuk data lama
    with op.batch_alter_table('order', schema=None) as batch_op:
        batch_op.add_column(sa.Column('quantity', sa.Integer(), nullable=False, server_default='1'))
    
    # Hapus server_default setelah kolom dibuat (agar insert baru tidak auto dapat default)
    with op.batch_alter_table('order', schema=None) as batch_op:
        batch_op.alter_column('quantity', server_default=None)

def downgrade():
    # Kalau rollback, hapus kolom quantity
    with op.batch_alter_table('order', schema=None) as batch_op:
        batch_op.drop_column('quantity')