"""FNE à la demande (DGI Côte d'Ivoire) : émission, avoir, renvoi, résolution des cas incertains.

Règle centrale : l'API FNE n'est pas idempotente. Un document est commité en `SUBMITTING`
avant l'appel ; si l'issue est inconnue (délai dépassé, 500…), il reste `SUBMITTING` avec
`is_uncertain` et n'est jamais renvoyé sans qu'un responsable ait vérifié l'espace FNE.
"""

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from caisse.core.config import get_settings
from caisse.core.errors import (
    CaisseException,
    FneDocumentStateError,
    FneInvalidDataError,
    FneNotConfiguredError,
    FneOrderInGlobalError,
    FneOrderNotPaidError,
    FneRefundExceedsError,
)
from caisse.domain import fne
from caisse.domain.enums import FneDocumentType, FneStatus, OrderStatus, PaymentMethod
from caisse.domain.fne import (
    FneAuthError,
    FneError,
    FneProvider,
    FneRejectedError,
    FneResult,
    FneUnavailableError,
)
from caisse.models.cash_session import CashSession
from caisse.models.catalog import Product
from caisse.models.customer import Customer
from caisse.models.fne import FneDocument
from caisse.models.order import Order
from caisse.models.user import User
from caisse.repositories import fne as fne_repo
from caisse.repositories import orders as orders_repo
from caisse.repositories import settings as settings_repo
from caisse.schemas.common import ApiWarning
from caisse.schemas.customer import CustomerOut
from caisse.schemas.fne import (
    FiscalGroupLine,
    FneDailySummaryOut,
    FneDocumentOut,
    FneGlobalSummary,
)
from caisse.services import audit_service

logger = logging.getLogger(__name__)

# Backoff des renvois automatiques
RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
)
DEFAULT_WALK_IN = {"company_name": "CLIENT DIVERS", "phone": "0748735573", "email": "restaurantmykpro@gmail.com"}
DEFAULT_STICKER_ALERT = 20
MEASUREMENT_UNIT = "U"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --- Lecture -----------------------------------------------------------------------------


def to_out(db: Session, doc: FneDocument) -> FneDocumentOut:
    numbers = fne_repo.order_numbers(db, {doc.order_id} if doc.order_id else set())
    return _out(doc, numbers)


def to_out_many(db: Session, docs: list[FneDocument]) -> list[FneDocumentOut]:
    numbers = fne_repo.order_numbers(db, {d.order_id for d in docs if d.order_id})
    return [_out(doc, numbers) for doc in docs]


def _out(doc: FneDocument, numbers: dict[str, str]) -> FneDocumentOut:
    customer_out = CustomerOut.model_validate(doc.customer) if doc.customer else None
    customer_name = doc.customer.name if doc.customer else None
    customer_ncc = doc.customer.ncc if doc.customer else None

    return FneDocumentOut(
        id=str(doc.id),
        type=str(doc.type),
        status=str(doc.status),
        is_uncertain=bool(doc.is_uncertain),
        template=doc.template,
        order_id=str(doc.order_id) if doc.order_id else None,
        internal_reference=_internal_reference(doc, numbers),
        customer_id=str(doc.customer_id) if doc.customer_id else None,
        customer=customer_out,
        customer_name=customer_name,
        customer_ncc=customer_ncc,
        parent_document_id=str(doc.parent_document_id) if doc.parent_document_id else None,
        external_number=doc.external_number,
        qr_payload=doc.qr_payload,
        fne_amount_ttc_xof=doc.fne_amount_ttc_xof,
        certified_at=doc.certified_at,
        attempts=doc.attempts,
        last_error=doc.last_error,
        next_retry_at=doc.next_retry_at,
        created_at=doc.created_at,
    )


def _internal_reference(doc: FneDocument, numbers: dict[str, str]) -> str | None:
    if doc.order_id:
        return numbers.get(str(doc.order_id))
    if doc.type == FneDocumentType.GLOBAL:
        count = len((doc.payload or {}).get("order_ids", []))
        return f"Globale clôture · {count} vente{'s' if count > 1 else ''}"
    return None


