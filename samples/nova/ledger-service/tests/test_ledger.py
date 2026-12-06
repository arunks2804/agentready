"""Basic tests for the ledger service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)

BASE = {"debit_account": "acc_a", "credit_account": "acc_b", "amount_pence": 1000, "reference": "PAY-001"}


def test_create_entry():
    r = client.post("/entries", json=BASE)
    assert r.status_code == 201
    assert r.json()["amount_pence"] == 1000


def test_balance_updated():
    client.post("/entries", json={**BASE, "reference": "PAY-002"})
    r = client.get("/accounts/acc_b/balance")
    assert r.status_code == 200
    assert r.json()["balance_pence"] > 0


def test_account_not_found():
    r = client.get("/accounts/nonexistent/balance")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "ACCOUNT_NOT_FOUND"


def test_idempotency():
    client.post("/entries", json={**BASE, "idempotency_key": "key-001", "reference": "PAY-003"})
    r2 = client.post("/entries", json={**BASE, "idempotency_key": "key-001", "reference": "PAY-003"})
    assert r2.status_code == 409


def test_invalid_amount():
    r = client.post("/entries", json={**BASE, "amount_pence": -100, "reference": "PAY-bad"})
    assert r.status_code == 422
