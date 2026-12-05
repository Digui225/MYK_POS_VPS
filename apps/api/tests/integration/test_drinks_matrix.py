"""Matrice hebdomadaire des boissons : suivi à l'unité lu dans le journal du stock."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.models.catalog import Category, Product
from caisse.models.stock import ProductComponent, StockArticle


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    login = client.post("/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"})
    return {"Authorization": f"Bearer {login.json()['access_token']}", "X-Device-Id": "pos-terminal-01"}


def test_drinks_matrix_follows_each_drink_by_the_unit(client: TestClient, db_session: Session) -> None:
    admin = _headers(client, "654321")
    caisse = _headers(client, "123456")

    canette = StockArticle(
        name="Canette Test", category="BOISSON", unit="canette", out_mode="RECIPE",
        quantity=Decimal("24"), avg_cost_xof=Decimal("400"),
    )
    viande = StockArticle(
        name="Boeuf Test", category="PROTEINE", unit="kg", out_mode="RECIPE",
        quantity=Decimal("5"), avg_cost_xof=Decimal("4000"),
    )
    db_session.add_all([canette, viande])
    db_session.flush()
    cat = Category(name="Sucreries Test", kind="DRINK", sort_order=1)
    db_session.add(cat)
    db_session.flush()
    soda = Product(category_id=cat.id, name="Canette Test", short_name="CAN", price_xof=1000, vat_rate=Decimal("0"))
    db_session.add(soda)
    db_session.flush()
    db_session.add(ProductComponent(product_id=soda.id, article_id=canette.id, quantity=Decimal("1")))
    db_session.commit()

    b_date = "2026-10-28"
    assert client.post(
        "/api/v1/cash-sessions",
        headers={**caisse, "Idempotency-Key": "drinks-sess"},
        json={"cash_register_id": "reg-01", "opening_float_xof": 0, "business_date": b_date},
    ).status_code == 201
    order_id = client.post("/api/v1/orders", headers=caisse, json={"table_id": "tbl-01", "guests_count": 1}).json()["id"]
    client.post(f"/api/v1/orders/{order_id}/items", headers=caisse, json={"product_id": soda.id, "quantity": 3})
    pay = client.post(
        f"/api/v1/orders/{order_id}/payments",
        headers={**caisse, "Idempotency-Key": "drinks-pay"},
        json={"method": "CASH", "amount_xof": 3000, "tendered_xof": 3000},
    )
    assert pay.status_code == 201, pay.text

    res = client.get(f"/api/v1/production/weekly-drinks-matrix?date_from={b_date}&date_to={b_date}", headers=admin)
    assert res.status_code == 200, res.text
    data = res.json()
    names = [r["article_name"] for r in data["rows"]]
    assert "Canette Test" in names and "Boeuf Test" not in names

    row = next(r for r in data["rows"] if r["article_id"] == canette.id)
    [day] = row["days"]
    assert day["opening_quantity"] == 24
    assert day["sold_units"] == 3 and day["stock_sold_quantity"] == 3
    assert day["closing_quantity"] == 21 == row["current_stock_qty"]
    assert day["revenue_xof"] == 3000 and row["selling_price_xof"] == 1000
    assert row["consumed_cost_xof"] == 1200 and row["gross_margin_xof"] == 1800
    assert data["total_sold_units"] == 3 and data["total_revenue_xof"] == 3000

    # la caissière n'y a pas accès (réservé au responsable et au patron)
    denied = client.get(f"/api/v1/production/weekly-drinks-matrix?date_from={b_date}&date_to={b_date}", headers=caisse)
    assert denied.status_code == 403