def get_document(db: Session, document_id: str) -> FneDocument:
    doc = fne_repo.get(db, str(document_id))
    if doc is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Document introuvable",
            detail=f"Document FNE {document_id} introuvable",
            status_code=404,
            meta={"document_id": str(document_id)},
        )
    return doc


def get_for_order(db: Session, order_id: str) -> FneDocument:
    doc = fne_repo.sale_for_order(db, str(order_id))
    if doc is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="FNE non trouvée",
            detail=f"Aucune FNE pour la commande {order_id}",
            status_code=404,
            meta={"order_id": str(order_id)},
        )
    return doc


def receipt_fne_info(doc: FneDocument | None) -> dict[str, Any] | None:
    """Bloc fiscal du ticket de caisse : seulement pour une FNE de vente CERTIFIÉE, avec ce que la
    DGI a renvoyé (numéro `reference`, lien de vérification `token` pour le QR). Une FNE en file,
    incertaine ou refusée n'y figure pas : un ticket ne doit jamais paraître certifié à tort.
    Le QR n'est imprimé que si le lien est une adresse web (certification manuelle sans lien :
    numéro seul)."""
    if doc is None or doc.type != FneDocumentType.FNE or doc.status != FneStatus.CERTIFIED:
        return None
    number = (doc.external_number or "").strip()
    if not number:
        return None
    token = (doc.qr_payload or "").strip()
    return {
        "fne_number": number,
        "qr_url": token if token.startswith(("https://", "http://")) else None,
        # Certifiée par le simulateur (FNE_PROVIDER=mock) : numéro au format réel, sans valeur
        "simulated": token.startswith("mock://"),
    }


def get_duplicate(db: Session, document_id: str) -> FneDocument:
    doc = get_document(db, document_id)
    if doc.status != FneStatus.CERTIFIED:
        raise FneDocumentStateError(
            detail="Seul un document certifié peut être dupliqué",
            meta={"document_id": str(doc.id), "status": doc.status, "reason": "not_certified"},
        )
    return doc


def warnings_for(db: Session, doc: FneDocument) -> list[ApiWarning]:
    warnings: list[ApiWarning] = []
    if doc.status == FneStatus.FAILED:
        warnings.append(ApiWarning(code="FNE_REJECTED", detail=doc.last_error))
    elif doc.is_uncertain:
        warnings.append(ApiWarning(code="FNE_UNCERTAIN", detail=doc.last_error))
    elif doc.status == FneStatus.QUEUED:
        warnings.append(
            ApiWarning(
                code="FNE_QUEUED",
                detail=doc.last_error,
                meta={
                    "next_retry_at": doc.next_retry_at.isoformat() if doc.next_retry_at else None
                },
            )
        )
    threshold = int(
        settings_repo.get_value(db, "fne.sticker_alert_threshold", DEFAULT_STICKER_ALERT)
    )
    if doc.sticker_balance is not None and doc.sticker_balance <= threshold:
        warnings.append(
            ApiWarning(code="FNE_STICKER_LOW", meta={"balance_sticker": doc.sticker_balance})
        )
    return warnings


def daily_summary(db: Session, business_date: date) -> FneDailySummaryOut:
    paid_count, gross = fne_repo.paid_orders_totals(db, business_date)
    certified_count, certified_ttc = fne_repo.certified_orders_totals(db, business_date)
    globals_ = [_global_summary(doc) for doc in fne_repo.globals_for_date(db, business_date)]
    global_pending = sum(
        1 for g in globals_ if g.status in fne_repo.PENDING_STATUSES or g.is_uncertain
    )
    return FneDailySummaryOut(
        business_date=business_date,
        paid_orders=paid_count,
        gross_ttc_xof=gross,
        certified_orders=certified_count,
        certified_ttc_xof=certified_ttc,
        pending_documents=fne_repo.pending_for_date(db, business_date) + global_pending,
        global_certified_ttc_xof=sum(
            g.total_ttc_xof for g in globals_ if g.status == FneStatus.CERTIFIED
        ),
        global_documents=globals_,
        by_fiscal_group=[
            FiscalGroupLine(group=group, quantity=qty, amount_xof=amount)
            for group, qty, amount in fne_repo.fiscal_group_totals(db, business_date)
        ],
    )


