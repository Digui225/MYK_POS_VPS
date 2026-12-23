"""montant_condiments

Revision ID: 040_montant_condiments
Revises: 039_suivi_conso
Create Date: 2026-12-23 18:00:00.000000

Enveloppe condiments modifiable (bilan hebdo, phase 2) : le patron veut pouvoir changer les
120 000 F remis pour les condiments sur un bon en brouillon. Chaque bon garde son montant ; les
bons existants gardent 120 000.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "040_montant_condiments"
down_revision: Union[str, None] = "039_suivi_conso"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "market_purchase_lists",
        sa.Column(
            "condiments_amount_xof", sa.Integer(), server_default=sa.text("120000"), nullable=False
        ),
    )
    op.create_check_constraint(
        "ck_market_purchase_lists_condiments_positive",
        "market_purchase_lists",
        "condiments_amount_xof >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_market_purchase_lists_condiments_positive", "market_purchase_lists", type_="check"
    )
    op.drop_column("market_purchase_lists", "condiments_amount_xof")
