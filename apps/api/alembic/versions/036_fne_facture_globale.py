"""fne_facture_globale

Revision ID: 036_fne_facture_globale
Revises: 035_imprimante_serveur
Create Date: 2026-12-03 21:00:00.000000

Facture globale de clôture (D23) : un document FNE `type = GLOBAL` couvre plusieurs ventes
d'une session et n'a donc pas de commande. `fne_documents.order_id` devient facultatif
(le modèle le déclarait déjà nullable ; la base d'origine l'avait gardé NOT NULL).

Aucune donnée existante ne change.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "036_fne_facture_globale"
down_revision: Union[str, None] = "035_imprimante_serveur"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("fne_documents", "order_id", existing_type=sa.String(36), nullable=True)


def downgrade() -> None:
    # impossible tant qu'une facture globale existe : à supprimer à la main avant de revenir
    op.alter_column("fne_documents", "order_id", existing_type=sa.String(36), nullable=False)