def _global_summary(doc: FneDocument) -> FneGlobalSummary:
    payload = doc.payload or {}
    return FneGlobalSummary(
        document_id=str(doc.id),
        status=str(doc.status),
        is_uncertain=bool(doc.is_uncertain),
        external_number=doc.external_number,
        total_ttc_xof=int(payload.get("total_ttc_xof") or 0),
        orders_count=len(payload.get("order_ids", [])),
        last_error=doc.last_error,
        created_at=doc.created_at,
    )


# --- Émission ----------------------------------------------------------------------------


def issue_for_order(
    db: Session,
    order_id: str,
    *,
    template: fne.FneTemplate,
    customer_id: str | None = None,
    payment_method: PaymentMethod | None = None,
    provider: FneProvider | None = None,
    user: User,
    ctx: Any = None,
) -> tuple[FneDocument, bool]:
    """FNE de vente d'une commande soldée. Retourne `(document, envoyé)` : si une FNE existe
    déjà (et n'a pas été refusée), elle est renvoyée telle quelle, sans nouvel appel : un double
    clic ne certifie jamais deux fois. Une FNE refusée est reconstruite et renvoyée."""
    order = orders_repo.get_for_update(db, str(order_id))
    if order is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Commande introuvable",
            detail=f"Commande {order_id} introuvable",
            status_code=404,
            meta={"order_id": str(order_id)},
        )
    existing = fne_repo.sale_for_order(db, order.id)
    if existing is not None and existing.status != FneStatus.FAILED:
        db.rollback()
        return existing, False
    _ensure_not_in_global(db, order)
    if order.status != OrderStatus.PAID:
        raise FneOrderNotPaidError(
            detail=f"La commande {order.order_number} doit être soldée avant émission FNE",
            meta={"order_id": str(order.id), "status": order.status},
        )
    customer = _customer_for(db, template, customer_id)
    payload = _sale_payload(db, order, template, customer, payment_method, user, provider)

    if existing is not None:
        doc = existing
        doc.template = template.value
        doc.customer_id = customer_id
        doc.payload = payload
        doc.last_error = None
    else:
        doc = FneDocument(
            type=FneDocumentType.FNE,
            order_id=order.id,
            cash_session_id=order.cash_session_id,
            customer_id=customer_id,
            template=template.value,
            status=FneStatus.PENDING,
            payload=payload,
            created_by_user_id=user.id,
        )
        db.add(doc)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        winner = fne_repo.sale_for_order(db, str(order_id))
        if winner is None:
            raise
        return winner, False

    audit_service.log(
        db,
        "fne.issue",
        ctx=ctx,
        user_id=user.id,
        entity="fne_document",
        entity_id=str(doc.id),
        after={"order_id": str(order.id), "template": template.value},
    )
    db.commit()
    _submit(db, doc, provider, user_id=user.id, ctx=ctx)
    return doc, True


def _ensure_not_in_global(db: Session, order: Order) -> None:
    covering = fne_repo.global_covering(db, order.id, order.cash_session_id)
    if covering is not None:
        db.rollback()
        raise FneOrderInGlobalError(
            detail=(
                f"La commande {order.order_number} est déjà dans la facture globale de clôture : "
                "une FNE individuelle la certifierait deux fois."
            ),
            meta={"order_id": str(order.id), "global_document_id": str(covering.id)},
        )


# --- Facture globale de clôture (D23) ---------------------------------------------------


