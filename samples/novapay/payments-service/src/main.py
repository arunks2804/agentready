"""NovaPay Payments Service — payment initiation, status, and refunds."""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Literal
import uuid, datetime

app = FastAPI(title="NovaPay Payments Service", version="1.3.0")

_payments: dict = {}


class PaymentRequest(BaseModel):
    amount_pence: int
    currency: str = "GBP"
    source_account: str
    destination_account: str
    reference: str
    idempotency_key: str | None = None


class RefundRequest(BaseModel):
    reason: str
    amount_pence: int | None = None  # None = full refund


@app.post("/payments", status_code=201)
def create_payment(req: PaymentRequest):
    if req.idempotency_key and req.idempotency_key in _payments:
        return _payments[req.idempotency_key]
    payment_id = str(uuid.uuid4())
    record = {
        "id": payment_id,
        "status": "pending",
        "amount_pence": req.amount_pence,
        "currency": req.currency,
        "source_account": req.source_account,
        "destination_account": req.destination_account,
        "reference": req.reference,
        "created_at": datetime.datetime.utcnow().isoformat(),
        "refunded": False,
    }
    _payments[payment_id] = record
    if req.idempotency_key:
        _payments[req.idempotency_key] = record
    return record


@app.get("/payments/{payment_id}")
def get_payment(payment_id: str):
    p = _payments.get(payment_id)
    if not p:
        raise HTTPException(404, "Payment not found")
    return p


@app.post("/payments/{payment_id}/refund")
def refund_payment(payment_id: str, req: RefundRequest):
    p = _payments.get(payment_id)
    if not p:
        raise HTTPException(404, "Payment not found")
    if p["refunded"]:
        raise HTTPException(409, "Payment already refunded")
    amount = req.amount_pence or p["amount_pence"]
    if amount > p["amount_pence"]:
        raise HTTPException(422, "Refund amount exceeds original payment")
    p["refunded"] = True
    p["refund_amount_pence"] = amount
    p["refund_reason"] = req.reason
    p["refunded_at"] = datetime.datetime.utcnow().isoformat()
    return p
