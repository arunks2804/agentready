"""Basic tests for the fraud scoring service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)

BASE = {"payment_id": "pay_001", "amount_pence": 5000, "account_age_days": 90, "payments_last_hour": 1}


def test_low_risk_allowed():
    r = client.post("/score", json=BASE)
    assert r.status_code == 200
    assert r.json()["decision"] == "allow"
    assert r.json()["risk_score"] < 70


def test_high_value_raises_risk():
    r = client.post("/score", json={**BASE, "amount_pence": 200000})
    assert r.json()["risk_score"] >= 40


def test_new_account_raises_risk():
    r = client.post("/score", json={**BASE, "account_age_days": 5})
    assert r.json()["risk_score"] >= 30


def test_velocity_raises_risk():
    r = client.post("/score", json={**BASE, "payments_last_hour": 10})
    assert r.json()["risk_score"] >= 30


def test_block_decision():
    # all three risk factors = 100 risk score
    r = client.post("/score", json={"payment_id": "pay_x", "amount_pence": 200000,
                                     "account_age_days": 5, "payments_last_hour": 10})
    assert r.json()["decision"] == "block"


def test_get_rules():
    r = client.get("/rules")
    assert r.status_code == 200
    assert len(r.json()) == 3
