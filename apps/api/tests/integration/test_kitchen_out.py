"""Sortie cuisine et consommation par jour (D28) : l'économe saisit ce qu'il donne à la
cuisine (tomates, huile, riz…) ; le rapport donne la quantité par jour et la moyenne."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.core.security import hash_pin
from caisse.models.user import User


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}", "X-Device-Id": "pos-terminal-01"}


def _econome(db_session: Session) -> None:
    db_session.add(
        User(full_name="Économe Test", pin_hash=hash_pin("112233"), role="ECONOME", is_active=True)
    )
    db_session.commit()


def _article(client: TestClient, h: dict[str, str], name: str, unit: str, tracked: bool) -> str:
    res = client.post(
        "/api/v1/stock/articles",
        headers=h,
        json={
            "name": name,
            "category": "EPICERIE",
            "unit": unit,
            "out_mode": "INVENTORY",
            "track_consumption": tracked,
        },
    )
    assert res.status_code == 201, res.text
    assert res.json()["track_consumption"] is tracked
    return str(res.json()["id"])


def _receive(client: TestClient, h: dict[str, str], key: str, article_id: str, qty: float, cost: int) -> None:
    res = client.post(
        "/api/v1/stock/receipts",
        headers={**h, "Idempotency-Key": key},
        json={
            "business_date": "2026-11-30",
            "lines": [{"article_id": article_id, "quantity": qty, "unit_cost_xof": cost}],
        },
    )
    assert res.status_code == 201, res.text


def _out(client: TestClient, h: dict[str, str], key: str, day: str, lines: list[tuple[str, float]]):
    return client.post(
        "/api/v1/stock/kitchen-outs",
        headers={**h, "Idempotency-Key": key},
        json={
            "business_date": day,
            "lines": [{"article_id": a, "quantity": q} for a, q in lines],
        },
    )


def test_sortie_cuisine_et_consommation_par_jour(client: TestClient, db_session: Session) -> None:
    _econome(db_session)
    resp = _headers(client, "654321")
    eco = _headers(client, "112233")
    caissier = _headers(client, "123456")

    tomate = _article(client, resp, "Tomate", "kg", True)
    riz = _article(client, resp, "Riz", "kg", True)
    sel = _article(client, resp, "Sel", "sachet", False)
    huile = _article(client, resp, "Huile", "litre", True)
    _receive(client, resp, "rec-tomate", tomate, 20, 500)
    _receive(client, resp, "rec-riz", riz, 50, 600)
    _receive(client, resp, "rec-sel", sel, 10, 100)

    # le caissier ne fait pas de sortie cuisine
    assert _out(client, caissier, "out-caissier", "2026-12-01", [(tomate, 1)]).status_code == 403

    first = _out(client, eco, "out-1", "2026-12-01", [(tomate, 3), (riz, 10)])
    assert first.status_code == 201, first.text
    assert {m["type"] for m in first.json()["movements"]} == {"KITCHEN_OUT"}
    # rejeu : même réponse, pas de second mouvement
    replay = _out(client, eco, "out-1", "2026-12-01", [(tomate, 3), (riz, 10)])
    assert replay.status_code == 200
    assert replay.headers.get("Idempotent-Replay") == "true"
    # deuxième sortie le même jour : elle s'ajoute
    assert _out(client, eco, "out-2", "2026-12-01", [(tomate, 1)]).status_code == 201
    assert _out(client, eco, "out-3", "2026-12-02", [(tomate, 2.5), (sel, 1)]).status_code == 201

    stock = client.get(f"/api/v1/stock/articles/{tomate}", headers=resp).json()
    assert stock["quantity"] == 13.5

    res = client.get(
        "/api/v1/stock/consumption",
        headers=eco,
        params={"date_from": "2026-12-01", "date_to": "2026-12-07"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["days_count"] == 2
    assert body["dates"] == ["2026-12-01", "2026-12-02"]
    by_name = {a["name"]: a for a in body["articles"]}
    # suivis d'abord (par nom), puis l'article sorti sans être suivi
    assert [a["name"] for a in body["articles"]] == ["Huile", "Riz", "Tomate", "Sel"]
    assert by_name["Tomate"]["days"] == [
        {"business_date": "2026-12-01", "quantity": 4.0, "value_xof": 2000},
        {"business_date": "2026-12-02", "quantity": 2.5, "value_xof": 1250},
    ]
    assert by_name["Tomate"]["total_quantity"] == 6.5
    assert by_name["Tomate"]["average_per_day"] == 3.25
    assert by_name["Tomate"]["stock_quantity"] == 13.5
    # le riz n'est sorti qu'un jour sur deux : la moyenne divise par les jours de sortie
    assert by_name["Riz"]["total_quantity"] == 10.0
    assert by_name["Riz"]["average_per_day"] == 5.0
    assert by_name["Huile"]["days"] == [] and by_name["Huile"]["average_per_day"] == 0.0
    assert by_name["Sel"]["track_consumption"] is False
    assert body["total_xof"] == 2000 + 1250 + 6000 + 100

    # le caissier ne voit pas le rapport
    assert client.get("/api/v1/stock/consumption", headers=caissier).status_code == 403

    # journal et rapport de stock : la sortie cuisine est une consommation hors vente
    moves = client.get(
        "/api/v1/stock/movements", headers=resp, params={"type": "KITCHEN_OUT"}
    ).json()["items"]
    assert len(moves) == 5
    report = client.get(
        "/api/v1/reports/stock",
        headers=resp,
        params={"date_from": "2026-12-01", "date_to": "2026-12-07"},
    ).json()
    row = next(a for a in report["articles"] if a["name"] == "Tomate")
    assert row["kitchen_out_quantity"] == 6.5
    assert row["consumption_quantity"] == 6.5
    assert row["consumption_xof"] == 3250


def test_suivi_conso_se_coche_et_se_decoche(client: TestClient, db_session: Session) -> None:
    resp = _headers(client, "654321")
    oignon = _article(client, resp, "Oignon", "kg", False)

    on = client.patch(f"/api/v1/stock/articles/{oignon}", headers=resp, json={"track_consumption": True})
    assert on.status_code == 200 and on.json()["track_consumption"] is True
    # null n'efface pas le choix
    same = client.patch(f"/api/v1/stock/articles/{oignon}", headers=resp, json={"track_consumption": None})
    assert same.json()["track_consumption"] is True
    names = [a["name"] for a in client.get("/api/v1/stock/consumption", headers=resp).json()["articles"]]
    assert "Oignon" in names

    client.patch(f"/api/v1/stock/articles/{oignon}", headers=resp, json={"track_consumption": False})
    names = [a["name"] for a in client.get("/api/v1/stock/consumption", headers=resp).json()["articles"]]
    assert "Oignon" not in names

    bad = client.get(
        "/api/v1/stock/consumption",
        headers=resp,
        params={"date_from": "2026-12-07", "date_to": "2026-12-01"},
    )
    assert bad.status_code == 422
