# fraud-service

Risk scoring for NovaPay transactions. Every payment is scored before processing.
A score >= 70 blocks the payment automatically.

## Owner
Team: team-risk

## Stack
- Python 3.11, FastAPI

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8004
```

## Scoring rules

Three rules contribute to the risk score:

| Rule | Condition | Points added |
|------|-----------|-------------|
| high_value | amount > £500 | 40 |
| new_account | account age < 30 days | 30 |
| velocity | > 5 payments in last hour | 30 |

A total score >= 70 results in a `block` decision.

## API

- `POST /score` — score a transaction
- `GET /rules` — list active rules

## Environment variables

| Variable | Description |
|----------|-------------|
| `FRAUD_THRESHOLD` | Block threshold (default: 70) |

<!-- GAP_5: FRAUD_THRESHOLD env var is documented here but code never reads it — threshold is hardcoded at 70 -->

## Testing

```bash
python -m pytest tests/
```
