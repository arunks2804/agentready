# Agent Guide — ledger-service

## Setup
Run `pip install -r requirements.txt` before making changes.

## Running tests
```
python -m pytest tests/ -v
```
Tests use SQLite in-memory — no database setup needed.

## Key invariants
- Every entry MUST have both a debit and credit side. Never create a single-sided entry.
- `amount_pence` must always be positive. Direction is determined by debit/credit.
- Idempotency keys are unique per entry. If a key already exists, return the existing entry.

## Files to understand first
1. `src/models.py` — data models
2. `src/ledger.py` — core double-entry logic
3. `src/main.py` — API routes
4. `tests/test_ledger.py` — existing test coverage

## What NOT to change
- Do not change the database schema without updating the migration in `src/migrations/`.
- Do not remove idempotency key handling — it is required for payment processor retries.