def issue_global_for_session(
    db: Session,
    session: CashSession,
    *,
    user_id: str,
    provider: FneProvider | None,
    ctx: Any = None,
) -> FneDocument | None:
    """À la clôture : une seule FNE B2C pour les ventes soldées de la session restées sans FNE
    (CA − FNE individuelles). Le document part en file (`QUEUED`) et le worker l'envoie : la
    clôture n'attend jamais la DGI. Ne valide pas la transaction (la clôture s'en charge).

    Rien n'est créé sans FNE paramétrée (mode manuel), sans vente restante, ou si la session a
    déjà sa facture globale."""
    if provider is None or fne_repo.globals_for_session(db, session.id):
        return None
    orders = fne_repo.uncertified_paid_orders(db, session.id)
    if not orders:
        return None
    order_ids = [str(o.id) for o in orders]
    doc = FneDocument(
        type=FneDocumentType.GLOBAL,
        cash_session_id=session.id,
        template=fne.FneTemplate.B2C.value,
        status=FneStatus.QUEUED,
        next_retry_at=utcnow(),
        payload={"order_ids": order_ids, "total_ttc_xof": sum(o.total_ttc_xof for o in orders)},
        created_by_user_id=user_id,
    )
    user = db.get(User, str(user_id))
    try:
        assert user is not None
        doc.payload = _global_payload(db, order_ids, user)
    except CaisseException as exc:
        # visible et relançable depuis la liste des FNE, sans bloquer la clôture
        doc.status = FneStatus.FAILED
        doc.next_retry_at = None
        doc.last_error = f"{exc.code}: {exc.detail}"[:1000]
    db.add(doc)
    db.flush()
    audit_service.log(
        db,
        "fne.global",
        ctx=ctx,
        user_id=str(user_id),
        entity="fne_document",
        entity_id=str(doc.id),
        after={
            "cash_session_id": str(session.id),
            "orders": len(order_ids),
            "total_ttc_xof": doc.payload.get("total_ttc_xof"),
            "status": doc.status,
        },
    )
    return doc


def _global_payload(db: Session, order_ids: list[str], user: User) -> dict[str, Any]:
    rows = fne_repo.orders_with_items(db, order_ids)
    lines = [
        fne.FneLine(
            description=item.product_name_snapshot,
            quantity=item.quantity,
            unit_price_ttc_xof=item.unit_price_xof,
            vat_rate=Decimal(str(item.vat_rate)),
            reference=_sku(db, item.product_id),
            measurement_unit=MEASUREMENT_UNIT,
        )
        for _, items in rows
        for item in items
    ]
    captured = fne_repo.captured_payments_of(db, order_ids)
    method = fne.dominant_payment_method(captured) if captured else PaymentMethod.CASH
    try:
        request = fne.build_sale_request(
            lines=fne.aggregate_lines(lines),
            client=_client(db, None, user),
            template=fne.FneTemplate.B2C,
            payment_method=fne.payment_method_code(method),
            issuer=_issuer(db),
        )
    except fne.FneMappingError as exc:
        raise FneInvalidDataError(exc.code, exc.detail, meta={"order_ids": order_ids}) from None
    return {
        "request": fne.json_safe(request),
        "payment_method": method.value,
        "order_ids": [str(order.id) for order, _ in rows],
        "total_ttc_xof": sum(order.total_ttc_xof for order, _ in rows),
    }


def resolve_template_for_customer(
    db: Session,
    customer_id: str | None,
    requested_template: fne.FneTemplate | None = None,
) -> fne.FneTemplate:
    """Détermine le gabarit FNE adéquat à partir du client ou d'un gabarit demandé explicitement."""
    if requested_template:
        return requested_template
    if customer_id:
        cust = db.get(Customer, str(customer_id))
        if cust and cust.ncc:
            return fne.FneTemplate.B2B
        if cust and cust.tax_regime in ("B2G", "B2F", "B2C"):
            return fne.FneTemplate(cust.tax_regime)
    return fne.FneTemplate.B2C


