# fx-service

Provides real-time FX rates and executes currency conversions for NovaPay. Used by payments-service for cross-currency payments and by treasury-service for multi-currency pool rebalancing.

## Owner
Team: team-fx  
Contact: fx-eng@novapay.io

## Stack
- Python 3.11
- FastAPI
- PostgreSQL
- Redis (rate cache, 30-second TTL)

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8005
```

## Environment variables

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis for rate caching |
| `FX_RATE_PROVIDER_URL` | Upstream rate feed URL |
| `FX_SPREAD_BPS` | Bid-ask spread in basis points (default 10) |

## API

See `openapi.yaml` for the full contract.

Key endpoints:
- `GET /rates/{base}/{quote}` — current mid-market rate
- `POST /conversions` — execute a currency conversion
- `GET /conversions/{id}` — conversion status and executed rate

## Rate freshness

Rates are cached in Redis with a 30-second TTL and refreshed from the upstream provider feed. Consumers should check the `rate_age_ms` field in responses.

<!-- GAP: What happens when the rate feed is unavailable and cache has expired? Service silently returns stale data or errors? -->
<!-- GAP: Maximum single conversion amount not documented. -->
<!-- GAP: Rate lock / reservation mechanism for pre-trade quotes not documented. -->

## Testing

```bash
python -m pytest tests/
```
