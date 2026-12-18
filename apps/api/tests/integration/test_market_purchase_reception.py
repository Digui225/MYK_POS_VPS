"""Réception des bons d'achat marché (D9) : la validation ne touche pas le stock, seules les
quantités réellement reçues y entrent ; une erreur constatée plus tard se corrige par un
mouvement d'achat signé et tracé, et le stock de départ d'une semaine se corrige à côté.
D13 : le stock entre au jour de la réception (le bon se prépare souvent la veille du marché)."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.core.errors import ValidationError
from caisse.models.audit import AuditLog
from caisse.models.production import MarketPurchaseList
from caisse.models.stock import StockArticle, StockMovement
from caisse.services import production_service
from caisse.services.production_service import get_weekly_matrix, redate_market_reception
from tests.integration.market_helpers import receive_all_lines

BON_DATE = "2026-10-30"


def _headers(client: TestClient, pin: str) -> dict[str, str]:
    token = client.post(
        "/api/v1/auth/login", json={"pin": pin, "device_id": "pos-terminal-01"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}", "X-Device-Id": "pos-terminal-01"}


def _protein(db: Session, name: str, qty: int, cost: int) -> str:
    art = StockArticle(
        name=name, category="PROTEINE", unit="pièce", out_mode="RECIPE",
        quantity=Decimal(0), avg_cost_xof=Decimal(cost), is_active=True,
    )
    db.add(art)
    db.commit()
    return str(art.id)


def _count(client: TestClient, resp: dict[str, str], key: str, day: str, aid: str, qty: int) -> None:
    res = client.post(
        "/api/v1/stock/counts",
        headers={**resp, "Idempotency-Key": key},
        json={"business_date": day, "lines": [{"article_id": aid, "counted_quantity": qty}]},
    )
    assert res.status_code == 201, res.text


def _bon(client: TestClient, headers: dict[str, str], lines: list[tuple[str, int, int]]) -> dict:  # type: ignore[type-arg]
    res = client.post(
        "/api/v1/production/market-purchases",
        headers=headers,
        json={
            "business_date": BON_DATE,
            "items": [
                {"article_id": aid, "quantity": q, "unit_price_xof": p} for aid, q, p in lines
            ],
        },
    )
    assert res.status_code == 201, res.text
    return res.json()  # type: ignore[no-any-return]


def _stock(db: Session, aid: str) -> Decimal:
    db.expire_all()
    art = db.get(StockArticle, aid)
    assert art is not None
    return Decimal(art.quantity)


def _receive_on(monkeypatch: pytest.MonkeyPatch, day: str) -> None:
    """Fixe le jour de la réception (sinon : la journée de la caisse ouverte, ou aujourd'hui)."""
    monkeypatch.setattr(production_service, "_reception_day", lambda _db: date.fromisoformat(day))


def test_reception_puis_correction_des_quantites_recues(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _receive_on(monkeypatch, BON_DATE)
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    brochet = _protein(db_session, "Brochet", 0, 800)
    sosso = _protein(db_session, "Sosso", 0, 1540)
    _count(client, resp, "c-b", "2026-10-26", brochet, 6)
    _count(client, resp, "c-s", "2026-10-26", sosso, 6)

    bon = _bon(client, caissier, [(brochet, 24, 800), (sosso, 7, 1540)])
    items = {i["article_id"]: i["id"] for i in bon["items"]}
    url = f"/api/v1/production/market-purchases/{bon['id']}"

    # Réception refusée avant validation
    assert client.post(f"{url}/receive", headers=resp, json={}).status_code == 422

    # Validation : argent remis, le stock ne bouge pas
    validated = client.post(f"{url}/complete", headers=resp)
    assert validated.status_code == 200, validated.text
    assert validated.json()["status"] == "VALIDATED"
    assert _stock(db_session, brochet) == 6
    assert _stock(db_session, sosso) == 6

    # Caissier non autorisé à réceptionner
    assert client.post(f"{url}/receive", headers=caissier, json={}).status_code == 403

    # Réception du brochet seul : 26 reçus (24 prévus) ; la Sosso, absente, reste en attente
    rec = client.post(
        f"{url}/receive",
        headers=resp,
        json={"lines": [{"item_id": items[brochet], "received_quantity": 26}]},
    )
    assert rec.status_code == 200, rec.text
    body = rec.json()
    assert body["status"] == "VALIDATED"
    received = {i["article_id"]: i["received_quantity"] for i in body["items"]}
    assert received == {brochet: 26.0, sosso: None}
    assert _stock(db_session, sosso) == 6

    # Puis la Sosso : toutes les lignes reçues, le bon est réceptionné
    rec = client.post(
        f"{url}/receive",
        headers=resp,
        json={"lines": [{"item_id": items[sosso], "received_quantity": 7}]},
    )
    body = rec.json()
    assert body["status"] == "COMPLETED"
    assert body["received_by_user_name"]
    assert all(i["received_by_user_name"] and i["stock_date"] == BON_DATE for i in body["items"])
    assert _stock(db_session, brochet) == 32
    assert _stock(db_session, sosso) == 13
    movement = (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == brochet, StockMovement.type == "PURCHASE_IN")
        .one()
    )
    assert movement.business_date == date(2026, 10, 30)  # jour de la réception
    assert movement.quantity == 26

    # Correction : la Sosso reçue était de 5, pas 7 ; motif obligatoire
    fix = {"lines": [{"item_id": items[sosso], "received_quantity": 5}]}
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 422
    fix["reason"] = "Recompte au retour du marché"  # type: ignore[assignment]
    res = client.post(f"{url}/receive", headers=resp, json=fix)
    assert res.status_code == 200, res.text
    assert {i["article_id"]: i["received_quantity"] for i in res.json()["items"]}[sosso] == 5.0
    assert _stock(db_session, sosso) == 11
    correction = (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == sosso, StockMovement.quantity < 0)
        .one()
    )
    assert correction.type == "PURCHASE_IN"
    assert correction.business_date == date(2026, 10, 30)
    assert "7 → 5" in (correction.reason or "")

    # Rejouer la même correction ne change rien (valeurs cibles)
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 200
    assert _stock(db_session, sosso) == 11
    assert (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == sosso, StockMovement.type == "PURCHASE_IN")
        .count()
        == 2
    )

    # Matrice de la semaine : 6 stk + 5 ach pour la Sosso, 6 + 26 pour le brochet
    matrix = get_weekly_matrix(db_session, date(2026, 10, 27), date(2026, 11, 2))
    rows = {r.article_id: r for r in matrix.rows}
    assert (rows[sosso].opening_stock_qty, rows[sosso].weekly_purchased_qty) == (6.0, 5.0)
    assert rows[sosso].total_available_qty == 11.0
    assert (rows[brochet].opening_stock_qty, rows[brochet].weekly_purchased_qty) == (6.0, 26.0)


