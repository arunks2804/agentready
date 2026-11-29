"""NovaPay Identity Service — authentication and KYC."""
import datetime
import os
import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="NovaPay Identity Service", version="2.0.0")

JWT_SECRET = os.getenv("JWT_SECRET")           # required — not documented in README
KYC_WEBHOOK_URL = os.getenv("NOVAPAY_KYC_WEBHOOK_URL", "")

_users: dict = {}
_tokens: dict = {}
_kyc: dict = {}


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class KYCRequest(BaseModel):
    document_type: str   # "passport" | "driving_licence" | "national_id"
    document_number: str


@app.post("/auth/login")
def login(req: LoginRequest):
    # In production this checks a real user store
    if not req.username or not req.password:
        raise HTTPException(401, "Invalid credentials")
    token = str(uuid.uuid4())
    refresh = str(uuid.uuid4())
    _tokens[token] = {"user": req.username, "refresh": refresh,
                      "expires_at": (datetime.datetime.utcnow() + datetime.timedelta(hours=1)).isoformat()}
    return {"access_token": token, "refresh_token": refresh, "token_type": "bearer", "expires_in": 3600}


@app.post("/auth/refresh")
def refresh(req: RefreshRequest):
    entry = next((v for v in _tokens.values() if v["refresh"] == req.refresh_token), None)
    if not entry:
        raise HTTPException(401, "Invalid refresh token")
    new_token = str(uuid.uuid4())
    _tokens[new_token] = {**entry, "refresh": str(uuid.uuid4())}
    return {"access_token": new_token, "token_type": "bearer", "expires_in": 3600}


@app.get("/users/{user_id}/kyc")
def get_kyc(user_id: str):
    status = _kyc.get(user_id, "not_started")
    return {"user_id": user_id, "status": status}


@app.post("/users/{user_id}/kyc/verify")
def verify_kyc(user_id: str, req: KYCRequest):
    # GAP_3: README says status moves to "pending" but code sets "in_review"
    _kyc[user_id] = "in_review"
    return {"user_id": user_id, "status": "in_review", "message": "Verification submitted"}
