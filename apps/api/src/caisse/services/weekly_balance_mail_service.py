"""Envoi par mail du bilan hebdomadaire vente / achat (Gestion financière).

Chaque clôture de caisse d'un vendredi inscrit un événement `WEEKLY_BALANCE_EMAIL` dans
l'outbox (même transaction) ; le responsable peut aussi l'envoyer à la main. Le worker produit le
PDF du mois, la semaine du bilan mise en avant, et l'envoie aux destinataires du rapport du jour
(Administration > Paramètres). Si la caisse est clôturée plusieurs fois le vendredi, le dernier
bilan reçu fait foi.
"""

import logging
from datetime import date, timedelta
from html import escape
from typing import Any

from sqlalchemy.orm import Session

from caisse.core.config import get_settings
from caisse.infrastructure.mail import MailAttachment, OutgoingMail, send_mail
from caisse.models.outbox import OutboxEvent
from caisse.schemas.reports import WeeklyBalanceOut, WeeklyBalanceWeek
from caisse.services import reporting_service
from caisse.services.daily_report_mail_service import (
    AUTO_NOTICE,
    GREETING,
    SIGNATURE,
    get_recipients,
)
from caisse.services.daily_report_pdf import format_xof
from caisse.services.weekly_balance_pdf import build_weekly_balance_pdf, month_label

logger = logging.getLogger(__name__)

EVENT_TYPE = "WEEKLY_BALANCE_EMAIL"
FRIDAY = 4


def week_month(day: date) -> date:
    """Mois du bilan : celui du lundi de la semaine du jour."""
    return (day - timedelta(days=day.weekday())).replace(day=1)


def enqueue_weekly_balance(db: Session, day: date, *, trigger: str) -> OutboxEvent | None:
    """Inscrit l'envoi du bilan de la semaine de `day` (sans valider la transaction). Rien sans
    destinataire ni relais SMTP."""
    if not get_settings().mail_enabled or not get_recipients(db):
        return None
    event = OutboxEvent(
        event_type=EVENT_TYPE,
        aggregate_type="BusinessWeek",
        aggregate_id=day.isoformat(),
        payload={"business_date": day.isoformat(), "trigger": trigger},
        status="PENDING",
    )
    db.add(event)
    return event


def _week_of(balance: WeeklyBalanceOut, day: date) -> WeeklyBalanceWeek | None:
    return next((w for w in balance.weeks if w.date_from <= day <= w.date_to), None)


def _figures(week: WeeklyBalanceWeek) -> list[tuple[str, str]]:
    return [
        ("Chiffre d'affaires", format_xof(week.revenue_xof)),
        ("Achats", format_xof(week.purchases_xof)),
        ("Marge", format_xof(week.margin_xof)),
        ("Versements", format_xof(week.bank_deposits_xof)),
        ("Décaissements", format_xof(week.disbursements_xof)),
    ]


def build_mail(day: date, balance: WeeklyBalanceOut, pdf: bytes, to: list[str]) -> OutgoingMail:
    week = _week_of(balance, day)
    period = (
        f"semaine du {week.date_from:%d/%m} au {week.date_to:%d/%m/%Y}"
        if week
        else month_label(balance.month)
    )
    figures = _figures(week) if week else []
    intro = f"Veuillez trouver ci-joint le bilan vente / achat de la {period}."
    month_line = (
        f"Le PDF reprend toutes les semaines de {month_label(balance.month)} et leur total."
    )
    text = [GREETING, "", intro, ""]
    text += [f"{label} : {value}" for label, value in figures]
    text += ["", month_line, "", *SIGNATURE, "", AUTO_NOTICE]
    rows = "".join(
        f'<tr><td style="padding:4px 16px 4px 0;color:#52525b">{escape(label)}</td>'
        f'<td style="padding:4px 0;font-weight:bold;text-align:right">{escape(value)}</td></tr>'
        for label, value in figures
    )
    html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#18181b;'
        'line-height:1.5">'
        f'<p style="margin:0 0 16px">{escape(GREETING)}</p>'
        f'<p style="margin:0 0 16px">{escape(intro)}</p>'
        f'<table style="border-collapse:collapse;margin:0 0 16px;font-size:14px">{rows}</table>'
        f'<p style="margin:0 0 16px">{escape(month_line)}</p>'
        f'<p style="margin:0 0 24px">{"<br>".join(escape(line) for line in SIGNATURE)}</p>'
        f'<p style="margin:0;font-size:12px;color:#71717a">{escape(AUTO_NOTICE)}</p>'
        "</div>"
    )
    return OutgoingMail(
        to=to,
        subject=f"Bilan vente / achat — {period}",
        text="\n".join(text),
        html=html,
        attachments=[MailAttachment(f"Bilan_Vente_Achat_{balance.month}.pdf", pdf)],
    )


def send_weekly_balance(db: Session, payload: dict[str, Any]) -> None:
    """Produit le PDF et l'envoie aux destinataires actuels ; lève en cas d'échec."""
    recipients = get_recipients(db)
    if not recipients:
        logger.info("Bilan hebdomadaire non envoyé : aucun destinataire configuré")
        return
    day = date.fromisoformat(str(payload["business_date"]))
    balance = reporting_service.weekly_balance(db, week_month(day))
    pdf = build_weekly_balance_pdf(balance, focus=day)
    send_mail(build_mail(day, balance, pdf, recipients))
    logger.info("Bilan hebdomadaire du %s envoyé à %d destinataire(s)", day, len(recipients))