def _customer_for(
    db: Session, template: fne.FneTemplate, customer_id: str | None
) -> Customer | None:
    if customer_id is None:
        if template != fne.FneTemplate.B2C:
            raise FneInvalidDataError(
                "FNE_CUSTOMER_REQUIRED",
                f"Client entreprise obligatoire en {template.value}",
                meta={"template": template.value},
            )
        return None
    customer = db.get(Customer, str(customer_id))
    if customer is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Client introuvable",
            detail=f"Client {customer_id} introuvable",
            status_code=404,
            meta={"customer_id": str(customer_id)},
        )
    return customer


def _sale_payload(
    db: Session,
    order: Order,
    template: fne.FneTemplate,
    customer: Customer | None,
    payment_method: PaymentMethod | None,
    user: User,
    provider: FneProvider | None,
) -> dict[str, Any]:
    items = orders_repo.active_items(db, order.id)
    if provider is None:
        return {
            "mode": "manual",
            "template": template.value,
            "order_number": order.order_number,
            "total_ttc_xof": order.total_ttc_xof,
            "lines": [
                {
                    "description": i.product_name_snapshot,
                    "quantity": i.quantity,
                    "unit_price_xof": i.unit_price_xof,
                    "vat_rate": str(i.vat_rate),
                }
                for i in items
            ],
        }
    try:
        captured = fne_repo.captured_payments(db, order.id)
        if payment_method:
            method = payment_method
        elif captured:
            method = fne.dominant_payment_method(captured)
        else:
            method = PaymentMethod.CASH

        request = fne.build_sale_request(
            lines=[
                fne.FneLine(
                    description=item.product_name_snapshot,
                    quantity=item.quantity,
                    unit_price_ttc_xof=item.unit_price_xof,
                    vat_rate=Decimal(str(item.vat_rate)),
                    reference=_sku(db, item.product_id),
                    measurement_unit=MEASUREMENT_UNIT,
                )
                for item in items
            ],
            client=_client(db, customer, user),
            template=template,
            payment_method=fne.payment_method_code(method),
            issuer=_issuer(db),
        )
    except fne.FneMappingError as exc:
        raise FneInvalidDataError(exc.code, exc.detail, meta={"order_id": str(order.id)}) from None

    return {
        "request": fne.json_safe(request),
        "payment_method": method.value,
        "order_item_ids": [str(item.id) for item in items],
    }


def _sku(db: Session, product_id: str | None) -> str | None:
    if not product_id:
        return None
    product = db.get(Product, str(product_id))
    return product.sku if product is not None else None


def _issuer(db: Session) -> fne.FneIssuer:
    settings = get_settings()
    pos = str(settings_repo.get_value(db, "fne.point_of_sale", settings.FNE_POINT_OF_SALE) or "").strip()
    estab = str(settings_repo.get_value(db, "fne.establishment", settings.FNE_ESTABLISHMENT) or "").strip()
    # Si la valeur résolue est l'ancien nom de test 'CAISSE-1' et qu'on appelle l'API de production DGI,
    # basculer automatiquement sur 'point de vente 1' pour éviter le rejet 400 DGI
    if pos == "CAISSE-1" and "services.fne.dgi.gouv.ci" in settings.FNE_API_BASE_URL:
        pos = "point de vente 1"
    if not pos or not estab:
        raise FneNotConfiguredError(meta={"missing_settings": ["fne.point_of_sale", "fne.establishment"]})
    return fne.FneIssuer(point_of_sale=pos, establishment=estab)


def _client(db: Session, customer: Customer | None, user: User) -> fne.FneClient:
    walk_in = {**DEFAULT_WALK_IN, **(settings_repo.get_value(db, "fne.walk_in_client", {}) or {})}
    seller_name = getattr(user, "full_name", None) or getattr(user, "username", "Caissier")
    if customer is None:
        return fne.FneClient(
            company_name=str(walk_in["company_name"]),
            phone=str(walk_in["phone"]),
            email=str(walk_in["email"]),
            seller_name=seller_name,
        )
    return fne.FneClient(
        company_name=customer.name,
        phone=customer.phone or str(walk_in["phone"]),
        email=customer.email or str(walk_in["email"]),
        ncc=customer.ncc,
        seller_name=seller_name,
    )


