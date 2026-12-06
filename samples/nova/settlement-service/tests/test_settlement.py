"""Tests for the settlement service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)

BATCH = {"currency": "GBP", "counterparty_id": "bank-hsbc", "settlement_date": "2026-12-04"}


def test_create_batch():
    r = client.post("/batches", json=BATCH)
    assert r.status_code == 201
    assert r.json()["status"] == "open"


def test_add_payment():
    r = client.post("/batches", json=BATCH)
    bid = r.json()["id"]
    r2 = client.post(f"/batches/{bid}/payments", json={"payment_id": "pay_001", "amount_pence": 5000})
    assert r2.status_code == 200
    assert r2.json()["net_amount_pence"] == 5000


def test_submit_batch():
    r = client.post("/batches", json=BATCH)
    bid = r.json()["id"]
    client.post(f"/batches/{bid}/payments", json={"payment_id": "pay_002", "amount_pence": 3000})
    r2 = client.post(f"/batches/{bid}/submit")
    assert r2.status_code == 200
    assert r2.json()["status"] == "submitted"


def test_double_submit_rejected():
    r = client.post("/batches", json=BATCH)
    bid = r.json()["id"]
    client.post(f"/batches/{bid}/submit")
    r2 = client.post(f"/batches/{bid}/submit")
    assert r2.status_code == 409


def test_positions():
    r = client.post("/batches", json={**BATCH, "settlement_date": "2026-12-05"})
    bid = r.json()["id"]
    client.post(f"/batches/{bid}/payments", json={"payment_id": "pay_003", "amount_pence": 10000})
    client.post(f"/batches/{bid}/submit")
    r2 = client.get("/positions/2026-12-05")
    assert r2.status_code == 200
    assert len(r2.json()) > 0
