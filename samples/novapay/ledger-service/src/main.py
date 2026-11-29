"""NovaPay Ledger Service — double-entry bookkeeping."""
import datetime
import uuid

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="NovaPay Ledger Service", version="1.0.0")

_entries: list = []
_balances: dict = {}  # account_id -> balance_pence


class EntryRequest(BaseModel):
    debit_account: str
    credit_account: str
    amount_pence: int
    currency: str = "GBP"
    reference: str
    idempotency_key: str | None = None


_seen_keys: set = set()


@app.post("/entries", status_code=201)
def create_entry(req: EntryRequest):
    if req.amount_pence <= 0:
        raise HTTPException(422, detail={"detail": "Amount must be positive", "code": "INVALID_AMOUNT"})
    if req.idempotency_key and req.idempotency_key in _seen_keys:
        raise HTTPException(409, detail={"detail": "Duplicate entry", "code": "DUPLICATE_ENTRY"})
    # GAP_4: README says CURRENCY_MISMATCH error exists but code never checks currency
    entry = {
        "id": str(uuid.uuid4()),
        "debit_account": req.debit_account,
        "credit_account": req.credit_account,
        "amount_pence": req.amount_pence,
        "currency": req.currency,
        "reference": req.reference,
        "created_at": datetime.datetime.utcnow().isoformat(),
    }
    _entries.append(entry)
    _balances[req.debit_account] = _balances.get(req.debit_account, 0) - req.amount_pence
    _balances[req.credit_account] = _balances.get(req.credit_account, 0) + req.amount_pence
    if req.idempotency_key:
        _seen_keys.add(req.idempotency_key)
    return entry


@app.get("/accounts/{account_id}/balance")
def get_balance(account_id: str):
    if account_id not in _balances:
        raise HTTPException(404, detail={"detail": "Account not found", "code": "ACCOUNT_NOT_FOUND"})
    return {
        "account_id": account_id,
        "balance_pence": _balances[account_id],
        "currency": "GBP",
        "as_of": datetime.datetime.utcnow().isoformat(),
    }


@app.get("/entries")
def list_entries(account_id: str | None = None, from_date: str | None = None, to_date: str | None = None):
    result = _entries
    if account_id:
        result = [e for e in result if e["debit_account"] == account_id or e["credit_account"] == account_id]
    return result
