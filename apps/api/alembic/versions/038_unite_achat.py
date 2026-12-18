"""unite_achat

Revision ID: 038_unite_achat
Revises: 037_reception_par_ligne
Create Date: 2026-12-18 12:00:00.000000

Unité d'achat (D27) : un article peut s'acheter dans une autre unité que celle du stock (le
Sosso s'achète au kg mais se vend et se compte à la pièce). L'article garde son unité de stock ;
`purchase_unit` est l'unité du bon. Chaque ligne de bon garde l'unité d'achat du jour de sa
création, et à la réception le poids réellement reçu en plus du nombre de pièces.

Aucune donnée existante ne change : unité d'achat nulle = unité du stock.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "038_unite_achat"
down_revision: Union[str, None] = "037_reception_par_ligne"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "stock_articles", sa.Column("purchase_unit", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "market_purchase_items",
        sa.Column("purchase_unit", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "market_purchase_items",
        sa.Column("received_purchase_quantity", sa.Numeric(12, 3), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("market_purchase_items", "received_purchase_quantity")
    op.drop_column("market_purchase_items", "purchase_unit")
    op.drop_column("stock_articles", "purchase_unit")