def test_correction_du_stock_initial(client: TestClient, db_session: Session) -> None:
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    loss = _protein(db_session, "Loss", 0, 556)
    _count(client, resp, "c-l", "2026-10-26", loss, 4)

    body = {
        "article_id": loss,
        "business_date": "2026-10-27",
        "quantity": 6,
        "reason": "Comptage du lundi matin",
    }
    assert (
        client.post("/api/v1/production/opening-stock-corrections", headers=caissier, json=body)
        .status_code
        == 403
    )
    res = client.post("/api/v1/production/opening-stock-corrections", headers=resp, json=body)
    assert res.status_code == 200, res.text
    out = res.json()
    assert (out["previous_quantity"], out["quantity"], out["delta_quantity"]) == (4.0, 6.0, 2.0)
    assert out["current_stock_quantity"] == 6.0

    matrix = get_weekly_matrix(db_session, date(2026, 10, 27), date(2026, 11, 2))
    row = next(r for r in matrix.rows if r.article_id == loss)
    assert row.opening_stock_qty == 6.0
    assert row.closing_stock_qty == row.current_stock_qty == 6.0

    # Valeur cible : rejouer ne crée pas de nouveau mouvement
    again = client.post("/api/v1/production/opening-stock-corrections", headers=resp, json=body)
    assert again.json()["delta_quantity"] == 0.0
    assert (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == loss, StockMovement.type == "OPENING")
        .count()
        == 2
    )