# --- Avoir -------------------------------------------------------------------------------


def refund(
    db: Session,
    document_id: str,
    *,
    lines: list[tuple[str, int]],
    provider: FneProvider | None = None,
    user: User,
    ctx: Any = None,
) -> FneDocument:
    """Avoir FNE (total ou partiel) sur une FNE certifiée par l'API."""
    parent = fne_repo.get_for_update(db, str(document_id))
    if parent is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Document parent introuvable",
            detail=f"FNE {document_id} introuvable",
            status_code=404,
            meta={"document_id": str(document_id)},
        )
    if (
        parent.type != FneDocumentType.FNE
        or parent.status != FneStatus.CERTIFIED
        or not parent.fne_invoice_id
        or not parent.items_map
        or provider is None
    ):
        raise FneDocumentStateError(
            detail="Ce document n'est pas dans un état permettant un avoir",
            meta={
                "document_id": str(parent.id),
                "status": parent.status,
                "reason": "not_refundable",
            },
        )
    certified = {entry["order_item_id"]: entry for entry in parent.items_map}
    already: dict[str, int] = {}
    for previous in fne_repo.refunds_of(db, parent.id):
        if previous.status == FneStatus.FAILED:
            continue
        for line in previous.payload.get("lines", []):
            already[line["order_item_id"]] = (
                already.get(line["order_item_id"], 0) + line["quantity"]
            )

    requested: dict[str, int] = {}
    for order_item_id, quantity in lines:
        key = str(order_item_id)
        requested[key] = requested.get(key, 0) + quantity
    refund_lines = []
    for key, quantity in requested.items():
        entry = certified.get(key)
        if entry is None:
            raise CaisseException(
                code="NOT_FOUND",
                title="Ligne non trouvée",
                detail=f"Ligne {key} absente de la facture certifiée",
                status_code=404,
                meta={"order_item_id": key},
            )
        available = int(entry["quantity"]) - already.get(key, 0)
        if quantity > available:
            raise FneRefundExceedsError(
                detail=f"Quantité demandée ({quantity}) dépasse le disponible ({available}) pour {key}",
                meta={"order_item_id": key, "requested": quantity, "available": available},
            )
        refund_lines.append(
            {"order_item_id": key, "fne_item_id": entry["fne_item_id"], "quantity": quantity}
        )

    doc = FneDocument(
        type=FneDocumentType.REFUND,
        order_id=parent.order_id,
        cash_session_id=parent.cash_session_id,
        customer_id=parent.customer_id,
        template=parent.template,
        parent_document_id=parent.id,
        status=FneStatus.PENDING,
        payload={
            "fne_invoice_id": parent.fne_invoice_id,
            "request": fne.build_refund_request(
                [(line["fne_item_id"], line["quantity"]) for line in refund_lines]
            ),
            "lines": refund_lines,
        },
        created_by_user_id=user.id,
    )
    db.add(doc)
    db.flush()
    audit_service.log(
        db,
        "fne.refund",
        ctx=ctx,
        user_id=user.id,
        entity="fne_document",
        entity_id=str(doc.id),
        after={"parent_document_id": str(parent.id), "lines": refund_lines},
    )
    db.commit()
    _submit(db, doc, provider, user_id=user.id, ctx=ctx)
    return doc


# --- Renvoi et résolution ----------------------------------------------------------------


