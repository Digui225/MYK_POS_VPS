"""suivi_conso

Revision ID: 039_suivi_conso
Revises: 038_unite_achat
Create Date: 2026-12-20 12:00:00.000000

Consommation par jour (D28) : le patron veut savoir combien de tomates, d'huile, d'oignons,
de pommes de terre, de piment, de cubes Maggi, de riz et de couscous partent en cuisine chaque
jour. Ces articles sont en inventaire direct : rien ne les sortait du stock entre deux
inventaires. L'économe saisit désormais une sortie cuisine (`KITCHEN_OUT`, colonne `type`
libre, pas de contrainte à changer) ; `track_consumption` marque les articles proposés dans
cette saisie et dans le rapport.

Les articles demandés sont cochés d'office par leur nom ; les autres se cochent dans la fiche.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "039_suivi_conso"
down_revision: Union[str, None] = "038_unite_achat"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TRACKED_NAMES = (
    "tomate",
    "huile",
    "oignon",
    "oignon violet",
    "pomme de terre",
    "piment",
    "maggi tablette",
    "maggi poulet",
    "maggi crevette",
    "chapelet de maggi",
    "riz",
    "couscous",
)


def upgrade() -> None:
    op.add_column(
        "stock_articles",
        sa.Column("track_consumption", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    articles = sa.table(
        "stock_articles", sa.column("name", sa.String), sa.column("track_consumption", sa.Boolean)
    )
    op.execute(
        articles.update()
        .where(sa.func.lower(sa.func.trim(articles.c.name)).in_(TRACKED_NAMES))
        .values(track_consumption=True)
    )


def downgrade() -> None:
    op.drop_column("stock_articles", "track_consumption")
