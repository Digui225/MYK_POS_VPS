"""Bons cuisine sur l'imprimante du terminal du serveur (Ciontek Z100C).

- un terminal d'impression relié au navigateur d'un serveur reçoit les bons envoyés depuis
  ce navigateur, et le comptoir ne les imprime pas ;
- il ne prend jamais les tickets, tiroirs et rapports du comptoir ;
- terminal éteint ou sans papier au moment de l'envoi : le bon part directement au comptoir ;
- bon resté en file plus de 20 s, ou impression en échec : le comptoir prend le relais.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from caisse.models.print_job import PrintJob
from tests.integration.test_salle_dispatch import TEL, _dispatch, _kitchen_jobs, _open_note, salle  # noqa: F401

READY = {"printer": {"online": True, "paper": "ok", "model": "Z100C", "width": 32}}


@pytest.fixture
def admin(client: TestClient) -> dict[str, str]:
    res = client.post("/api/v1/auth/login", json={"pin": "999999", "device_id": "poste-admin"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _terminal(client: TestClient, admin: dict[str, str], name: str, device_id: str | None = None) -> dict[str, str]:
    res = client.post("/api/v1/printing/terminals", headers=admin, json={"name": name, "device_id": device_id})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['token']}", "id": res.json()["terminal"]["id"]}


def _poll(client: TestClient, terminal: dict[str, str], body: dict[str, Any] = READY) -> dict[str, Any] | None:
    res = client.post(
        "/api/v1/print-agent/poll", headers={"Authorization": terminal["Authorization"]}, json=body
    )
    assert res.status_code == 200, res.text
    return res.json()["job"]


def _result(client: TestClient, terminal: dict[str, str], job_id: str, printed: bool, error: str | None = None):
    return client.post(
        f"/api/v1/print-agent/jobs/{job_id}/result",
        headers={"Authorization": terminal["Authorization"]},
        json={"printed": printed, "error": error},
    )


FOUFOU = "foufou"


def _send(client: TestClient, salle: dict[str, Any], key: str, target: str | None = None) -> str:  # noqa: F811
    note = _open_note(client, salle["koffi"], table_id="tbl-01", allow_multiple=True)
    res = _dispatch(client, salle["koffi"], note["id"], key, [{"product_id": salle[FOUFOU], "quantity": 1}])
    assert res.status_code == 200, res.text
    if target is not None:
        # où le bon part, pour le message affiché au serveur
        assert res.json()["kitchen_ticket_target"] == target
    return str(note["id"])


def test_ticket_prints_on_the_waiter_terminal_only(
    client: TestClient, db_session: Session, salle: dict[str, Any], admin: dict[str, str]  # noqa: F811
) -> None:
    comptoir = _terminal(client, admin, "Comptoir")
    z100c = _terminal(client, admin, "Z100C Koffi", device_id=TEL)
    _poll(client, z100c)  # le terminal s'est signalé, imprimante prête

    order_id = _send(client, salle, "envoi-z100c-1", target="TERMINAL")
    [job] = _kitchen_jobs(db_session, order_id)
    assert job.target_terminal_id == z100c["id"]

    assert _poll(client, comptoir) is None  # le comptoir ne l'imprime pas
    taken = _poll(client, z100c)
    assert taken is not None and taken["id"] == job.id
    assert "CUISINE" in taken["content"]
    assert _result(client, z100c, job.id, printed=True).status_code == 204

    db_session.expire_all()
    assert db_session.get(PrintJob, job.id).status == "DONE"  # type: ignore[union-attr]
    assert _poll(client, comptoir) is None


def test_waiter_terminal_never_takes_counter_jobs(
    client: TestClient, db_session: Session, salle: dict[str, Any], admin: dict[str, str]  # noqa: F811
) -> None:
    z100c = _terminal(client, admin, "Z100C Koffi", device_id=TEL)
    _poll(client, z100c)
    # envoyé depuis la caisse : pas de terminal relié, bon au comptoir
    note = _open_note(client, salle["caisse"], table_id="tbl-02")
    res = _dispatch(client, salle["caisse"], note["id"], "envoi-caisse-1", [{"product_id": salle[FOUFOU], "quantity": 1}])
    assert res.status_code == 200, res.text
    assert res.json()["kitchen_ticket_target"] == "COUNTER"
    [job] = _kitchen_jobs(db_session, note["id"])
    assert job.target_terminal_id is None
    assert _poll(client, z100c) is None

    # l'état « agent en ligne » de la caisse ne vient que du comptoir
    status = client.get("/api/v1/printing/status", headers=admin).json()
    assert status["agent_online"] is False


@pytest.mark.parametrize(
    "report",
    [
        None,  # terminal jamais signalé (éteint)
        {"printer": {"online": True, "paper": "empty", "width": 32}},
        {"printer": {"online": False, "paper": "ok", "width": 32}},
    ],
)
def test_terminal_not_ready_sends_the_ticket_to_the_counter(
    client: TestClient,
    db_session: Session,
    salle: dict[str, Any],  # noqa: F811
    admin: dict[str, str],
    report: dict[str, Any] | None,
) -> None:
    comptoir = _terminal(client, admin, "Comptoir")
    z100c = _terminal(client, admin, "Z100C Koffi", device_id=TEL)
    if report is not None:
        _poll(client, z100c, report)

    order_id = _send(client, salle, "envoi-z100c-pas-pret", target="COUNTER_FALLBACK")
    [job] = _kitchen_jobs(db_session, order_id)
    assert job.target_terminal_id is None
    taken = _poll(client, comptoir)
    assert taken is not None and taken["id"] == job.id


def test_counter_takes_over_a_ticket_left_in_queue(
    client: TestClient, db_session: Session, salle: dict[str, Any], admin: dict[str, str]  # noqa: F811
) -> None:
    comptoir = _terminal(client, admin, "Comptoir")
    z100c = _terminal(client, admin, "Z100C Koffi", device_id=TEL)
    _poll(client, z100c)
    order_id = _send(client, salle, "envoi-z100c-relais")
    [job] = _kitchen_jobs(db_session, order_id)

    assert _poll(client, comptoir) is None  # 0 s : réservé au terminal du serveur
    job.created_at = datetime.now(timezone.utc) - timedelta(seconds=21)
    db_session.commit()

    taken = _poll(client, comptoir)
    assert taken is not None and taken["id"] == job.id
    assert _poll(client, z100c) is None  # pris par le comptoir : jamais deux bons


def test_failed_print_on_the_terminal_goes_to_the_counter(
    client: TestClient, db_session: Session, salle: dict[str, Any], admin: dict[str, str]  # noqa: F811
) -> None:
    comptoir = _terminal(client, admin, "Comptoir")
    z100c = _terminal(client, admin, "Z100C Koffi", device_id=TEL)
    _poll(client, z100c)
    order_id = _send(client, salle, "envoi-z100c-echec")
    [job] = _kitchen_jobs(db_session, order_id)

    assert _poll(client, z100c) is not None
    assert _result(client, z100c, job.id, printed=False, error="Plus de papier").status_code == 204

    db_session.expire_all()
    relayed = db_session.get(PrintJob, job.id)
    assert relayed is not None
    assert relayed.status == "QUEUED" and relayed.target_terminal_id is None
    assert relayed.error_message == "Plus de papier"

    taken = _poll(client, comptoir)
    assert taken is not None and taken["id"] == job.id
    assert _result(client, comptoir, job.id, printed=True).status_code == 204


def test_link_and_unlink_a_terminal(client: TestClient, admin: dict[str, str]) -> None:
    z100c = _terminal(client, admin, "Z100C")
    other = _terminal(client, admin, "Z100C bis", device_id="salle-aaaa1111")

    res = client.put(f"/api/v1/printing/terminals/{z100c['id']}/device", headers=admin, json={"device_id": "salle-bbbb2222"})
    assert res.status_code == 200, res.text
    assert res.json()["device_id"] == "salle-bbbb2222"

    taken = client.put(
        f"/api/v1/printing/terminals/{z100c['id']}/device", headers=admin, json={"device_id": "salle-aaaa1111"}
    )
    assert taken.status_code == 409
    assert taken.json()["code"] == "PRINT_TERMINAL_DEVICE_TAKEN"

    freed = client.put(f"/api/v1/printing/terminals/{other['id']}/device", headers=admin, json={"device_id": None})
    assert freed.status_code == 200 and freed.json()["device_id"] is None


def test_revoking_a_terminal_frees_its_device(client: TestClient, admin: dict[str, str]) -> None:
    old = _terminal(client, admin, "Z100C ancien", device_id="salle-cccc3333")
    res = client.post(f"/api/v1/printing/terminals/{old['id']}/revoke", headers=admin)
    assert res.status_code == 200, res.text
    assert res.json()["device_id"] is None

    new = client.post(
        "/api/v1/printing/terminals", headers=admin, json={"name": "Z100C nouveau", "device_id": "salle-cccc3333"}
    )
    assert new.status_code == 201, new.text