def retry(
    db: Session,
    document_id: str,
    *,
    provider: FneProvider | None = None,
    user: User,
    ctx: Any = None,
) -> FneDocument:
    doc = fne_repo.get_for_update(db, str(document_id))
    if doc is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Document introuvable",
            detail=f"Document {document_id} introuvable",
            status_code=404,
            meta={"document_id": str(document_id)},
        )
    if doc.is_uncertain:
        _state_error(doc, "uncertain")
    if doc.status not in (FneStatus.QUEUED, FneStatus.FAILED, FneStatus.PENDING):
        _state_error(doc, "not_retryable")
    if doc.type == FneDocumentType.FNE and doc.order_id:
        order = orders_repo.get(db, doc.order_id)
        assert order is not None
        if fne_repo.global_covering(db, order.id, order.cash_session_id) is not None:
            _state_error(doc, "in_global")
    if doc.status == FneStatus.FAILED and doc.type == FneDocumentType.GLOBAL:
        doc.payload = _global_payload(db, list(doc.payload.get("order_ids", [])), user)
        doc.last_error = None
    if doc.status == FneStatus.FAILED and doc.type == FneDocumentType.FNE and doc.order_id:
        order = orders_repo.get(db, doc.order_id)
        assert order is not None
        template = fne.FneTemplate(doc.template or fne.FneTemplate.B2C.value)
        stored_method = doc.payload.get("payment_method")
        doc.payload = _sale_payload(
            db,
            order,
            template,
            _customer_for(db, template, doc.customer_id),
            PaymentMethod(stored_method) if stored_method else None,
            user,
            provider,
        )
    audit_service.log(
        db,
        "fne.retry",
        ctx=ctx,
        user_id=user.id,
        entity="fne_document",
        entity_id=str(doc.id),
        before={"status": doc.status, "last_error": doc.last_error},
    )
    db.commit()
    _submit(db, doc, provider, user_id=user.id, ctx=ctx)
    return doc


# Alias de compatibilité
retry_document = retry


class WorkerContext:
    device_id: str = "fne-worker"
    ip: str | None = None


WORKER_CTX = WorkerContext()


def retry_next_due(db: Session, provider: FneProvider) -> FneDocument | None:
    """Renvoi automatique du plus ancien document en file dont l'échéance est passée ; `None`
    s'il n'y en a pas. Un nouvel échec certain le remet en file au palier suivant de
    `RETRY_DELAYS`. Les documents refusés ou incertains restent manuels."""
    doc = fne_repo.next_due(db, utcnow())
    if doc is None:
        db.rollback()
        return None
    _submit(db, doc, provider, user_id=None, ctx=WORKER_CTX)
    return doc


def resolve(
    db: Session,
    document_id: str,
    *,
    is_certified: bool,
    external_number: str | None = None,
    qr_payload: str | None = None,
    provider: FneProvider | None = None,
    user: User,
    ctx: Any = None,
) -> FneDocument:
    """Clôture d'un cas incertain après vérification dans l'espace FNE."""
    doc = fne_repo.get_for_update(db, str(document_id))
    if doc is None:
        raise CaisseException(
            code="NOT_FOUND",
            title="Document introuvable",
            detail=f"Document {document_id} introuvable",
            status_code=404,
            meta={"document_id": str(document_id)},
        )
    if not doc.is_uncertain:
        _state_error(doc, "not_uncertain")
    before = {"status": doc.status, "last_error": doc.last_error}
    if is_certified:
        if not (external_number or "").strip():
            raise CaisseException(
                code="VALIDATION_ERROR",
                title="Numéro FNE obligatoire",
                detail="Le numéro FNE est obligatoire si la facture a été certifiée",
                status_code=422,
                meta={"fields": [{"loc": ["body", "external_number"], "type": "missing"}]},
            )
        doc.status = FneStatus.CERTIFIED
        doc.external_number = (external_number or "").strip()
        doc.qr_payload = qr_payload
        doc.certified_at = utcnow()
        doc.is_uncertain = False
    else:
        doc.is_uncertain = False
        doc.status = FneStatus.PENDING
    audit_service.log(
        db,
        "fne.resolve",
        ctx=ctx,
        user_id=user.id,
        entity="fne_document",
        entity_id=str(doc.id),
        before=before,
        after={"is_certified": is_certified, "external_number": doc.external_number},
    )
    db.commit()
    if not is_certified:
        _submit(db, doc, provider, user_id=user.id, ctx=ctx)
    return doc


