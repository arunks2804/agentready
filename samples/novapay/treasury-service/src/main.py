"""NovaPay Treasury Service — intraday liquidity and cash pooling."""
import uuid
import datetime
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="NovaPay Treasury Service", version="1.0.0")

_accounts: dict = {
    "acc-header": {"id": "acc-header", "name": "Pool Header", "balance_pence": 500_000_00, "currency": "GBP"},
    "acc-entity-a": {"id": "acc-entity-a", "name": "Entity A", "balance_pence": 120_000_00, "currency": "GBP"},
    "acc-entity-b": {"id": "acc-entity-b", "name": "Entity B", "balance_pence": -40_000_00, "currency": "GBP"},
}
_sweeps: dict = {}
_pools: dict = {
    "pool-gbp": {
        "id": "pool-gbp",
        "currency": "GBP",
        "header_account_id": "acc-header",
        "members": ["acc-entity-a", "acc-entity-b"],
        "net_balance_pence": 80_000_00,
        "last_consolidated": datetime.datetime.utcnow().isoformat(),
    }
}


class SweepRequest(BaseModel):
    source_account_id: str
    destination_account_id: str
    amount_pence: int
    currency: str = "GBP"
    memo: str | None = None


@app.get("/accounts/{account_id}/balance")
def get_balance(account_id: str):
    acc = _accounts.get(account_id)
    if not acc:
        raise HTTPException(404, "Account not found")
    return {**acc, "as_of": datetime.datetime.utcnow().isoformat(), "source": "cache"}


@app.post("/sweeps", status_code=201)
def create_sweep(req: SweepRequest):
    src = _accounts.get(req.source_account_id)
    dst = _accounts.get(req.destination_account_id)
    if not src:
        raise HTTPException(404, "Source account not found")
    if not dst:
        raise HTTPException(404, "Destination account not found")
    if src["balance_pence"] < req.amount_pence:
        raise HTTPException(422, "Insufficient balance")
    sweep_id = str(uuid.uuid4())
    src["balance_pence"] -= req.amount_pence
    dst["balance_pence"] += req.amount_pence
    sweep = {
        "id": sweep_id,
        "status": "executed",
        "source_account_id": req.source_account_id,
        "destination_account_id": req.destination_account_id,
        "amount_pence": req.amount_pence,
        "currency": req.currency,
        "memo": req.memo,
        "executed_at": datetime.datetime.utcnow().isoformat(),
    }
    _sweeps[sweep_id] = sweep
    return sweep


@app.get("/sweeps/{sweep_id}")
def get_sweep(sweep_id: str):
    s = _sweeps.get(sweep_id)
    if not s:
        raise HTTPException(404, "Sweep not found")
    return s


@app.get("/pools/{pool_id}")
def get_pool(pool_id: str):
    p = _pools.get(pool_id)
    if not p:
        raise HTTPException(404, "Pool not found")
    members = []
    for acc_id in p["members"]:
        acc = _accounts.get(acc_id, {})
        members.append({"account_id": acc_id, "balance_pence": acc.get("balance_pence", 0)})
    net = sum(m["balance_pence"] for m in members)
    return {**p, "members_detail": members, "net_balance_pence": net}


@app.post("/pools/{pool_id}/consolidate")
def consolidate_pool(pool_id: str):
    p = _pools.get(pool_id)
    if not p:
        raise HTTPException(404, "Pool not found")
    p["last_consolidated"] = datetime.datetime.utcnow().isoformat()
    return {"pool_id": pool_id, "consolidated_at": p["last_consolidated"], "status": "ok"}
