"""Facture globale de clôture (D23) : à la fermeture de la caisse, une seule FNE pour les ventes
restées sans FNE individuelle (CA − FNE déjà certifiées), jamais deux fois la même vente."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.core.errors import FneNotConfiguredError
from caisse.domain.enums import FneDocumentType, FneStatus
from caisse.infrastructure.fne import MockFneProvider
from caisse.models.fne import FneDocument
from caisse.services import fne_service

PRICE_POULET = 7000
PRICE_JUS = 1500


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    login = client.post("/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"})
    return {"Authorization": f"Bearer {login.json()['access_token']}", "X-Device-Id": "pos-terminal-01"}


def _day(client: TestClient, key: str) -> dict:
    """Session du jour : 3 ventes, dont une seule certifiée à l'encaissement."""
    admin = _headers(client, "654321")
    cat = client.post("/api/v1/catalog/categories", headers=admin, json={"name": "Carte", "kind": "FOOD"}).json()["id"]
    poulet = client.post(
        "/api/v1/catalog/products",
        headers=admin,
        json={"category_id": cat, "name": "Poulet Braisé", "short_name": "POULET", "price_xof": PRICE_POULET, "vat_rate": 18},
    ).json()["id"]
    jus = client.post(
        "/api/v1/catalog/products",
        headers=admin,
        json={"category_id": cat, "name": "Jus Bissap", "short_name": "BISSAP", "price_xof": PRICE_JUS, "vat_rate": 9},
    ).json()["id"]

    h = _headers(client, "123456")
    session_id = client.post(
        "/api/v1/cash-sessions",
        headers={**h, "Idempotency-Key": f"{key}-sess"},
        json={
            "cash_register_id": "reg-01",
            "opening_float_xof": 0,
            "business_date": datetime.now(UTC).date().isoformat(),
        },
    ).json()["id"]

    def sale(n: int, items: list[tuple[str, int]], method: str, amount: int, fne: bool) -> str:
        order_id = client.post("/api/v1/orders", headers=h, json={"table_id": "tbl-01", "guests_count": 1}).json()["id"]
        for product_id, qty in items:
            client.post(f"/api/v1/orders/{order_id}/items", headers=h, json={"product_id": product_id, "quantity": qty})
        pay = client.post(
            f"/api/v1/orders/{order_id}/payments",
            headers={**h, "Idempotency-Key": f"{key}-pay-{n}"},
            json={"method": method, "amount_xof": amount, "tendered_xof": amount, "request_fne": fne},
        )
        assert pay.status_code == 201, pay.text
        return order_id

    certified = sale(1, [(poulet, 1)], "CASH", PRICE_POULET, True)
    cash = sale(2, [(poulet, 2), (jus, 1)], "CASH", 2 * PRICE_POULET + PRICE_JUS, False)
    momo = sale(3, [(poulet, 1), (jus, 2)], "MOBILE_MONEY", PRICE_POULET + 2 * PRICE_JUS, False)
    return {"h": h, "admin": admin, "session_id": session_id, "certified": certified, "rest": [cash, momo]}


def _close(client: TestClient, day: dict, key: str) -> None:
    res = client.post(
        f"/api/v1/cash-sessions/{day['session_id']}/close",
        headers={**day["h"], "Idempotency-Key": f"{key}-close"},
        json={"counted_breakdown": {}},
    )
    assert res.status_code == 200, res.text


def _globals(db: Session) -> list[FneDocument]:
    db.expire_all()
    return db.query(FneDocument).filter(FneDocument.type == FneDocumentType.GLOBAL).all()


