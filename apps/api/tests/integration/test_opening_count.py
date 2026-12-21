"""Inventaire de départ : on repart d'un stock compté, sans écart d'inventaire, et le prix
saisi devient le coût moyen (stocks saisis « en dur » au démarrage)."""

from fastapi.testclient import TestClient


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}", "X-Device-Id": "pos-terminal-01"}


def _article(client: TestClient, h: dict[str, str], name: str) -> str:
    res = client.post(
        "/api/v1/stock/articles",
        headers=h,
        json={"name": name, "category": "ENERGIE", "unit": "bouteille", "out_mode": "INVENTORY"},
    )
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def _count(client: TestClient, h: dict[str, str], key: str, body: dict):
    return client.post("/api/v1/stock/counts", headers={**h, "Idempotency-Key": key}, json=body)


def test_inventaire_de_depart_sans_ecart_et_nouveau_cmp(client: TestClient) -> None:
    resp = _headers(client, "654321")
    gaz = _article(client, resp, "Gaz")
    javel = _article(client, resp, "Javel")
    res = client.post(
        "/api/v1/stock/receipts",
        headers={**resp, "Idempotency-Key": "rec-gaz"},
        json={
            "business_date": "2026-11-30",
            "lines": [
                {"article_id": gaz, "quantity": 12, "unit_cost_xof": 13667},
                {"article_id": javel, "quantity": 3, "unit_cost_xof": 1367},
            ],
        },
    )
    assert res.status_code == 201, res.text

    # un prix sans inventaire de départ est refusé
    bad = _count(
        client, resp, "bad", {"lines": [{"article_id": gaz, "counted_quantity": 2, "unit_cost_xof": 14000}]}
    )
    assert bad.status_code == 422

    res = _count(
        client,
        resp,
        "depart",
        {
            "business_date": "2026-12-02",
            "opening": True,
            "reason": "Inventaire de départ",
            "lines": [
                {"article_id": gaz, "counted_quantity": 2, "unit_cost_xof": 14500},
                {"article_id": javel, "counted_quantity": 5},
            ],
        },
    )
    assert res.status_code == 201, res.text
    by_id = {a["id"]: a for a in res.json()["articles"]}
    assert by_id[gaz]["quantity"] == 2 and by_id[gaz]["avg_cost_xof"] == 14500
    assert by_id[javel]["quantity"] == 5 and by_id[javel]["avg_cost_xof"] == 1367

    moves = client.get("/api/v1/stock/movements", headers=resp, params={"type": "OPENING"}).json()["items"]
    assert sorted(m["quantity"] for m in moves) == [-10, 2]
    counts = client.get(
        "/api/v1/stock/movements", headers=resp, params={"type": "INVENTORY_COUNT"}
    ).json()["items"]
    assert counts == []

    # le rapport ne voit ni écart ni consommation : le comptage devient le stock de départ
    report = client.get(
        "/api/v1/reports/stock",
        headers=resp,
        params={"date_from": "2026-12-02", "date_to": "2026-12-02"},
    ).json()
    row = next(a for a in report["articles"] if a["name"] == "Gaz")
    assert row["opening_quantity"] == 2
    assert row["count_adjustment_quantity"] == 0
    assert row["consumption_quantity"] == 0

    # un inventaire normal ensuite porte bien l'écart
    res = _count(client, resp, "normal", {"lines": [{"article_id": gaz, "counted_quantity": 1}]})
    assert res.status_code == 201, res.text
    counts = client.get(
        "/api/v1/stock/movements", headers=resp, params={"type": "INVENTORY_COUNT"}
    ).json()["items"]
    assert [m["quantity"] for m in counts] == [-1]
