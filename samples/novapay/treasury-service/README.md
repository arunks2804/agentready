# treasury-service

Manages NovaPay's intraday liquidity, cash pooling across entities, and funding positions. Provides real-time visibility of cash balances and automates sweep instructions to minimise idle balances.

## Owner
Team: team-treasury  
Contact: treasury-eng@novapay.io

## Stack
- Python 3.11
- FastAPI
- PostgreSQL
- Redis (intraday position cache)

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8004
```

## Environment variables

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis connection (intraday cache) |
| `SWEEP_THRESHOLD_GBP` | Minimum balance before auto-sweep triggers |

## API

See `openapi.yaml` for the full contract.

Key endpoints:
- `GET /accounts/{id}/balance` — real-time cash balance
- `POST /sweeps` — instruct a cash sweep between accounts
- `GET /pools/{id}` — cash pool position and member balances
- `POST /pools/{id}/consolidate` — force notional pooling consolidation

## Cash pooling

NovaPay uses notional pooling — member balances are offset against each other without physical movement. The pool header account sees the net position.

<!-- GAP: Maximum single sweep amount is not documented. -->
<!-- GAP: Behaviour when a sweep instruction arrives after end-of-day cut-off is undefined. -->
<!-- GAP: Notional pool consolidation frequency and trigger conditions not specified. -->

## Testing

```bash
python -m pytest tests/
```
