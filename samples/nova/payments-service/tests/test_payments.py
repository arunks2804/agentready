"""Basic tests for the payments service."""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)

BASE = {"amount_pence": 1000, "source_account": "acc_a", "destination_account": "acc_b", "reference": "REF-001"}


def test_create_payment():
    r = client.post("/payments", json=BASE)
    assert r.status_code == 201
    assert r.json()["status"] == "pending"


def test_get_payment():
    r = client.post("/payments", json=BASE)
    pid = r.json()["id"]
    r2 = client.get(f"/payments/{pid}")
    assert r2.status_code == 200
    assert r2.json()["id"] == pid


def test_payment_not_found():
    r = client.get("/payments/does-not-exist")
    assert r.status_code == 404


def test_full_refund():
    r = client.post("/payments", json=BASE)
    pid = r.json()["id"]
    r2 = client.post(f"/payments/{pid}/refund", json={"reason": "customer request"})
    assert r2.status_code == 200
    assert r2.json()["refunded"] is True


def test_double_refund_rejected():
    r = client.post("/payments", json=BASE)
    pid = r.json()["id"]
    client.post(f"/payments/{pid}/refund", json={"reason": "first"})
    r2 = client.post(f"/payments/{pid}/refund", json={"reason": "second"})
    assert r2.status_code == 409


def test_partial_refund():
    r = client.post("/payments", json={**BASE, "amount_pence": 5000})
    pid = r.json()["id"]
    r2 = client.post(f"/payments/{pid}/refund", json={"reason": "partial", "amount_pence": 2000})
    assert r2.status_code == 200
    assert r2.json()["refund_amount_pence"] == 2000