def test_le_stock_entre_au_jour_de_la_reception_et_se_recale(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bon préparé le vendredi 30/10, marché et réception le lundi 02/11 : les achats comptent
    dans la semaine du lundi, corrections comprises."""
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    brochet = _protein(db_session, "Brochet", 0, 800)
    _count(client, resp, "c-b", "2026-10-26", brochet, 3)

    bon = _bon(client, caissier, [(brochet, 25, 800)])
    item = bon["items"][0]["id"]
    url = f"/api/v1/production/market-purchases/{bon['id']}"
    assert client.post(f"{url}/complete", headers=resp).status_code == 200

    _receive_on(monkeypatch, "2026-11-02")
    rec = receive_all_lines(client, resp, bon["id"])
    assert rec.status_code == 200, rec.text
    assert (rec.json()["business_date"], rec.json()["stock_date"]) == (BON_DATE, "2026-11-02")

    # Correction faite plus tard : datée comme la réception, pas comme le jour de la correction
    _receive_on(monkeypatch, "2026-11-04")
    fix = {"lines": [{"item_id": item, "received_quantity": 24}], "reason": "Un brochet abîmé"}
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 200
    dates = {
        m.business_date
        for m in db_session.query(StockMovement).filter(
            StockMovement.article_id == brochet, StockMovement.type == "PURCHASE_IN"
        )
    }
    assert dates == {date(2026, 11, 2)}

    friday_week = get_weekly_matrix(db_session, date(2026, 10, 26), date(2026, 10, 30))
    monday_week = get_weekly_matrix(db_session, date(2026, 11, 2), date(2026, 11, 6))
    assert friday_week.total_weekly_purchases_xof == 0
    assert monday_week.total_weekly_purchases_xof == 24 * 800
    row = next(r for r in monday_week.rows if r.article_id == brochet)
    assert (row.opening_stock_qty, row.weekly_purchased_qty) == (3.0, 24.0)


def test_recalage_d_un_bon_recu_a_la_date_du_bon(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bon réceptionné avant D13 (stock entré à la date du bon, vendredi) : le recalage déplace
    ses achats au lundi par un retrait et une entrée tracés ; stock et coût moyen inchangés."""
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    brochet = _protein(db_session, "Brochet", 0, 800)
    _count(client, resp, "c-b", "2026-10-26", brochet, 3)
    bon = _bon(client, caissier, [(brochet, 25, 1000)])
    url = f"/api/v1/production/market-purchases/{bon['id']}"
    assert client.post(f"{url}/complete", headers=resp).status_code == 200
    _receive_on(monkeypatch, BON_DATE)
    assert receive_all_lines(client, resp, bon["id"]).status_code == 200

    db_session.expire_all()
    before = db_session.get(StockArticle, brochet)
    assert before is not None
    stock_before, cost_before = before.quantity, before.avg_cost_xof

    with pytest.raises(ValidationError):
        redate_market_reception(db_session, bon["id"], date(2026, 11, 2), user_id="usr-admin-01", reason="")
    moves = redate_market_reception(
        db_session, bon["id"], date(2026, 11, 2), user_id="usr-admin-01", reason="Marché fait le lundi"
    )
    assert moves == [{"article": "Brochet", "quantity": "25"}]
    # Rejouer ne refait rien
    assert redate_market_reception(
        db_session, bon["id"], date(2026, 11, 2), user_id="usr-admin-01", reason="Marché fait le lundi"
    ) == []

    db_session.expire_all()
    after = db_session.get(StockArticle, brochet)
    assert after is not None
    assert (after.quantity, after.avg_cost_xof) == (stock_before, cost_before)
    purchase = db_session.get(MarketPurchaseList, bon["id"])
    assert purchase is not None and purchase.stock_date == date(2026, 11, 2)
    signed = sorted(
        (m.business_date, m.quantity)
        for m in db_session.query(StockMovement).filter(
            StockMovement.article_id == brochet, StockMovement.type == "PURCHASE_IN"
        )
    )
    assert signed == [(date(2026, 10, 30), -25), (date(2026, 10, 30), 25), (date(2026, 11, 2), 25)]
    assert db_session.query(AuditLog).filter(AuditLog.action == "market_purchase.reception_redated").count() == 1

    friday_week = get_weekly_matrix(db_session, date(2026, 10, 26), date(2026, 10, 30))
    monday_week = get_weekly_matrix(db_session, date(2026, 11, 2), date(2026, 11, 6))
    assert friday_week.total_weekly_purchases_xof == 0
    assert monday_week.total_weekly_purchases_xof == 25 * 1000


def test_reception_ligne_par_ligne_sur_deux_jours_puis_cloture(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D25 : le brochet arrive le lundi, la sosso le mardi, le loss n'est jamais trouvé. Chaque
    achat compte au jour de son arrivée ; la clôture termine le bon sans toucher au stock."""
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    brochet = _protein(db_session, "Brochet", 0, 800)
    sosso = _protein(db_session, "Sosso", 0, 1540)
    loss = _protein(db_session, "Loss", 0, 556)
    for key, aid in (("c-b", brochet), ("c-s", sosso), ("c-l", loss)):
        _count(client, resp, key, "2026-10-26", aid, 2)
    bon = _bon(client, caissier, [(brochet, 20, 800), (sosso, 6, 1540), (loss, 4, 556)])
    items = {i["article_id"]: i["id"] for i in bon["items"]}
    url = f"/api/v1/production/market-purchases/{bon['id']}"
    assert client.post(f"{url}/complete", headers=resp).status_code == 200

    def line(aid: str, qty: float) -> dict[str, object]:
        return {"item_id": items[aid], "received_quantity": qty}

    _receive_on(monkeypatch, "2026-11-02")
    body = client.post(f"{url}/receive", headers=resp, json={"lines": [line(brochet, 20)]}).json()
    assert body["status"] == "VALIDATED"
    assert body["stock_date"] == "2026-11-02"
    lines = {i["article_id"]: i for i in body["items"]}
    assert (lines[brochet]["stock_date"], lines[sosso]["stock_date"]) == ("2026-11-02", None)

    # Rejouer la même ligne ne refait rien
    client.post(f"{url}/receive", headers=resp, json={"lines": [line(brochet, 20)]})
    assert _stock(db_session, brochet) == 22

    _receive_on(monkeypatch, "2026-11-03")
    body = client.post(f"{url}/receive", headers=resp, json={"lines": [line(sosso, 6)]}).json()
    assert body["status"] == "VALIDATED"
    assert _stock(db_session, sosso) == 8

    # Corriger une ligne reçue (motif obligatoire), même si le bon attend encore une ligne
    fix: dict[str, object] = {"lines": [line(brochet, 19)]}
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 422
    fix["reason"] = "Un brochet abîmé"
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 200
    assert _stock(db_session, brochet) == 21

    # Clôture : le loss, jamais trouvé, passe à 0 sans mouvement ; le bon est réceptionné
    _receive_on(monkeypatch, "2026-11-04")
    body = client.post(f"{url}/receive", headers=resp, json={"close": True}).json()
    assert body["status"] == "COMPLETED"
    lines = {i["article_id"]: i for i in body["items"]}
    assert (lines[loss]["received_quantity"], lines[loss]["stock_date"]) == (0.0, "2026-11-04")
    assert _stock(db_session, loss) == 2

    by_day = sorted(
        (m.business_date, m.article_id == brochet, m.quantity)
        for m in db_session.query(StockMovement).filter(StockMovement.type == "PURCHASE_IN")
    )
    assert by_day == [
        (date(2026, 11, 2), True, -1),  # correction datée du jour de réception du brochet
        (date(2026, 11, 2), True, 20),
        (date(2026, 11, 3), False, 6),
    ]
    week = get_weekly_matrix(db_session, date(2026, 11, 2), date(2026, 11, 6))
    rows = {r.article_id: r for r in week.rows}
    assert rows[brochet].weekly_purchased_qty == 19.0
    assert rows[sosso].weekly_purchased_qty == 6.0
    assert rows[loss].weekly_purchased_qty == 0.0

    # Un bon clôturé se recale ligne par ligne vers un même jour
    moves = redate_market_reception(
        db_session, bon["id"], date(2026, 11, 3), user_id="usr-admin-01", reason="Tout reçu mardi"
    )
    assert moves == [{"article": "Brochet", "quantity": "19"}]


def test_sosso_achete_au_kg_recu_en_pieces(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D27 : le Sosso s'achète au kg mais se compte et se vend à la pièce. Le bon est en kg
    (prix au kg) ; à la réception on saisit les pièces et les kg reçus : le stock entre en
    pièces, au coût réel d'une pièce (kg reçus × prix au kg ÷ pièces)."""
    _receive_on(monkeypatch, BON_DATE)
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    brochet = _protein(db_session, "Brochet", 0, 800)
    sosso = _protein(db_session, "Sosso", 0, 1540)

    # L'unité d'achat se règle sur la fiche article (vide : comme le stock)
    res = client.patch(f"/api/v1/stock/articles/{sosso}", headers=resp, json={"purchase_unit": " kg "})
    assert res.status_code == 200, res.text
    assert (res.json()["unit"], res.json()["purchase_unit"]) == ("pièce", "kg")

    bon = _bon(client, caissier, [(brochet, 10, 800), (sosso, 5, 1500)])
    lines = {i["article_id"]: i for i in bon["items"]}
    assert (lines[sosso]["purchase_unit"], lines[sosso]["unit"]) == ("kg", "pièce")
    assert lines[sosso]["total_price_xof"] == 7500  # 5 kg × 1 500
    assert lines[brochet]["purchase_unit"] is None
    items = {aid: line["id"] for aid, line in lines.items()}
    url = f"/api/v1/production/market-purchases/{bon['id']}"
    assert client.post(f"{url}/complete", headers=resp).status_code == 200

    # Réception : 6 pièces pour 5,4 kg ; le brochet sans kg, comme avant
    body = client.post(
        f"{url}/receive",
        headers=resp,
        json={
            "lines": [
                {"item_id": items[sosso], "received_quantity": 6, "received_purchase_quantity": 5.4},
                {"item_id": items[brochet], "received_quantity": 10},
            ]
        },
    ).json()
    got = {i["article_id"]: i for i in body["items"]}
    assert (got[sosso]["received_quantity"], got[sosso]["received_purchase_quantity"]) == (6.0, 5.4)
    assert got[brochet]["received_purchase_quantity"] is None
    assert _stock(db_session, sosso) == 6
    entry = (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == sosso, StockMovement.type == "PURCHASE_IN")
        .one()
    )
    assert entry.quantity == 6
    assert entry.unit_cost_xof == Decimal("1350.00")  # 5,4 × 1 500 ÷ 6
    db_session.expire_all()
    assert db_session.get(StockArticle, sosso).avg_cost_xof == Decimal("1350.00")  # type: ignore[union-attr]

    # Correction des kg seuls (motif) : la ligne change, le stock ne bouge pas
    fix = {
        "lines": [{"item_id": items[sosso], "received_quantity": 6, "received_purchase_quantity": 6}],
        "reason": "Pesée refaite",
    }
    res = client.post(f"{url}/receive", headers=resp, json=fix)
    assert res.status_code == 200, res.text
    assert {i["article_id"]: i for i in res.json()["items"]}[sosso]["received_purchase_quantity"] == 6.0
    assert _stock(db_session, sosso) == 6

    # Correction des pièces : une de plus, au coût par pièce recalculé (6 kg × 1 500 ÷ 7)
    fix = {"lines": [{"item_id": items[sosso], "received_quantity": 7}], "reason": "Recompte"}
    assert client.post(f"{url}/receive", headers=resp, json=fix).status_code == 200
    assert _stock(db_session, sosso) == 7
    extra = (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == sosso, StockMovement.type == "PURCHASE_IN")
        .order_by(StockMovement.created_at.desc())
        .first()
    )
    assert extra is not None and extra.quantity == 1
    assert extra.unit_cost_xof == Decimal("1285.71")
    assert "6 → 7" in (extra.reason or "")

    # La matrice compte les achats en pièces
    matrix = get_weekly_matrix(db_session, date(2026, 10, 27), date(2026, 11, 2))
    assert {r.article_id: r for r in matrix.rows}[sosso].weekly_purchased_qty == 7.0

    # Retirer l'unité d'achat (vide) : les prochains bons repassent en pièces
    res = client.patch(f"/api/v1/stock/articles/{sosso}", headers=resp, json={"purchase_unit": ""})
    assert res.json()["purchase_unit"] is None
    again = _bon(client, caissier, [(sosso, 4, 1540)])
    assert again["items"][0]["purchase_unit"] is None


