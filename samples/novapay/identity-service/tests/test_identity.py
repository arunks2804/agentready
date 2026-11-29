"""Basic tests for the identity service."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)


def test_login():
    r = client.post("/auth/login", json={"username": "alice", "password": "secret"})
    assert r.status_code == 200
    assert "access_token" in r.json()


def test_login_empty_credentials():
    r = client.post("/auth/login", json={"username": "", "password": ""})
    assert r.status_code == 401


def test_kyc_not_started():
    r = client.get("/users/user_123/kyc")
    assert r.status_code == 200
    assert r.json()["status"] == "not_started"


def test_kyc_verify_sets_status():
    r = client.post("/users/user_456/kyc/verify",
                    json={"document_type": "passport", "document_number": "P12345678"})
    assert r.status_code == 200
    r2 = client.get("/users/user_456/kyc")
    assert r2.json()["status"] == "in_review"
