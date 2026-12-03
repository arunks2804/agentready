# settlement-service

Handles end-of-day payment settlement, net position calculation, and reconciliation for NovaPay. Settles batches of payments against partner banks and internal ledgers.

## Owner
Team: team-settlements  
Contact: settlements-eng@novapay.io

## Stack
- Python 3.11
- FastAPI
- PostgreSQL (via SQLAlchemy)
- Kafka (settlement events)

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8003
```

## Environment variables

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka broker addresses |
| `SETTLEMENT_CUTOFF_UTC` | Daily cut-off time (default 17:00) |

## API

See `openapi.yaml` for the full contract.

Key endpoints:
- `POST /batches` — open a new settlement batch
- `POST /batches/{id}/submit` — submit batch for settlement
- `GET /batches/{id}` — get batch status
- `GET /positions/{date}` — net positions for a settlement date

## Settlement flow

1. Payments are grouped into a batch by currency and counterparty.
2. Batch is submitted before the daily cut-off.
3. Settlement runs multilateral netting to reduce gross flows.
4. Confirmed positions are posted to the ledger.

<!-- GAP: Retry behaviour when a batch submission fails mid-flight is not documented. -->
<!-- GAP: What happens to in-flight batches when cut-off is missed? -->

## Testing

```bash
python -m pytest tests/
```