def test_sosso_au_kg_recu_sans_poids_prend_les_kg_commandes(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D27 : sans kg saisis, les kg commandés font le coût ; une ligne non trouvée vaut 0 kg."""
    _receive_on(monkeypatch, BON_DATE)
    caissier = _headers(client, "123456")
    resp = _headers(client, "654321")
    sosso = _protein(db_session, "Sosso", 0, 1540)
    loss = _protein(db_session, "Loss", 0, 556)
    for aid in (sosso, loss):
        client.patch(f"/api/v1/stock/articles/{aid}", headers=resp, json={"purchase_unit": "kg"})
    bon = _bon(client, caissier, [(sosso, 4, 1500), (loss, 2, 2000)])
    items = {i["article_id"]: i["id"] for i in bon["items"]}
    url = f"/api/v1/production/market-purchases/{bon['id']}"
    assert client.post(f"{url}/complete", headers=resp).status_code == 200

    body = client.post(
        f"{url}/receive",
        headers=resp,
        json={"lines": [{"item_id": items[sosso], "received_quantity": 5}], "close": True},
    ).json()
    assert body["status"] == "COMPLETED"
    got = {i["article_id"]: i for i in body["items"]}
    assert got[sosso]["received_purchase_quantity"] == 4.0
    assert (got[loss]["received_quantity"], got[loss]["received_purchase_quantity"]) == (0.0, 0.0)
    entry = (
        db_session.query(StockMovement)
        .filter(StockMovement.article_id == sosso, StockMovement.type == "PURCHASE_IN")
        .one()
    )
    assert entry.unit_cost_xof == Decimal("1200.00")  # 4 × 1 500 ÷ 5
