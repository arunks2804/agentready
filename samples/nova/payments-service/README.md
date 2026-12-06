# Payments Service

Core payment processing service for Nova — handles payment initiation, status tracking, and refunds.

## Stack

- **Language**: Python 3.11 (FastAPI)
- **Card processing**: Stripe (via `stripe` SDK)
- **Database**: PostgreSQL (via SQLAlchemy)
- **Queue**: Redis (for async job processing)
- **Auth**: JWT bearer tokens

## Setup

```bash
cp .env.example .env
pip install -r requirements.txt
uvicorn src.main:app --reload
```

## Environment Variables

| Variable | Description |
|----------|-------------|
| `DATABASE_URL` | PostgreSQL connection string |
| `STRIPE_SECRET_KEY` | Stripe API secret key |
| `STRIPE_WEBHOOK_SECRET` | Stripe webhook signing secret |
| `JWT_SECRET` | Secret for JWT token verification |
| `REDIS_URL` | Redis connection URL |

## API

See `openapi.yaml` for the full spec.

- `POST /payments` — Initiate a payment
- `GET /payments/{id}` — Get payment status
- `POST /payments/{id}/refund` — Refund a payment

## Tests

```bash
pytest tests/
```
