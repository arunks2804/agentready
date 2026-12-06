"""Tests for the FX service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)


def test_get_rate():
    r = client.get("/rates/GBP/USD")
    assert r.status_code == 200
    data = r.json()
    assert data["mid_rate"] > 0
    assert "rate_age_ms" in data


def test_unsupported_pair():
    r = client.get("/rates/GBP/XYZ")
    assert r.status_code == 404


def test_same_currency():
    r = client.get("/rates/GBP/GBP")
    assert r.status_code == 200
    assert r.json()["mid_rate"] == 1.0


def test_create_conversion():
    r = client.post("/conversions", json={
        "source_currency": "GBP",
        "target_currency": "USD",
        "source_amount_pence": 10000,
    })
    assert r.status_code == 201
    assert r.json()["status"] == "executed"
    assert r.json()["target_amount_pence"] > 0


def test_idempotent_conversion():
    payload = {
        "source_currency": "GBP",
        "target_currency": "EUR",
        "source_amount_pence": 5000,
        "idempotency_key": "idem-key-001",
    }
    r1 = client.post("/conversions", json=payload)
    r2 = client.post("/conversions", json=payload)
    assert r1.json()["id"] == r2.json()["id"]


def test_get_conversion():
    r = client.post("/conversions", json={"source_currency": "USD", "target_currency": "GBP", "source_amount_pence": 20000})
    cid = r.json()["id"]
    r2 = client.get(f"/conversions/{cid}")
    assert r2.status_code == 200
    assert r2.json()["id"] == cid
