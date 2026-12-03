"""aps.radio_ble (MAC do rádio BLE do AP, para diagnóstico)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03

O AP passa a ser identificado pelo MAC de rede do cabeçalho do frame (o do aps.yaml);
o MAC do rádio BLE das entradas fica guardado só como informação.
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("aps", sa.Column("radio_ble", sa.String(17)))


def downgrade() -> None:
    op.drop_column("aps", "radio_ble")
