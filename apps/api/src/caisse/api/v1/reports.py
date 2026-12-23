import csv
import io
from datetime import date
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from caisse.core import idempotency
from caisse.core.config import get_settings
from caisse.core.database import get_db
from caisse.core.deps import DbSession, Responsable, get_current_user
from caisse.core.errors import CaisseException
from caisse.core.idempotency import OptionalIdempotencyKey
from caisse.domain.server_sales_rules import SalesPeriod
from caisse.models.user import User
from caisse.schemas.reports import (
    DailyReportEmailOut,
    DashboardKpiResponse,
    DashboardOut,
    ProteinYieldReportOut,
    SalesReportOut,
    ServerSalesPeriodOut,
    StockReportOut,
    WeeklyBalanceOut,
    WeeklyTrendOut,
)
from caisse.services import (
    daily_report_mail_service,
    reporting_service,
    stock_service,
    weekly_balance_mail_service,
)
from caisse.services.reporting_service import ReportingService
from caisse.services.weekly_balance_pdf import build_weekly_balance_pdf

router = APIRouter(prefix="/reports", tags=["Tableau de Bord & Rapports"])

DateFrom = Annotated[
    date | None, Query(description="Première journée incluse ; défaut : la date de fin")
]
DateTo = Annotated[
    date | None, Query(description="Dernière journée incluse ; défaut : journée en cours")
]


def _period(db: Session, date_from: date | None, date_to: date | None) -> tuple[date, date]:
    end = date_to or stock_service.business_day(db)
    return date_from or end, end


