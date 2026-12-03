"""NovaPay FX Service — real-time rates and currency conversion."""
import uuid
import datetime
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="NovaPay FX Service", version="1.2.0")

# Simulated mid-market rates (against GBP)
_RATES: dict[tuple, float] = {
    ("GBP", "USD"): 1.2650,
    ("GBP", "EUR"): 1.1720,
    ("GBP", "SGD"): 1.6980,
    ("GBP", "AED"): 4.6450,
    ("USD", "GBP"): 0.7905,
    ("EUR", "GBP"): 0.8532,
    ("USD", "EUR"): 0.9270,
    ("EUR", "USD"): 1.0788,
}
_SPREAD_BPS = 10
_conversions: dict = {}


class ConversionRequest(BaseModel):
    source_currency: str
    target_currency: str
    source_amount_pence: int
    idempotency_key: str | None = None


def _mid_rate(base: str, quote: str) -> float | None:
    if base == quote:
        return 1.0
    return _RATES.get((base.upper(), quote.upper()))


@app.get("/rates/{base}/{quote}")
def get_rate(base: str, quote: str):
    mid = _mid_rate(base, quote)
    if mid is None:
        raise HTTPException(404, f"Currency pair {base}/{quote} not supported")
    spread = mid * (_SPREAD_BPS / 10_000)
    return {
        "base": base.upper(),
        "quote": quote.upper(),
        "mid_rate": mid,
        "bid_rate": round(mid - spread / 2, 6),
        "ask_rate": round(mid + spread / 2, 6),
        "rate_age_ms": 1200,  # simulated cache age
        "as_of": datetime.datetime.utcnow().isoformat(),
    }


@app.post("/conversions", status_code=201)
def create_conversion(req: ConversionRequest):
    if req.idempotency_key and req.idempotency_key in _conversions:
        return _conversions[req.idempotency_key]
    mid = _mid_rate(req.source_currency, req.target_currency)
    if mid is None:
        raise HTTPException(422, f"Currency pair {req.source_currency}/{req.target_currency} not supported")
    spread = mid * (_SPREAD_BPS / 10_000)
    executed_rate = round(mid - spread / 2, 6)  # client gets bid
    target_amount_pence = int(req.source_amount_pence * executed_rate)
    conv_id = str(uuid.uuid4())
    record = {
        "id": conv_id,
        "status": "executed",
        "source_currency": req.source_currency.upper(),
        "target_currency": req.target_currency.upper(),
        "source_amount_pence": req.source_amount_pence,
        "target_amount_pence": target_amount_pence,
        "executed_rate": executed_rate,
        "executed_at": datetime.datetime.utcnow().isoformat(),
    }
    _conversions[conv_id] = record
    if req.idempotency_key:
        _conversions[req.idempotency_key] = record
    return record


@app.get("/conversions/{conversion_id}")
def get_conversion(conversion_id: str):
    c = _conversions.get(conversion_id)
    if not c:
        raise HTTPException(404, "Conversion not found")
    return c