def _state_error(doc: FneDocument, reason: str) -> None:
    raise FneDocumentStateError(
        detail=f"Le document est dans l'état {doc.status} ({reason})",
        meta={
            "document_id": str(doc.id),
            "status": doc.status,
            "is_uncertain": doc.is_uncertain,
            "reason": reason,
        },
    )


# --- Appel FNE ---------------------------------------------------------------------------


def _submit(
    db: Session,
    doc: FneDocument,
    provider: FneProvider | None,
    *,
    user_id: str | None = None,
    ctx: Any = None,
) -> None:
    if provider is None:
        doc.status = FneStatus.MANUAL
        db.commit()
        return

    doc.status = FneStatus.SUBMITTING
    doc.is_uncertain = False
    doc.attempts += 1
    doc.next_retry_at = None
    db.commit()

    timeout = get_settings().fne_sync_timeout_seconds
    request: dict[str, Any] = doc.payload.get("request", {})
    try:
        if doc.type == FneDocumentType.REFUND:
            result = provider.refund(doc.payload["fne_invoice_id"], request, timeout=timeout)
        else:
            result = provider.sign(request, timeout=timeout)
    except FneRejectedError as exc:
        doc.status = FneStatus.FAILED
        _record_error(doc, exc)
    except (FneAuthError, FneUnavailableError) as exc:
        doc.status = FneStatus.QUEUED
        doc.next_retry_at = utcnow() + RETRY_DELAYS[min(doc.attempts, len(RETRY_DELAYS)) - 1]
        _record_error(doc, exc)
    except FneError as exc:
        doc.is_uncertain = True
        _record_error(doc, exc)
    else:
        _record_success(doc, result)

    audit_service.log(
        db,
        "fne.submit",
        ctx=ctx,
        user_id=str(user_id) if user_id else None,
        entity="fne_document",
        entity_id=str(doc.id),
        after={
            "status": doc.status,
            "is_uncertain": doc.is_uncertain,
            "external_number": doc.external_number,
            "attempts": doc.attempts,
        },
    )
    db.commit()
    logger.info(
        "fne_submitted document_id=%s status=%s is_uncertain=%s attempts=%s",
        str(doc.id),
        doc.status,
        doc.is_uncertain,
        doc.attempts,
    )


def _record_error(doc: FneDocument, exc: FneError) -> None:
    doc.last_error = f"{type(exc).__name__}: {exc}"[:1000]
    if isinstance(exc.body, dict):
        doc.raw_response = exc.body


def _record_success(doc: FneDocument, result: FneResult) -> None:
    doc.status = FneStatus.CERTIFIED
    doc.external_number = result.external_number
    doc.qr_payload = result.qr_payload
    doc.raw_response = result.raw
    doc.certified_at = utcnow()
    doc.last_error = None
    doc.fne_amount_ttc_xof = result.amount_ttc
    doc.sticker_balance = result.balance_sticker
    if doc.type == FneDocumentType.GLOBAL:
        doc.fne_invoice_id = result.invoice_id
    if doc.type == FneDocumentType.FNE:
        doc.fne_invoice_id = result.invoice_id
        order_item_ids: list[str] = doc.payload.get("order_item_ids", [])
        if len(result.items) == len(order_item_ids):
            doc.items_map = [
                {"order_item_id": oid, "fne_item_id": item.id, "quantity": item.quantity}
                for oid, item in zip(order_item_ids, result.items, strict=True)
            ]
        else:
            logger.warning(
                "fne_items_mismatch document_id=%s sent=%s received=%s",
                str(doc.id),
                len(order_item_ids),
                len(result.items),
            )
