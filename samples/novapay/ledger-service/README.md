# ledger-service

Double-entry transaction ledger for NovaPay. Every payment, refund, and fee is recorded as a pair of debit/credit entries.

## Owner
Team: team-finance  
Contact: finance-eng@novapay.io

## Stack
- Python 3.11, FastAPI, PostgreSQL

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8003
```

## Environment variables

| Variable | Description | Required |
|---|---|---|
| `DATABASE_URL` | PostgreSQL connection string | Yes |
| `LEDGER_CURRENCY` | Default currency code e.g. `GBP` | No (default: GBP) |

## API

Full contract in `openapi.yaml`.

### Endpoints

#### `GET /accounts/{id}/balance`
Returns the current balance for an account.

Response:
```json
{
  "account_id": "acc_123",
  "balance_pence": 50000,
  "currency": "GBP",
  "as_of": "2026-11-28T10:00:00Z"
}
```

#### `POST /entries`
Record a double-entry transaction. Both `debit_account` and `credit_account` are required.
The entry is atomic — either both sides are recorded or neither is.

Request:
```json
{
  "debit_account": "acc_123",
  "credit_account": "acc_456",
  "amount_pence": 1000,
  "currency": "GBP",
  "reference": "PAY-001",
  "idempotency_key": "optional-unique-key"
}
```

#### `GET /entries`
List entries, filterable by `account_id`, `from_date`, `to_date`.

## Error handling

All errors return:
```json
{ "detail": "human readable message", "code": "ERROR_CODE" }
```

Common codes: `ACCOUNT_NOT_FOUND`, `INSUFFICIENT_FUNDS`, `DUPLICATE_ENTRY`, `CURRENCY_MISMATCH`

## Testing

```bash
python -m pytest tests/
```

Tests use an in-memory SQLite database. No real PostgreSQL needed for unit tests.

## AGENTS.md

See `AGENTS.md` for instructions specific to AI coding agents.
