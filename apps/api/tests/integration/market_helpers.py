"""Aide aux tests des bons d'achat marché."""

from typing import Any

from fastapi.testclient import TestClient

URL = "/api/v1/production/market-purchases"


def receive_all_lines(client: TestClient, headers: dict[str, str], purchase_id: str) -> Any:
    """Réceptionne toutes les lignes d'un bon validé aux quantités prévues (D25 : une ligne
    absente de la demande reste en attente)."""
    bon = client.get(f"{URL}/{purchase_id}", headers=headers).json()
    lines = [{"item_id": i["id"], "received_quantity": i["quantity"]} for i in bon["items"]]
    return client.post(f"{URL}/{purchase_id}/receive", headers=headers, json={"lines": lines})
