"""Agrégats des tableaux de bord : une requête groupée par axe."""

from datetime import date
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from caisse.domain.enums import (
    ACTIVE_ORDER_STATUSES,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    ServiceMode,
    StockMovementType,
    StockOutMode,
)
from caisse.models.cash_session import CashRegister, CashSession
from caisse.models.finance import BankDeposit, CashRegularization
from caisse.models.order import Order, OrderItem
from caisse.models.payment import Payment
from caisse.models.production import MarketPurchaseItem, MarketPurchaseList
from caisse.models.stock import StockArticle, StockMovement
from caisse.models.table import RestaurantTable
from caisse.models.user import User
from caisse.repositories.stock import SALE_TYPES

NON_SALE_OUT_TYPES = (
    StockMovementType.LOSS_OUT,
    StockMovementType.KITCHEN_OUT,
    StockMovementType.INVENTORY_COUNT,
    StockMovementType.ADJUSTMENT,
)

_ZERO = Decimal(0)


def _non_sale_out() -> ColumnElement[bool]:
    """Sorties hors vente : pertes, écarts d'inventaire, ajustements, et sorties « vente » sans
    commande (rattrapages des migrations 024/025, classés en corrections — D6)."""
    return or_(
        StockMovement.type.in_(NON_SALE_OUT_TYPES),
        and_(StockMovement.type.in_(SALE_TYPES), StockMovement.reference_order_id.is_(None)),
    )


def _paid_in(date_from: date, date_to: date) -> ColumnElement[bool]:
    return (
        (Order.status == OrderStatus.PAID)
        & (CashSession.business_date >= date_from)
        & (CashSession.business_date <= date_to)
    )


def _value() -> ColumnElement[Decimal]:
    return func.coalesce(func.sum(StockMovement.quantity * StockMovement.unit_cost_xof), _ZERO)


# --- Ventes ------------------------------------------------------------------------------


def sales_by_day(db: Session, date_from: date, date_to: date) -> list[tuple[date, int, int]]:
    """(journée, commandes, chiffre d'affaires)."""
    rows = db.execute(
        select(CashSession.business_date, func.count(Order.id), func.sum(Order.total_ttc_xof))
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(_paid_in(date_from, date_to))
        .group_by(CashSession.business_date)
        .order_by(CashSession.business_date)
    )
    return [(d, int(n), int(total or 0)) for d, n, total in rows]


