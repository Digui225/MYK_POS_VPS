from datetime import date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from caisse.core.pagination import PageRequest, newest_first
from caisse.models.cash_session import CashSession
from caisse.models.catalog import Product
from caisse.models.order import Order, OrderItem
from caisse.repositories.base import BaseRepository


class OrderRepository(BaseRepository[Order]):
    def __init__(self, db: Session):
        super().__init__(db, Order)

    def get_by_id_with_items(self, order_id: str) -> Order | None:
        return (
            self.db.query(Order)
            .options(joinedload(Order.items))
            .filter(Order.id == str(order_id))
            .first()
        )

    def get_active_order_by_table_id(self, table_id: str) -> Order | None:
        return (
            self.db.query(Order)
            .filter(
                Order.table_id == str(table_id),
                Order.status.in_(["OPEN", "PARTIALLY_PAID"]),
            )
            .order_by(Order.opened_at.asc())
            .first()
        )

    def get_active_orders_by_table_id(self, table_id: str) -> list[Order]:
        return (
            self.db.query(Order)
            .options(joinedload(Order.items), joinedload(Order.opened_by))
            .filter(
                Order.table_id == str(table_id),
                Order.status.in_(["OPEN", "PARTIALLY_PAID"]),
            )
            .order_by(Order.opened_at.asc())
            .all()
        )

    def get_next_daily_sequence(self, business_date_str: str) -> int:
        last_order = (
            self.db.query(Order.order_number)
            .filter(Order.order_number.like(f"{business_date_str}-%"))
            .order_by(Order.order_number.desc())
            .first()
        )
        if last_order and last_order[0]:
            try:
                seq_str = last_order[0].rsplit("-", 1)[-1]
                return int(seq_str) + 1
            except (ValueError, IndexError):
                pass
        return 1

    def add_item(self, item: OrderItem) -> OrderItem:
        self.db.add(item)
        self.db.flush()
        return item

    def best_selling_products(self, *, since: datetime, limit: int) -> list[tuple[str, int]]:
        """(product_id, quantité vendue) des produits actifs, commandes réglées depuis `since`."""
        sold = func.sum(OrderItem.quantity).label("sold")
        rows = (
            self.db.query(OrderItem.product_id, sold)
            .join(Order, Order.id == OrderItem.order_id)
            .join(Product, Product.id == OrderItem.product_id)
            .filter(
                Order.status == "PAID",
                Order.opened_at >= since,
                OrderItem.removed_at.is_(None),
                Product.is_active.is_(True),
            )
            .group_by(OrderItem.product_id)
            .order_by(sold.desc(), OrderItem.product_id)
            .limit(limit)
            .all()
        )
        return [(str(product_id), int(quantity)) for product_id, quantity in rows]

    def get_item_by_id(self, item_id: str) -> OrderItem | None:
        return self.db.query(OrderItem).filter(OrderItem.id == str(item_id)).first()

    def list_orders(
        self,
        session_id: str | None = None,
        status: str | None = None,
        business_date: date | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        order_type: str | None = None,
        search: str | None = None,
        page: PageRequest | None = None,
        limit: int | None = None,
    ) -> list[Order]:
        if page is not None:
            stmt = newest_first(
                select(Order).options(
                    joinedload(Order.items),
                    joinedload(Order.table),
                    selectinload(Order.payments),
                ),
                Order.opened_at,
                Order.id,
                page,
            )
            if session_id:
                stmt = stmt.where(Order.cash_session_id == str(session_id))
            if status:
                stmt = stmt.where(Order.status == status)
            if business_date or date_from or date_to:
                stmt = stmt.join(CashSession, CashSession.id == Order.cash_session_id)
                if business_date:
                    stmt = stmt.where(CashSession.business_date == business_date)
                if date_from:
                    stmt = stmt.where(CashSession.business_date >= date_from)
                if date_to:
                    stmt = stmt.where(CashSession.business_date <= date_to)
            if order_type == "TAKEAWAY":
                stmt = stmt.where(Order.table_id.is_(None), Order.service_mode != "LIVRAISON")
            elif order_type == "DELIVERY":
                stmt = stmt.where(Order.service_mode == "LIVRAISON")
            elif order_type == "DINE_IN":
                stmt = stmt.where(Order.table_id.is_not(None))
            if search and search.strip():
                term = f"%{search.strip()}%"
                stmt = stmt.where(
                    or_(
                        Order.order_number.ilike(term),
                        Order.note_label.ilike(term),
                        Order.items.any(OrderItem.product_name_snapshot.ilike(term)),
                    )
                )
            return list(self.db.scalars(stmt).unique().all())

        query = self.db.query(Order).options(
            joinedload(Order.items), joinedload(Order.table), selectinload(Order.payments)
        )
        if session_id:
            query = query.filter(Order.cash_session_id == str(session_id))
        if status:
            query = query.filter(Order.status == status)
        if business_date or date_from or date_to:
            query = query.join(CashSession, CashSession.id == Order.cash_session_id)
            if business_date:
                query = query.filter(CashSession.business_date == business_date)
            if date_from:
                query = query.filter(CashSession.business_date >= date_from)
            if date_to:
                query = query.filter(CashSession.business_date <= date_to)
        if order_type == "TAKEAWAY":
            query = query.filter(Order.table_id.is_(None), Order.service_mode != "LIVRAISON")
        elif order_type == "DELIVERY":
            query = query.filter(Order.service_mode == "LIVRAISON")
        elif order_type == "DINE_IN":
            query = query.filter(Order.table_id.is_not(None))
        if search and search.strip():
            term = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    Order.order_number.ilike(term),
                    Order.note_label.ilike(term),
                    Order.items.any(OrderItem.product_name_snapshot.ilike(term)),
                )
            )
        return query.order_by(Order.opened_at.desc(), Order.id.desc()).limit(limit or 50).all()


def get(db: Session, order_id: str) -> Order | None:
    return db.get(Order, str(order_id))


def get_for_update(db: Session, order_id: str) -> Order | None:
    return db.query(Order).filter(Order.id == str(order_id)).with_for_update().first()


def active_items(db: Session, order_id: str) -> list[OrderItem]:
    return (
        db.query(OrderItem)
        .filter(OrderItem.order_id == str(order_id), OrderItem.removed_at.is_(None))
        .all()
    )