def test_closing_certifies_only_what_is_left(client: TestClient, db_session: Session) -> None:
    day = _day(client, "glob")
    rest_ttc = (2 * PRICE_POULET + PRICE_JUS) + (PRICE_POULET + 2 * PRICE_JUS)  # 24 000
    _close(client, day, "glob")

    [doc] = _globals(db_session)
    assert doc.status == FneStatus.QUEUED  # la clôture n'attend pas la DGI
    assert sorted(doc.payload["order_ids"]) == sorted(day["rest"])
    assert day["certified"] not in doc.payload["order_ids"]
    assert doc.payload["total_ttc_xof"] == rest_ttc

    # articles identiques regroupés, chacun avec son taux de TVA
    items = {i["description"]: i for i in doc.payload["request"]["items"]}
    assert items["Poulet Braisé"]["quantity"] == 3 and items["Poulet Braisé"]["taxes"] == ["TVA"]
    assert items["Jus Bissap"]["quantity"] == 3 and items["Jus Bissap"]["taxes"] == ["TVAB"]
    assert doc.payload["request"]["paymentMethod"] == "cash"  # 15 500 espèces > 10 000 Mobile Money
    assert doc.payload["request"]["template"] == "B2C"

    # le worker l'envoie
    provider = MockFneProvider()
    sent = fne_service.retry_next_due(db_session, provider)
    assert sent is not None and sent.id == doc.id
    assert sent.status == FneStatus.CERTIFIED and sent.external_number
    assert sent.fne_amount_ttc_xof == rest_ttc

    # CA = FNE individuelles + facture globale
    summary = client.get("/api/v1/fne/daily-summary", headers=day["admin"]).json()
    assert summary["certified_ttc_xof"] == PRICE_POULET
    assert summary["global_certified_ttc_xof"] == rest_ttc
    assert summary["certified_ttc_xof"] + summary["global_certified_ttc_xof"] == summary["gross_ttc_xof"]
    [g] = summary["global_documents"]
    assert g["status"] == "CERTIFIED" and g["orders_count"] == 2 and g["external_number"] == sent.external_number

    # une vente incluse ne peut plus recevoir de FNE individuelle
    again = client.post(f"/api/v1/orders/{day['rest'][0]}/fne", headers=day["h"], json={"template": "B2C"})
    assert again.status_code == 409
    assert again.json()["code"] == "FNE_ORDER_IN_GLOBAL"

    listed = client.get("/api/v1/fne/documents", headers=day["admin"]).json()
    rows = listed["items"] if isinstance(listed, dict) else listed
    assert any(r["type"] == "GLOBAL" and r["internal_reference"] == "Globale clôture · 2 ventes" for r in rows)


def test_no_global_invoice_in_manual_mode(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = _day(client, "manual")
    monkeypatch.setattr("caisse.core.deps.get_fne_provider", lambda: None)
    _close(client, day, "manual")
    assert _globals(db_session) == []


def test_a_broken_global_invoice_never_blocks_the_closing(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = _day(client, "broken")

    def not_configured(db: Session) -> None:
        raise FneNotConfiguredError()

    with monkeypatch.context() as m:
        m.setattr(fne_service, "_issuer", not_configured)
        _close(client, day, "broken")

    [doc] = _globals(db_session)
    assert doc.status == FneStatus.FAILED and "FNE_NOT_CONFIGURED" in (doc.last_error or "")
    assert sorted(doc.payload["order_ids"]) == sorted(day["rest"])

    # « Relancer » reconstruit la facture une fois la FNE paramétrée
    res = client.post(f"/api/v1/fne/documents/{doc.id}/retry", headers=day["admin"])
    assert res.status_code in (200, 201), res.text
    db_session.expire_all()
    assert db_session.get(FneDocument, doc.id).status == FneStatus.CERTIFIED


def test_a_refused_ticket_fne_goes_into_the_global_invoice(client: TestClient, db_session: Session) -> None:
    day = _day(client, "refused")
    ticket = db_session.query(FneDocument).filter(FneDocument.order_id == day["certified"]).one()
    ticket.status = FneStatus.FAILED
    db_session.commit()

    _close(client, day, "refused")
    [doc] = _globals(db_session)
    assert day["certified"] in doc.payload["order_ids"]

    # l'ancienne FNE refusée ne peut plus être relancée : la vente est dans la globale
    res = client.post(f"/api/v1/fne/documents/{ticket.id}/retry", headers=day["admin"])
    assert res.status_code == 409
    assert res.json()["meta"]["reason"] == "in_global"
