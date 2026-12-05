"""Matrice hebdomadaire des boissons (eau, jus, sucreries, canettes), comme celle des protéines
mais à l'unité : pas de portion, pas de plats prévus, pas de sortie cuisine. Lue dans le même
grand livre du stock (règle D6) : Restant = Veille + Achats − Ventes − Pertes ± Inventaire
± Corrections, et le restant du dernier jour est le stock à cette date."""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from caisse.domain.enums import StockArticleCategory
from caisse.domain.money import to_xof
from caisse.models.catalog import Product
from caisse.models.stock import ProductComponent, StockArticle
from caisse.schemas.production import DrinkDayData, DrinkRow, WeeklyDrinksMatrixOut
from caisse.services import protein_ledger

_ZERO = Decimal(0)
DAY_NAMES_FR = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]


def _f(value: Decimal) -> float:
    return round(float(value), 3)


def get_weekly_drinks_matrix(db: Session, date_from: date, date_to: date) -> WeeklyDrinksMatrixOut:
    articles = (
        db.query(StockArticle)
        .filter(StockArticle.category == StockArticleCategory.BOISSON, StockArticle.is_active.is_(True))
        .order_by(StockArticle.name)
        .all()
    )
    ids = [str(a.id) for a in articles]
    components = (
        db.query(ProductComponent).filter(ProductComponent.article_id.in_(ids)).all() if ids else []
    )
    # produit vendu → [(boisson, unités par vente)]
    recipes: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    for c in components:
        recipes[str(c.product_id)].append((str(c.article_id), Decimal(c.quantity)))
    prices: dict[str, int] = {}
    for c in components:
        product = db.get(Product, str(c.product_id))
        if product is not None and product.price_xof and str(c.article_id) not in prices:
            prices[str(c.article_id)] = int(product.price_xof)

    days = protein_ledger.calendar(date_from, date_to)
    ledger = protein_ledger.daily_ledger(db, articles, date_from, date_to)

    units: dict[tuple[str, date], Decimal] = defaultdict(lambda: _ZERO)
    revenue: dict[tuple[str, date], int] = defaultdict(int)
    for ln in protein_ledger.paid_sale_lines(db, date_from, date_to):
        drinks = recipes.get(ln.product_id or "", [])
        for aid, per_sale in drinks:
            units[(aid, ln.business_date)] += per_sale * ln.quantity
        if len(drinks) == 1:  # une boisson seule : tout le montant de la ligne lui revient
            revenue[(drinks[0][0], ln.business_date)] += ln.revenue_xof

    rows: list[DrinkRow] = []
    for a in articles:
        aid = str(a.id)
        led = ledger.get(aid) or [protein_ledger.LedgerDay(business_date=d) for d in days]
        row_days = [
            DrinkDayData(
                business_date=ld.business_date,
                day_name=DAY_NAMES_FR[ld.business_date.weekday()],
                opening_quantity=_f(ld.opening),
                purchased_quantity=_f(ld.purchases),
                sold_units=int(units[(aid, ld.business_date)]),
                stock_sold_quantity=_f(ld.sales),
                loss_quantity=_f(ld.losses),
                inventory_variance_quantity=_f(ld.inventory),
                correction_quantity=_f(ld.corrections),
                closing_quantity=_f(ld.closing),
                revenue_xof=revenue[(aid, ld.business_date)],
            )
            for ld in led
        ]
        rev = sum(d.revenue_xof for d in row_days)
        consumed = to_xof(protein_ledger.consumed_quantity(led) * Decimal(a.avg_cost_xof))
        rows.append(
            DrinkRow(
                article_id=aid,
                article_name=a.name,
                unit=a.unit,
                selling_price_xof=prices.get(aid, 0),
                avg_cost_xof=to_xof(Decimal(a.avg_cost_xof)),
                opening_stock_qty=_f(led[0].opening),
                weekly_purchased_qty=_f(sum((ld.purchases for ld in led), _ZERO)),
                weekly_purchased_cost_xof=to_xof(sum((ld.purchases_value for ld in led), _ZERO)),
                total_sold_units=sum(d.sold_units for d in row_days),
                total_stock_sold_qty=_f(sum((ld.sales for ld in led), _ZERO)),
                total_loss_qty=_f(sum((ld.losses for ld in led), _ZERO)),
                total_inventory_variance_qty=_f(sum((ld.inventory for ld in led), _ZERO)),
                total_correction_qty=_f(sum((ld.corrections for ld in led), _ZERO)),
                closing_stock_qty=_f(led[-1].closing),
                current_stock_qty=_f(Decimal(a.quantity)),
                revenue_xof=rev,
                consumed_cost_xof=consumed,
                gross_margin_xof=rev - consumed,
                days=row_days,
            )
        )

    return WeeklyDrinksMatrixOut(
        date_from=date_from,
        date_to=date_to,
        total_sold_units=sum(r.total_sold_units for r in rows),
        total_revenue_xof=sum(r.revenue_xof for r in rows),
        total_purchases_xof=sum(r.weekly_purchased_cost_xof for r in rows),
        total_consumed_cost_xof=sum(r.consumed_cost_xof for r in rows),
        total_gross_margin_xof=sum(r.gross_margin_xof for r in rows),
        rows=rows,
    )
