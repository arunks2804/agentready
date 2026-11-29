# payments-service

Core payment processing service for NovaPay. Handles payment initiation, status tracking, and refunds.

## Owner
Team: team-payments  
Contact: payments-eng@novapay.io

## Stack
- Python 3.11
- FastAPI
- PostgreSQL (via SQLAlchemy)
- Stripe for card processing

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8001
```

## Environment variables

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `STRIPE_SECRET_KEY` | Stripe API key |
| `NOVAPAY_ENV` | `development` or `production` |

## API

See `openapi.yaml` for the full contract.

Key endpoints:
- `POST /payments` — initiate a payment
- `GET /payments/{id}` — get payment status
- `POST /payments/{id}/refund` — issue a refund

<!-- GAP: /refund endpoint behaviour not fully documented. What happens if payment is already refunded? What is the idempotency behaviour? -->

## Testing

```bash
python -m pytest tests/
```
