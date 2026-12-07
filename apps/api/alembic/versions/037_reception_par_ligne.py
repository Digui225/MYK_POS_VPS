"""reception_par_ligne

Revision ID: 037_reception_par_ligne
Revises: 036_fne_facture_globale
Create Date: 2026-12-07 12:00:00.000000

Réception ligne par ligne des bons d'achat marché (D25) : les articles d'un bon ne sont pas
tous achetés le même jour. Chaque ligne garde son jour d'entrée en stock, sa date et l'auteur
de sa réception ; le bon reste VALIDATED tant qu'une ligne attend, puis passe COMPLETED.

Les lignes des bons déjà réceptionnés reprennent la date du bon (`stock_date`, ou la date du bon
avant D13) et son auteur : aucun stock ne change.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "037_reception_par_ligne"
down_revision: Union[str, None] = "036_fne_facture_globale"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "market_purchase_items", sa.Column("stock_date", sa.Date(), nullable=True)
    )
    op.add_column(
        "market_purchase_items",
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "market_purchase_items",
        sa.Column(
            "received_by_user_id",
            sa.String(length=36),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.execute(
        """
        UPDATE market_purchase_items AS i
        SET stock_date = COALESCE(l.stock_date, l.business_date),
            received_at = COALESCE(l.received_at, l.updated_at),
            received_by_user_id = COALESCE(l.received_by_user_id, l.validated_by_user_id),
            received_quantity = COALESCE(i.received_quantity, i.quantity)
        FROM market_purchase_lists AS l
        WHERE l.id = i.purchase_list_id AND l.status = 'COMPLETED'
        """
    )


def downgrade() -> None:
    op.drop_column("market_purchase_items", "received_by_user_id")
    op.drop_column("market_purchase_items", "received_at")
    op.drop_column("market_purchase_items", "stock_date")
