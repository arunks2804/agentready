"""Fraud risk scoring service."""
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI()

# TODO: document scoring algorithm
RULES = [
    {"id": "r1", "name": "high_value", "threshold": 100000},
    {"id": "r2", "name": "new_account", "days": 30},
    {"id": "r3", "name": "velocity", "max_per_hour": 5},
]


class ScoreRequest(BaseModel):
    payment_id: str
    amount_pence: int
    account_age_days: int
    payments_last_hour: int


@app.post("/score")
def score(req: ScoreRequest):
    # undocumented scoring logic
    risk = 0
    if req.amount_pence > 100000:
        risk += 40
    if req.account_age_days < 30:
        risk += 30
    if req.payments_last_hour > 5:
        risk += 30
    return {"payment_id": req.payment_id, "risk_score": risk, "decision": "block" if risk >= 70 else "allow"}


@app.get("/rules")
def get_rules():
    return RULES