def recipe_cost_by_day(db: Session, date_from: date, date_to: date) -> dict[date, Decimal]:
    """Coût matière net des ventes (sorties - remises en stock), positif."""
    rows = db.execute(
        select(CashSession.business_date, -_value())
        .select_from(StockMovement)
        .join(Order, Order.id == StockMovement.reference_order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(StockMovement.type.in_(SALE_TYPES), _paid_in(date_from, date_to))
        .group_by(CashSession.business_date)
    )
    return {d: Decimal(cost) for d, cost in rows}


def purchases_by_day(db: Session, date_from: date, date_to: date) -> dict[date, Decimal]:
    """Total des achats reçus (PURCHASE_IN) par jour ouvrable."""
    rows = db.execute(
        select(StockMovement.business_date, _value())
        .where(
            StockMovement.type == StockMovementType.PURCHASE_IN,
            StockMovement.business_date >= date_from,
            StockMovement.business_date <= date_to,
        )
        .group_by(StockMovement.business_date)
    )
    return {d: Decimal(val) for d, val in rows}


def non_sale_out_by_day(db: Session, date_from: date, date_to: date) -> dict[date, Decimal]:
    """Valeur des consommations hors vente (pertes, sorties cuisine, écarts d'inventaire) par
    jour ouvrable."""
    rows = db.execute(
        select(StockMovement.business_date, -_value())
        .where(
            _non_sale_out(),
            StockMovement.business_date >= date_from,
            StockMovement.business_date <= date_to,
        )
        .group_by(StockMovement.business_date)
    )
    return {d: Decimal(val) for d, val in rows}


OFF_MENU_PREFIX = "hors-menu:"


def _product_key() -> ColumnElement[str]:
    """Clé de regroupement d'une ligne vendue : le produit du catalogue, ou, pour une saisie
    libre (hors menu, sans produit), son libellé — chaque plat hors menu garde son nom."""
    return func.coalesce(
        OrderItem.product_id, func.concat(OFF_MENU_PREFIX, OrderItem.product_name_snapshot)
    )


def sales_by_product(
    db: Session, date_from: date, date_to: date
) -> list[tuple[str, str, str, int, int]]:
    """(produit, nom, catégorie, quantité, chiffre d'affaires). Les saisies libres sont
    regroupées par libellé, avec une clé `hors-menu:<libellé>`."""
    key = _product_key()
    rows = db.execute(
        select(
            key,
            func.max(OrderItem.product_name_snapshot),
            func.max(OrderItem.category_snapshot),
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.line_total_xof),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(_paid_in(date_from, date_to), OrderItem.removed_at.is_(None))
        .group_by(key)
    )
    return [(str(pid), name, cat, int(qty), int(total)) for pid, name, cat, qty, total in rows]


def recipe_cost_by_product(db: Session, date_from: date, date_to: date) -> dict[str, Decimal]:
    key = _product_key()
    rows = db.execute(
        select(key, -_value())
        .select_from(StockMovement)
        .join(OrderItem, OrderItem.id == StockMovement.reference_order_item_id)
        .join(Order, Order.id == StockMovement.reference_order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(StockMovement.type.in_(SALE_TYPES), _paid_in(date_from, date_to))
        .group_by(key)
    )
    return {str(pid): Decimal(cost) for pid, cost in rows}


def payments_by_method(
    db: Session, date_from: date, date_to: date
) -> list[tuple[PaymentMethod, int, int]]:
    rows = db.execute(
        select(Payment.method, func.count(Payment.id), func.sum(Payment.amount_xof))
        .join(Order, Order.id == Payment.order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(Payment.status == PaymentStatus.CAPTURED, _paid_in(date_from, date_to))
        .group_by(Payment.method)
        .order_by(func.sum(Payment.amount_xof).desc())
    )
    return [(PaymentMethod(method), int(n), int(total or 0)) for method, n, total in rows]


def cash_sessions(db: Session, date_from: date, date_to: date) -> list[CashSession]:
    return list(
        db.scalars(
            select(CashSession)
            .where(CashSession.business_date >= date_from, CashSession.business_date <= date_to)
            .order_by(CashSession.business_date, CashSession.opened_at)
        )
    )


def non_cash_payments_by_session(db: Session, date_from: date, date_to: date) -> dict[str, int]:
    """Paiements hors espèces (Mobile Money, carte…) des commandes soldées, par session."""
    rows = db.execute(
        select(CashSession.id, func.sum(Payment.amount_xof))
        .select_from(Payment)
        .join(Order, Order.id == Payment.order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(
            Payment.status == PaymentStatus.CAPTURED,
            Payment.method != PaymentMethod.CASH,
            _paid_in(date_from, date_to),
        )
        .group_by(CashSession.id)
    )
    return {str(sid): int(total or 0) for sid, total in rows}


def regularizations_by_session(db: Session, date_from: date, date_to: date) -> dict[str, int]:
    """Régularisations d'écart de caisse (montants signés), par session régularisée."""
    rows = db.execute(
        select(CashRegularization.cash_session_id, func.sum(CashRegularization.amount_xof))
        .where(
            CashRegularization.business_date >= date_from,
            CashRegularization.business_date <= date_to,
        )
        .group_by(CashRegularization.cash_session_id)
    )
    return {str(sid): int(total or 0) for sid, total in rows}


def non_sale_out_by_mode(
    db: Session, date_from: date, date_to: date
) -> dict[StockOutMode, Decimal]:
    """Valeur sortie hors ventes (pertes, écarts d'inventaire), positive, par mode de suivi."""
    rows = db.execute(
        select(StockArticle.out_mode, -_value())
        .select_from(StockMovement)
        .join(StockArticle, StockArticle.id == StockMovement.article_id)
        .where(
            _non_sale_out(),
            StockMovement.business_date >= date_from,
            StockMovement.business_date <= date_to,
        )
        .group_by(StockArticle.out_mode)
    )
    return {mode: Decimal(value) for mode, value in rows}


# --- Stock -------------------------------------------------------------------------------


def movements_by_article_type(
    db: Session, date_from: date, date_to: date
) -> dict[tuple[str, StockMovementType], tuple[Decimal, Decimal]]:
    """(article, type) → (quantité signée, valeur signée) sur la période."""
    rows = db.execute(
        select(
            StockMovement.article_id,
            StockMovement.type,
            func.sum(StockMovement.quantity),
            _value(),
        )
        .where(StockMovement.business_date >= date_from, StockMovement.business_date <= date_to)
        .group_by(StockMovement.article_id, StockMovement.type)
    )
    return {(str(aid), t): (Decimal(qty), Decimal(val)) for aid, t, qty, val in rows}


def orphan_sales_by_article(
    db: Session, date_from: date, date_to: date
) -> dict[str, tuple[Decimal, Decimal]]:
    """Sorties « vente » sans commande (rattrapages des migrations 024/025) : ce sont des
    corrections, pas des ventes (D6). Article → (quantité signée, valeur signée)."""
    rows = db.execute(
        select(StockMovement.article_id, func.sum(StockMovement.quantity), _value())
        .where(
            StockMovement.business_date >= date_from,
            StockMovement.business_date <= date_to,
            StockMovement.type.in_((StockMovementType.SALE_OUT, StockMovementType.RETURN_IN)),
            StockMovement.reference_order_id.is_(None),
        )
        .group_by(StockMovement.article_id)
    )
    return {str(aid): (Decimal(qty), Decimal(val)) for aid, qty, val in rows}


def quantity_after(db: Session, day: date) -> dict[str, Decimal]:
    """Quantité signée des mouvements postérieurs à `day`, par article."""
    rows = db.execute(
        select(StockMovement.article_id, func.sum(StockMovement.quantity))
        .where(StockMovement.business_date > day)
        .group_by(StockMovement.article_id)
    )
    return {str(aid): Decimal(qty) for aid, qty in rows}


def last_count_dates(db: Session, day: date) -> dict[str, date]:
    """Dernier inventaire (ou ouverture) de chaque article au plus tard à `day`."""
    rows = db.execute(
        select(StockMovement.article_id, func.max(StockMovement.business_date))
        .where(
            StockMovement.type.in_((StockMovementType.INVENTORY_COUNT, StockMovementType.OPENING)),
            StockMovement.business_date <= day,
        )
        .group_by(StockMovement.article_id)
    )
    return {str(aid): d for aid, d in rows}


# --- Tableau de bord du jour -------------------------------------------------------------


def day_orders(db: Session, day: date) -> tuple[int, int, int, int, int, int, int, int]:
    """(soldées, CA, couverts, à table, à emporter, ouvertes, annulées, livraisons) de la journée.
    La livraison est sans table comme l'emporter, mais comptée à part."""
    paid = Order.status == OrderStatus.PAID
    delivery = Order.service_mode == ServiceMode.LIVRAISON
    row = db.execute(
        select(
            func.count().filter(paid),
            func.coalesce(func.sum(Order.total_ttc_xof).filter(paid), 0),
            func.coalesce(func.sum(Order.guests_count).filter(paid), 0),
            func.count().filter(paid & Order.table_id.is_not(None)),
            func.count().filter(paid & Order.table_id.is_(None) & ~delivery),
            func.count().filter(Order.status.in_(ACTIVE_ORDER_STATUSES)),
            func.count().filter(Order.status == OrderStatus.CANCELLED),
            func.count().filter(paid & delivery),
        )
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(CashSession.business_date == day)
    ).one()
    return tuple(int(v) for v in row)  # type: ignore[return-value]


def tables_occupancy(db: Session) -> tuple[int, int]:
    """(tables en service qui portent une commande active, tables en service)."""
    occupied = db.scalar(
        select(func.count(func.distinct(Order.table_id)))
        .join(RestaurantTable, RestaurantTable.id == Order.table_id)
        .where(Order.status.in_(ACTIVE_ORDER_STATUSES), RestaurantTable.is_active.is_(True))
    )
    total = db.scalar(
        select(func.count()).select_from(RestaurantTable).where(RestaurantTable.is_active.is_(True))
    )
    return int(occupied or 0), int(total or 0)


def payments_by_method_provider(
    db: Session, day: date
) -> list[tuple[PaymentMethod, str | None, int, int]]:
    rows = db.execute(
        select(
            Payment.method, Payment.provider, func.count(Payment.id), func.sum(Payment.amount_xof)
        )
        .join(Order, Order.id == Payment.order_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(Payment.status == PaymentStatus.CAPTURED, _paid_in(day, day))
        .group_by(Payment.method, Payment.provider)
        .order_by(func.sum(Payment.amount_xof).desc())
    )
    return [(PaymentMethod(m), p, int(n), int(total or 0)) for m, p, n, total in rows]


def sales_by_hour(db: Session, day: date) -> list[tuple[int, int, int]]:
    """(heure d'encaissement, commandes, CA) ; Abidjan est à UTC."""
    hour = func.extract("hour", func.timezone("UTC", Order.paid_at))
    rows = db.execute(
        select(hour, func.count(Order.id), func.sum(Order.total_ttc_xof))
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(_paid_in(day, day), Order.paid_at.is_not(None))
        .group_by(hour)
        .order_by(hour)
    )
    return [(int(h), int(n), int(total or 0)) for h, n, total in rows]


def sales_by_closer(db: Session, day: date) -> list[tuple[str, str, int, int]]:
    rows = db.execute(
        select(User.id, User.full_name, func.count(Order.id), func.sum(Order.total_ttc_xof))
        .join(User, User.id == Order.closed_by_user_id)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .where(_paid_in(day, day))
        .group_by(User.id, User.full_name)
        .order_by(func.sum(Order.total_ttc_xof).desc())
    )
    return [(str(uid), name, int(n), int(total or 0)) for uid, name, n, total in rows]


def paid_by_server(
    db: Session, day: date, date_to: date | None = None
) -> list[tuple[str | None, str | None, int]]:
    """(serveur de la note, son nom, montant TTC) pour chaque addition réglée de la journée,
    ou des journées comptables de `day` à `date_to` incluses."""
    rows = db.execute(
        select(Order.served_by_user_id, User.full_name, Order.total_ttc_xof)
        .join(CashSession, Order.cash_session_id == CashSession.id)
        .outerjoin(User, User.id == Order.served_by_user_id)
        .where(_paid_in(day, date_to or day))
    )
    return [(uid, name, int(total or 0)) for uid, name, total in rows]


def day_sessions(db: Session, day: date) -> list[tuple[CashSession, str, str]]:
    """Sessions de la journée avec le nom de la caisse et de qui l'a ouverte."""
    rows = db.execute(
        select(CashSession, CashRegister.name, User.full_name)
        .join(CashRegister, CashRegister.id == CashSession.cash_register_id)
        .join(User, User.id == CashSession.opened_by_user_id)
        .where(CashSession.business_date == day)
        .order_by(CashSession.opened_at)
    )
    return [(s, register, opener) for s, register, opener in rows]


# --- Stock à surveiller ------------------------------------------------------------------


def watched_articles(db: Session) -> list[StockArticle]:
    """Protéines et boissons actives, suivies sur le tableau de bord."""
    return (
        db.query(StockArticle)
        .filter(
            StockArticle.is_active.is_(True),
            StockArticle.category.in_(("PROTEINE", "BOISSON")),
        )
        .order_by(StockArticle.name)
        .all()
    )


def last_open_days(db: Session, before: date, count: int) -> list[date]:
    """Les `count` dernières journées de caisse avant `before` (jours d'ouverture réels)."""
    rows = db.execute(
        select(CashSession.business_date)
        .where(CashSession.business_date < before)
        .group_by(CashSession.business_date)
        .order_by(CashSession.business_date.desc())
        .limit(count)
    )
    return [d for (d,) in rows]


def sold_quantity_by_article(db: Session, days: list[date]) -> dict[str, Decimal]:
    """Quantité vendue (sorties à la vente moins remises en stock) par article sur ces jours."""
    if not days:
        return {}
    rows = db.execute(
        select(StockMovement.article_id, func.sum(StockMovement.quantity))
        .where(StockMovement.type.in_(SALE_TYPES), StockMovement.business_date.in_(days))
        .group_by(StockMovement.article_id)
    )
    return {str(aid): -Decimal(qty) for aid, qty in rows}


def articles_sold_since(db: Session, since: date) -> set[str]:
    rows = db.execute(
        select(StockMovement.article_id)
        .where(
            StockMovement.type == StockMovementType.SALE_OUT,
            StockMovement.business_date >= since,
        )
        .distinct()
    )
    return {str(aid) for (aid,) in rows}


def kitchen_outs(
    db: Session, date_from: date, date_to: date
) -> list[tuple[str, date, Decimal, Decimal]]:
    """Sorties cuisine de la période (D28) : (article, journée, quantité sortie, coût unitaire)."""
    rows = db.execute(
        select(
            StockMovement.article_id,
            StockMovement.business_date,
            StockMovement.quantity,
            StockMovement.unit_cost_xof,
        ).where(
            StockMovement.type == StockMovementType.KITCHEN_OUT,
            StockMovement.business_date >= date_from,
            StockMovement.business_date <= date_to,
        )
    )
    return [(str(a), d, -Decimal(q), Decimal(c)) for a, d, q, c in rows]


def kitchen_out_day(db: Session, article_id: str, day: date) -> tuple[Decimal, Decimal]:
    """Sortie cuisine nette d'un article sur une journée : (quantité sortie, valeur en F)."""
    rows = db.execute(
        select(StockMovement.quantity, StockMovement.unit_cost_xof).where(
            StockMovement.type == StockMovementType.KITCHEN_OUT,
            StockMovement.article_id == article_id,
            StockMovement.business_date == day,
        )
    )
    quantity = Decimal(0)
    value = Decimal(0)
    for q, c in rows:
        quantity -= Decimal(q)
        value -= Decimal(q) * Decimal(c)
    return quantity, value


# --- Bilan hebdomadaire (Gestion financière) -----------------------------------------------


def bank_deposits_by_day(db: Session, date_from: date, date_to: date) -> dict[date, int]:
    """Versements bancaires saisis, par journée."""
    rows = db.execute(
        select(BankDeposit.business_date, func.sum(BankDeposit.amount_xof))
        .where(BankDeposit.business_date >= date_from, BankDeposit.business_date <= date_to)
        .group_by(BankDeposit.business_date)
    )
    return {d: int(total or 0) for d, total in rows}


def market_disbursements_by_day(db: Session, date_from: date, date_to: date) -> dict[date, int]:
    """Argent remis sur les bons marché validés (budget + enveloppe condiments), au jour du bon."""
    rows = db.execute(
        select(
            MarketPurchaseList.business_date,
            MarketPurchaseList.total_budget_xof,
            MarketPurchaseList.include_condiments_envelope,
            MarketPurchaseList.condiments_amount_xof,
        ).where(
            MarketPurchaseList.status.in_(("VALIDATED", "COMPLETED")),
            MarketPurchaseList.business_date >= date_from,
            MarketPurchaseList.business_date <= date_to,
        )
    )
    out: dict[date, int] = {}
    for day, budget, envelope, condiments in rows:
        out[day] = out.get(day, 0) + int(budget or 0) + (int(condiments) if envelope else 0)
    return out


def market_received_lines(
    db: Session, date_from: date, date_to: date
) -> list[MarketPurchaseItem]:
    """Lignes de bons marché (non annulés) réceptionnées sur la période."""
    return list(
        db.scalars(
            select(MarketPurchaseItem)
            .join(MarketPurchaseList, MarketPurchaseList.id == MarketPurchaseItem.purchase_list_id)
            .where(
                MarketPurchaseList.status != "CANCELLED",
                MarketPurchaseItem.received_quantity.is_not(None),
                MarketPurchaseItem.stock_date >= date_from,
                MarketPurchaseItem.stock_date <= date_to,
            )
        )
    )


def market_kit_days(db: Session, date_from: date, date_to: date) -> list[tuple[date, int]]:
    """Jour d'entrée du kit condiments de chaque bon qui l'inclut (sa première ligne reçue) et
    montant de son enveloppe."""
    rows = db.execute(
        select(
            func.min(MarketPurchaseItem.stock_date), MarketPurchaseList.condiments_amount_xof
        )
        .join(MarketPurchaseList, MarketPurchaseList.id == MarketPurchaseItem.purchase_list_id)
        .where(
            MarketPurchaseList.status != "CANCELLED",
            MarketPurchaseList.include_condiments_envelope.is_(True),
            MarketPurchaseItem.stock_date.is_not(None),
        )
        .group_by(MarketPurchaseList.id)
    )
    return [
        (d, int(amount)) for d, amount in rows if d is not None and date_from <= d <= date_to
    ]