@router.get("/dashboard", response_model=DashboardKpiResponse, summary="Tableau de bord direction (KPIs)")
def get_dashboard_kpis(
    date: Optional[str] = Query(None, description="Date d'exploitation (YYYY-MM-DD), défaut aujourd'hui"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DashboardKpiResponse:
    service = ReportingService(db)
    return service.get_dashboard_kpis(business_date_str=date)


@router.get("/overview", response_model=DashboardOut, summary="Tableau de bord de gestion de la journée")
def get_dashboard_overview(
    _: Responsable,
    db: DbSession,
    business_date: Annotated[
        date | None, Query(description="Journée comptable ; défaut : journée en cours")
    ] = None,
) -> DashboardOut:
    """Synthèse d'exploitation complète : ventes, couverts, tables, encaissements,
    top produits, heures, caissiers, sessions, alertes de stock et FNE."""
    return reporting_service.dashboard(db, business_date or stock_service.business_day(db))


@router.get(
    "/server-sales",
    response_model=ServerSalesPeriodOut,
    summary="Ventes par serveur sur un jour, une semaine ou un mois",
)
def server_sales_endpoint(
    _: Responsable,
    db: DbSession,
    period: Annotated[
        SalesPeriod, Query(description="DAY, WEEK (lundi → dimanche) ou MONTH (mois calendaire)")
    ] = "DAY",
    business_date: Annotated[
        date | None,
        Query(description="Journée de référence ; défaut : journée en cours"),
    ] = None,
) -> ServerSalesPeriodOut:
    """Additions réglées rangées par serveur de la note ; les commandes sans serveur forment
    la ligne « Caisse », la somme vaut le chiffre d'affaires de la période."""
    day = business_date or stock_service.business_day(db)
    return reporting_service.server_sales_report(db, day, period)


@router.get("/sales", response_model=SalesReportOut, summary="Tableau des ventes et marges")
def sales_report_endpoint(
    _: Responsable,
    db: DbSession,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> SalesReportOut:
    """Commandes soldées de la période : chiffre d'affaires, coût matière des fiches techniques,
    marges, détail par jour, produit, catégorie et moyen de paiement, écarts de caisse."""
    start, end = _period(db, date_from, date_to)
    return reporting_service.sales_report(db, start, end)


@router.post(
    "/daily-sales/email",
    response_model=DailyReportEmailOut,
    summary="Envoyer par mail le rapport de ventes PDF d'une journée",
)
def email_daily_sales_report(
    user: Responsable,
    db: DbSession,
    request: Request,
    response: Response,
    business_date: Annotated[
        date | None, Query(description="Journée comptable ; défaut : journée en cours")
    ] = None,
    idempotency_key: OptionalIdempotencyKey = None,
) -> DailyReportEmailOut:
    """Programme l'envoi du rapport (le même que celui de la clôture) aux destinataires réglés dans
    Administration ; l'outbox l'envoie dans la minute. Sert aussi à tester la configuration SMTP."""
    day = business_date or stock_service.business_day(db)
    request_hash = idempotency.hash_request({"business_date": day.isoformat()})
    if idempotency_key:
        replay = idempotency.find_replay(
            db, idempotency_key, method="POST", path=request.url.path, request_hash=request_hash
        )
        if replay is not None:
            idempotency.apply_replay_headers(response)
            return DailyReportEmailOut.model_validate(replay)

    if not get_settings().mail_enabled:
        raise CaisseException(
            code="MAIL_NOT_CONFIGURED",
            title="Envoi de mails non configuré",
            detail="Le relais SMTP n'est pas configuré sur le serveur (SMTP_HOST, SMTP_FROM).",
            status_code=409,
        )
    recipients = daily_report_mail_service.get_recipients(db)
    if not recipients:
        raise CaisseException(
            code="NO_REPORT_RECIPIENTS",
            title="Aucun destinataire",
            detail="Ajoutez au moins une adresse dans Administration > Paramètres.",
            status_code=409,
        )
    daily_report_mail_service.enqueue_daily_report(db, day, trigger="MANUAL")
    result = DailyReportEmailOut(business_date=day, recipients=recipients, queued=True)

    if idempotency_key:
        idempotency.save(
            db,
            idempotency_key,
            method="POST",
            path=request.url.path,
            request_hash=request_hash,
            status=200,
            body=result.model_dump(mode="json"),
            user_id=user.id,
        )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            replay = idempotency.find_replay(
                db, idempotency_key, method="POST", path=request.url.path, request_hash=request_hash
            )
            if replay is not None:
                idempotency.apply_replay_headers(response)
                return DailyReportEmailOut.model_validate(replay)
        raise
    return result


@router.get(
    "/weekly-balance",
    response_model=WeeklyBalanceOut,
    summary="Bilan hebdomadaire vente / achat d'un mois (Gestion financière)",
)
def weekly_balance_endpoint(
    _: Responsable,
    db: DbSession,
    month: Annotated[
        str | None,
        Query(
            pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
            description="Mois AAAA-MM ; défaut : mois de la journée en cours",
        ),
    ] = None,
) -> WeeklyBalanceOut:
    """Semaines du lundi au vendredi (une semaine appartient au mois de son lundi) : chiffre
    d'affaires, achats (bons marché réceptionnés), marge = CA - achats, versements bancaires,
    décaissements (argent remis sur les bons marché validés), total, et samedis/dimanches à
    part."""
    return reporting_service.weekly_balance(db, _month_start(db, month))


_MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


def _month_start(db: Session, month: str | None) -> date:
    if month:
        year, mon = (int(x) for x in month.split("-"))
        return date(year, mon, 1)
    return weekly_balance_mail_service.week_month(stock_service.business_day(db))


@router.get(
    "/weekly-balance/trend",
    response_model=WeeklyTrendOut,
    summary="Évolution des semaines sur 6 mois (Gestion financière)",
)
def weekly_trend_endpoint(
    _: Responsable,
    db: DbSession,
    month: Annotated[
        str | None,
        Query(pattern=_MONTH_PATTERN, description="Dernier mois AAAA-MM ; défaut : mois en cours"),
    ] = None,
) -> WeeklyTrendOut:
    """Mêmes semaines et mêmes chiffres que le bilan hebdomadaire, sur les 6 mois qui finissent
    par `month`."""
    return reporting_service.weekly_trend(
        db, _month_start(db, month), stock_service.business_day(db)
    )


@router.get(
    "/weekly-balance/pdf",
    summary="Bilan hebdomadaire vente / achat d'un mois en PDF",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def weekly_balance_pdf_endpoint(
    _: Responsable,
    db: DbSession,
    month: Annotated[
        str | None, Query(pattern=_MONTH_PATTERN, description="Mois AAAA-MM ; défaut : mois en cours")
    ] = None,
    focus: Annotated[
        date | None, Query(description="Un jour de la semaine à mettre en avant")
    ] = None,
) -> Response:
    balance = reporting_service.weekly_balance(db, _month_start(db, month))
    pdf = build_weekly_balance_pdf(balance, focus=focus)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="Bilan_Vente_Achat_{balance.month}.pdf"'
        },
    )


@router.post(
    "/weekly-balance/email",
    response_model=DailyReportEmailOut,
    summary="Envoyer par mail le bilan hebdomadaire d'une semaine",
)
def email_weekly_balance(
    _: Responsable,
    db: DbSession,
    business_date: Annotated[
        date | None, Query(description="Un jour de la semaine du bilan ; défaut : journée en cours")
    ] = None,
) -> DailyReportEmailOut:
    """Programme l'envoi du bilan (PDF du mois, semaine mise en avant) aux destinataires du
    rapport du jour ; l'outbox l'envoie dans la minute. Il part aussi tout seul à chaque clôture
    d'un vendredi."""
    day = business_date or stock_service.business_day(db)
    if not get_settings().mail_enabled:
        raise CaisseException(
            code="MAIL_NOT_CONFIGURED",
            title="Envoi de mails non configuré",
            detail="Le relais SMTP n'est pas configuré sur le serveur (SMTP_HOST, SMTP_FROM).",
            status_code=409,
        )
    recipients = daily_report_mail_service.get_recipients(db)
    if not recipients:
        raise CaisseException(
            code="NO_REPORT_RECIPIENTS",
            title="Aucun destinataire",
            detail="Ajoutez au moins une adresse dans Administration > Paramètres.",
            status_code=409,
        )
    weekly_balance_mail_service.enqueue_weekly_balance(db, day, trigger="MANUAL")
    db.commit()
    return DailyReportEmailOut(business_date=day, recipients=recipients, queued=True)


@router.get("/stock", response_model=StockReportOut, summary="Tableau du stock et valorisation")
def stock_report_endpoint(
    _: Responsable,
    db: DbSession,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> StockReportOut:
    """Rapport de stock complet : stock initial, entrées achats, ventes sorties matière,
    pertes déclarées, écarts d'inventaire, stock final, valorisation au CMP et alertes."""
    start, end = _period(db, date_from, date_to)
    return reporting_service.stock_report(db, start, end)


@router.get("/sales/export", summary="Export CSV du tableau des ventes et marges")
def export_sales_csv(
    _: Responsable,
    db: DbSession,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> Response:
    """Génère et télécharge un fichier CSV formaté pour Excel avec séparateur point-virgule (BOM UTF-8)
    reprenant le suivi journalier des ventes, achats, marges, dépenses et versements banque."""
    start, end = _period(db, date_from, date_to)
    report = reporting_service.sales_report(db, start, end)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow([
        "Jour",
        "Date",
        "Commandes",
        "Achats Reçus (XOF)",
        "Coût Matière (XOF)",
        "Ventes (CA) (XOF)",
        "Marge Brute (XOF)",
        "Taux Marge (%)",
        "Dépenses Caisse (XOF)",
        "Résultat Net (XOF)",
        "Total Versé (sans fond de caisse) (XOF)",
        "Écart Caisse après régularisation (XOF)",
        "Versement Banque (XOF)",
    ])

    for day in report.by_day:
        day_date_str = day.business_date.isoformat() if hasattr(day.business_date, "isoformat") else str(day.business_date)
        day_num = day.business_date.day if hasattr(day.business_date, "day") else (int(day_date_str.split("-")[2]) if "-" in day_date_str else 1)
        used_amount = (day.recipe_cost_xof or 0) + (day.inventory_consumption_xof or 0)
        writer.writerow([
            f"Jour {day_num}",
            day_date_str,
            day.orders_count or 0,
            day.purchases_xof or 0,
            used_amount,
            day.revenue_xof or 0,
            day.gross_margin_xof or 0,
            f"{day.gross_margin_rate or 0}%",
            day.expenses_xof or 0,
            day.net_result_xof or 0,
            day.remitted_xof,
            day.adjusted_cash_variance_xof,
            day.bank_deposit_xof or 0,
        ])

    totals = report.totals
    total_purchases = sum(d.purchases_xof or 0 for d in report.by_day)
    total_used = (totals.recipe_cost_xof or 0) + (totals.inventory_consumption_xof or 0)
    total_margin_rate = (
        round((totals.gross_margin_xof / totals.revenue_xof) * 100, 1)
        if totals.revenue_xof and totals.revenue_xof > 0
        else 0
    )
    total_remitted = totals.remitted_xof
    total_cash_variance = sum(d.adjusted_cash_variance_xof for d in report.by_day)

    writer.writerow([
        "TOTAL MENSUEL",
        f"{start} au {end}",
        totals.orders_count or 0,
        total_purchases,
        total_used,
        totals.revenue_xof or 0,
        totals.gross_margin_xof or 0,
        f"{total_margin_rate}%",
        totals.expenses_xof or 0,
        totals.net_result_xof or 0,
        total_remitted,
        total_cash_variance,
        totals.bank_deposit_xof or 0,
    ])

    csv_content = "\ufeff" + output.getvalue()
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="suivi_ventes_{start}_{end}.csv"'
        },
    )


@router.get(
    "/protein-yields",
    response_model=ProteinYieldReportOut,
    summary="Contrôle des rendements de viandes et protéines",
)
def protein_yields_endpoint(
    _: Responsable,
    db: DbSession,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> ProteinYieldReportOut:
    """Contrôle des rendements des protéines : compare la matière première sortie
    avec les portions théoriques attendues d'après les fiches techniques, les plats
    réellement vendus en caisse et les pertes déclarées pour détecter les anomalies."""
    start, end = _period(db, date_from, date_to)
    return reporting_service.protein_yield_report(db, start, end)


@router.get("/protein-yields/export", summary="Export CSV du contrôle des rendements viandes et poissons")
def export_protein_yields_csv(
    _: Responsable,
    db: DbSession,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> Response:
    """Génère et télécharge un fichier CSV formaté pour Excel avec séparateur point-virgule
    détaillant le rendement des viandes et poissons (sorties stock vs fiches vs plats vendus)."""
    start, end = _period(db, date_from, date_to)
    report = reporting_service.protein_yield_report(db, start, end)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow([
        "Protéine",
        "Unité",
        "Stock Sorti",
        "Portions Théoriques",
        "Portions Vendues",
        "Pertes Déclarées",
        "Écart Portions",
        "Rendement (%)",
        "Impact Financier (XOF)",
        "Statut",
    ])

    for item in report.items:
        yield_rate = (
            round((item.sold_dishes / item.theoretical_dishes) * 100, 1)
            if item.theoretical_dishes > 0
            else 100.0
        )
        writer.writerow([
            item.article_name,
            item.unit,
            item.consumed_quantity,
            item.theoretical_dishes,
            item.sold_dishes,
            item.loss_dishes,
            item.variance_dishes,
            f"{yield_rate}%",
            item.financial_impact_xof,
            item.status,
        ])

    totals = report.totals
    total_yield = (
        round((totals.total_sold_dishes / totals.total_theoretical_dishes) * 100, 1)
        if totals.total_theoretical_dishes > 0
        else 100.0
    )
    writer.writerow([
        "TOTAL",
        "—",
        "—",
        totals.total_theoretical_dishes,
        totals.total_sold_dishes,
        sum(item.loss_dishes for item in report.items),
        totals.total_variance_dishes,
        f"{total_yield}%",
        totals.total_financial_impact_xof,
        f"{totals.anomalies_count} anomalie(s)" if totals.anomalies_count > 0 else "CONFORME",
    ])

    csv_content = "\ufeff" + output.getvalue()
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="rendement_proteines_{start}_{end}.csv"'
        },
    )

