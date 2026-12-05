"""Facture globale de clôture (D23), retirée le 4 déc. 2026 : la clôture n'en émet plus.
Une facture globale déjà émise reste lisible, ne repart pas et bloque toujours une FNE
individuelle sur les ventes qu'elle couvre (jamais deux fois la même vente)."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.domain.enums import FneDocumentType, FneStatus
from caisse.models.fne import FneDocument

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


def _existing_global(db: Session, day: dict, status: FneStatus = FneStatus.CERTIFIED) -> FneDocument:
    """Facture globale émise avant le retrait (comme en prod)."""
    doc = FneDocument(
        type=FneDocumentType.GLOBAL,
        cash_session_id=day["session_id"],
        template="B2C",
        status=status,
        payload={"order_ids": day["rest"], "total_ttc_xof": 24000},
    )
    db.add(doc)
    db.commit()
    return doc


def test_closing_no_longer_issues_a_global_invoice(client: TestClient, db_session: Session) -> None:
    day = _day(client, "noglob")
    _close(client, day, "noglob")
    assert _globals(db_session) == []

    summary = client.get("/api/v1/fne/daily-summary", headers=day["admin"]).json()
    assert summary["certified_ttc_xof"] == PRICE_POULET
    assert "global_documents" not in summary and "global_certified_ttc_xof" not in summary

    # une vente restée sans FNE peut toujours en recevoir une individuelle
    res = client.post(f"/api/v1/orders/{day['rest'][0]}/fne", headers=day["h"], json={"template": "B2C"})
    assert res.status_code in (200, 201), res.text


def test_an_existing_global_invoice_still_locks_its_sales(client: TestClient, db_session: Session) -> None:
    day = _day(client, "oldglob")
    _existing_global(db_session, day)

    again = client.post(f"/api/v1/orders/{day['rest'][0]}/fne", headers=day["h"], json={"template": "B2C"})
    assert again.status_code == 409
    assert again.json()["code"] == "FNE_ORDER_IN_GLOBAL"

    listed = client.get("/api/v1/fne/documents", headers=day["admin"]).json()
    rows = listed["items"] if isinstance(listed, dict) else listed
    assert any(r["type"] == "GLOBAL" and r["internal_reference"] == "Globale clôture · 2 ventes" for r in rows)


def test_a_failed_global_invoice_is_never_sent_again(client: TestClient, db_session: Session) -> None:
    day = _day(client, "failglob")
    doc = _existing_global(db_session, day, FneStatus.FAILED)
    res = client.post(f"/api/v1/fne/documents/{doc.id}/retry", headers=day["admin"])
    assert res.status_code == 409
    assert res.json()["meta"]["reason"] == "global_removed"
