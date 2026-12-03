"""NovaPay Settlement Service — batch settlement and net position calculation."""
import uuid
import datetime
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="NovaPay Settlement Service", version="2.1.0")

_batches: dict = {}


class BatchRequest(BaseModel):
    currency: str
    counterparty_id: str
    settlement_date: str


class PaymentEntry(BaseModel):
    payment_id: str
    amount_pence: int


@app.post("/batches", status_code=201)
def create_batch(req: BatchRequest):
    batch_id = str(uuid.uuid4())
    batch = {
        "id": batch_id,
        "status": "open",
        "currency": req.currency,
        "counterparty_id": req.counterparty_id,
        "settlement_date": req.settlement_date,
        "payments": [],
        "net_amount_pence": 0,
        "created_at": datetime.datetime.utcnow().isoformat(),
    }
    _batches[batch_id] = batch
    return batch


@app.get("/batches/{batch_id}")
def get_batch(batch_id: str):
    b = _batches.get(batch_id)
    if not b:
        raise HTTPException(404, "Batch not found")
    return b


@app.post("/batches/{batch_id}/payments")
def add_payment(batch_id: str, entry: PaymentEntry):
    b = _batches.get(batch_id)
    if not b:
        raise HTTPException(404, "Batch not found")
    if b["status"] != "open":
        raise HTTPException(409, "Batch already submitted")
    b["payments"].append({"payment_id": entry.payment_id, "amount_pence": entry.amount_pence})
    b["net_amount_pence"] = sum(p["amount_pence"] for p in b["payments"])
    return b


@app.post("/batches/{batch_id}/submit")
def submit_batch(batch_id: str):
    b = _batches.get(batch_id)
    if not b:
        raise HTTPException(404, "Batch not found")
    if b["status"] != "open":
        raise HTTPException(409, "Batch already submitted")
    b["status"] = "submitted"
    b["submitted_at"] = datetime.datetime.utcnow().isoformat()
    return b


@app.get("/positions/{date}")
def get_positions(date: str):
    positions = {}
    for b in _batches.values():
        if b["settlement_date"] == date and b["status"] == "submitted":
            key = (b["counterparty_id"], b["currency"])
            positions[str(key)] = positions.get(str(key), 0) + b["net_amount_pence"]
    return [{"counterparty_id": k, "net_amount_pence": v} for k, v in positions.items()]
