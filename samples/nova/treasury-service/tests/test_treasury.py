"""Tests for the treasury service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)


def test_get_balance():
    r = client.get("/accounts/acc-header/balance")
    assert r.status_code == 200
    assert "balance_pence" in r.json()


def test_account_not_found():
    r = client.get("/accounts/does-not-exist/balance")
    assert r.status_code == 404


def test_create_sweep():
    r = client.post("/sweeps", json={
        "source_account_id": "acc-header",
        "destination_account_id": "acc-entity-a",
        "amount_pence": 10000,
        "currency": "GBP",
        "memo": "daily sweep",
    })
    assert r.status_code == 201
    assert r.json()["status"] == "executed"


def test_insufficient_balance():
    r = client.post("/sweeps", json={
        "source_account_id": "acc-entity-b",
        "destination_account_id": "acc-header",
        "amount_pence": 999_999_999,
    })
    assert r.status_code == 422


def test_get_pool():
    r = client.get("/pools/pool-gbp")
    assert r.status_code == 200
    assert "members_detail" in r.json()


def test_consolidate_pool():
    r = client.post("/pools/pool-gbp/consolidate")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
