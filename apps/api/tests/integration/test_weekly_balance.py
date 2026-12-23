"""Bilan hebdomadaire vente / achat (Gestion financière) : CA, achats des bons marché
réceptionnés, marge, versements bancaires, décaissements des bons validés."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.core.config import get_settings
from caisse.infrastructure.mail import OutgoingMail
from caisse.infrastructure.outbox.dispatcher import dispatch_pending_outbox_events
from caisse.models.finance import BankDeposit
from caisse.models.outbox import OutboxEvent
from caisse.models.production import MarketPurchaseItem, MarketPurchaseList
from caisse.models.stock import StockArticle
from caisse.models.user import User
from caisse.repositories import reports as reports_repo
from caisse.services import (
    daily_report_mail_service,
    stock_service,
    weekly_balance_mail_service,
)
from tests.integration.test_daily_report_mail import _sell_and_close, _set_recipients

URL = "/api/v1/reports/weekly-balance"


@pytest.fixture
def smtp_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.test.local")
    monkeypatch.setattr(settings, "SMTP_FROM", "rapports@caisse.osispos.com")


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}", "X-Device-Id": "pos-terminal-01"}


def _bon(
    db: Session, user_id: str, day: date, status: str, budget: int, envelope: bool = False
) -> MarketPurchaseList:
    bon = MarketPurchaseList(
        business_date=day,
        status=status,
        created_by_user_id=user_id,
        total_budget_xof=budget,
        include_condiments_envelope=envelope,
    )
    db.add(bon)
    db.flush()
    return bon


def _line(db: Session, bon: MarketPurchaseList, article: StockArticle, **kw: object) -> None:
    db.add(MarketPurchaseItem(purchase_list_id=bon.id, article_id=article.id, **kw))


@pytest.fixture
def decembre(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    user = db_session.query(User).first()
    assert user is not None
    uid = str(user.id)
    tomate = StockArticle(name="Tomate", category="EPICERIE", unit="kg", out_mode="INVENTORY")
    sosso = StockArticle(name="Sosso", category="EPICERIE", unit="pièce", out_mode="INVENTORY")
    db_session.add_all([tomate, sosso])
    db_session.flush()

    # bon du lundi 7/12 avec enveloppe condiments, réceptionné le 7 et le 8
    a = _bon(db_session, uid, date(2026, 12, 7), "COMPLETED", 100_000, envelope=True)
    _line(db_session, a, tomate, quantity=Decimal(10), unit_price_xof=1000, total_price_xof=10_000,
          received_quantity=Decimal(8), stock_date=date(2026, 12, 7))
    # Sosso acheté au kg (D27) : 4 kg reçus x 2 000 F, entrés en 10 pièces
    _line(db_session, a, sosso, quantity=Decimal(5), unit_price_xof=2000, total_price_xof=10_000,
          purchase_unit="kg", received_quantity=Decimal(10),
          received_purchase_quantity=Decimal(4), stock_date=date(2026, 12, 8))
    # bon du samedi 12/12 : hors semaine
    b = _bon(db_session, uid, date(2026, 12, 12), "VALIDATED", 50_000)
    _line(db_session, b, tomate, quantity=Decimal(2), unit_price_xof=500, total_price_xof=1000,
          received_quantity=Decimal(2), stock_date=date(2026, 12, 12))
    # pas encore validé, ou annulé : ne compte pas
    _bon(db_session, uid, date(2026, 12, 14), "DRAFT", 99_999)
    d = _bon(db_session, uid, date(2026, 12, 15), "CANCELLED", 77_777)
    _line(db_session, d, tomate, quantity=Decimal(1), unit_price_xof=9999, total_price_xof=9999,
          received_quantity=Decimal(1), stock_date=date(2026, 12, 15))

    for day, amount in ((date(2026, 12, 9), 300_000), (date(2026, 12, 16), 100_000),
                        (date(2026, 12, 1), 5_000)):
        db_session.add(BankDeposit(business_date=day, user_id=uid, amount_xof=amount,
                                   bank_name="SIB", slip_number=f"B-{day}"))
    db_session.commit()

    sales = [
        (date(2026, 12, 7), 3, 441_000),
        (date(2026, 12, 13), 1, 20_000),
        (date(2026, 12, 29), 2, 10_000),
    ]
    monkeypatch.setattr(
        reports_repo,
        "sales_by_day",
        lambda db, start, end: [s for s in sales if start <= s[0] <= end],
    )


def test_bilan_hebdo_du_mois(client: TestClient, decembre: None) -> None:
    resp = _headers(client, "654321")
    res = client.get(URL, headers=resp, params={"month": "2026-12"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["date_from"], body["date_to"]) == ("2026-12-07", "2027-01-03")
    weeks = body["weeks"]
    assert [w["index"] for w in weeks] == [1, 2, 3, 4]
    assert weeks[0] == {
        "index": 1,
        "date_from": "2026-12-07",
        "date_to": "2026-12-11",
        "revenue_xof": 441_000,
        # tomate 8 x 1 000 + sosso 4 kg x 2 000 + kit condiments 120 000
        "purchases_xof": 136_000,
        "margin_xof": 305_000,
        "bank_deposits_xof": 300_000,
        # budget 100 000 + enveloppe condiments 120 000
        "disbursements_xof": 220_000,
    }
    assert weeks[1]["bank_deposits_xof"] == 100_000 and weeks[1]["purchases_xof"] == 0
    assert weeks[3]["revenue_xof"] == 10_000
    assert body["total"] == {
        "revenue_xof": 451_000,
        "purchases_xof": 136_000,
        "margin_xof": 315_000,
        "bank_deposits_xof": 400_000,
        "disbursements_xof": 220_000,
    }
    assert body["weekend"] == {
        "revenue_xof": 20_000,
        "purchases_xof": 1_000,
        "margin_xof": 19_000,
        "bank_deposits_xof": 0,
        "disbursements_xof": 50_000,
    }


def test_bilan_hebdo_acces_et_mois(client: TestClient, decembre: None) -> None:
    caissier = _headers(client, "123456")
    assert client.get(URL, headers=caissier).status_code == 403
    resp = _headers(client, "654321")
    assert client.get(URL, headers=resp, params={"month": "2026-13"}).status_code == 422
    assert client.get(URL, headers=resp).status_code == 200


def test_bilan_hebdo_pdf(client: TestClient, decembre: None) -> None:
    resp = _headers(client, "654321")
    res = client.get(f"{URL}/pdf", headers=resp, params={"month": "2026-12", "focus": "2026-12-09"})
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/pdf"
    assert 'filename="Bilan_Vente_Achat_2026-12.pdf"' in res.headers["content-disposition"]
    assert res.content.startswith(b"%PDF")
    assert client.get(f"{URL}/pdf", headers=_headers(client, "123456")).status_code == 403


def test_cloture_du_vendredi_envoie_le_bilan(
    client: TestClient,
    db_session: Session,
    smtp_configured: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[OutgoingMail] = []
    monkeypatch.setattr(weekly_balance_mail_service, "send_mail", sent.append)
    monkeypatch.setattr(daily_report_mail_service, "send_mail", lambda mail: None)
    assert _set_recipients(client, ["patron@example.com"]).status_code == 200

    _sell_and_close(client, "2026-11-13")  # vendredi : 8 000 F encaissés

    events = (
        db_session.query(OutboxEvent)
        .filter(OutboxEvent.event_type == "WEEKLY_BALANCE_EMAIL")
        .all()
    )
    assert [e.payload for e in events] == [{"business_date": "2026-11-13", "trigger": "CLOSING"}]
    dispatch_pending_outbox_events(db_session)

    [mail] = sent
    assert mail.to == ["patron@example.com"]
    assert mail.subject == "Bilan vente / achat — semaine du 09/11 au 13/11/2026"
    assert "Chiffre d'affaires : 8 000 FCFA" in mail.text
    assert "Marge : 8 000 FCFA" in mail.text
    [pdf] = mail.attachments
    assert pdf.filename == "Bilan_Vente_Achat_2026-11.pdf"
    assert pdf.content.startswith(b"%PDF")


def test_envoi_manuel_du_bilan(
    client: TestClient, db_session: Session, smtp_configured: None
) -> None:
    resp = _headers(client, "654321")
    # pas de destinataire : 409
    assert client.post(f"{URL}/email", headers=resp).json()["code"] == "NO_REPORT_RECIPIENTS"
    assert _set_recipients(client, ["patron@example.com"]).status_code == 200
    res = client.post(f"{URL}/email", headers=resp, params={"business_date": "2026-12-11"})
    assert res.status_code == 200, res.text
    assert res.json() == {
        "business_date": "2026-12-11",
        "recipients": ["patron@example.com"],
        "queued": True,
    }
    db_session.expire_all()
    assert (
        db_session.query(OutboxEvent)
        .filter(OutboxEvent.event_type == "WEEKLY_BALANCE_EMAIL")
        .count()
        == 1
    )


def test_evolution_sur_6_mois(
    client: TestClient, decembre: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stock_service, "business_day", lambda db: date(2026, 12, 16))
    resp = _headers(client, "654321")
    # Vu de février : la période part de septembre, mais rien n'existe avant le 7 décembre et
    # les semaines à venir ne sont pas rendues.
    res = client.get(f"{URL}/trend", headers=resp, params={"month": "2027-02"})
    assert res.status_code == 200, res.text
    weeks = res.json()["weeks"]
    assert [w["date_from"] for w in weeks] == ["2026-12-07", "2026-12-14"]
    mois = client.get(URL, headers=resp, params={"month": "2026-12"}).json()
    assert weeks == mois["weeks"][:2]
    assert client.get(f"{URL}/trend", headers=_headers(client, "123456")).status_code == 403
