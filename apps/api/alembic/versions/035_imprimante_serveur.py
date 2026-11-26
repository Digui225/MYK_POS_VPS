"""imprimante_serveur

Revision ID: 035_imprimante_serveur
Revises: 034_plan_de_salle
Create Date: 2026-11-26 12:00:00.000000

Bons cuisine sur l'imprimante du terminal du serveur (Ciontek Z100C) :
- `print_terminals.device_id` : identifiant du navigateur (X-Device-Id) du même appareil ;
  null pour l'imprimante du comptoir ;
- `print_jobs.target_terminal_id` : terminal qui doit imprimer le travail ; null : le comptoir.

Aucune donnée existante ne change : les terminaux actuels restent ceux du comptoir.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "035_imprimante_serveur"
down_revision: Union[str, None] = "034_plan_de_salle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("print_terminals", sa.Column("device_id", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_print_terminals_device_id", "print_terminals", ["device_id"])
    op.add_column("print_jobs", sa.Column("target_terminal_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "fk_print_jobs_target_terminal_id",
        "print_jobs",
        "print_terminals",
        ["target_terminal_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_print_jobs_target_terminal_id", "print_jobs", type_="foreignkey")
    op.drop_column("print_jobs", "target_terminal_id")
    op.drop_constraint("uq_print_terminals_device_id", "print_terminals", type_="unique")
    op.drop_column("print_terminals", "device_id")
