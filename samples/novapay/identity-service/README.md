# identity-service

Authentication and KYC (Know Your Customer) verification for NovaPay users.

## Owner
Team: team-identity

## Stack
- Python 3.11, FastAPI, JWT, Redis (session store)

## Running locally

```bash
pip install -r requirements.txt
uvicorn src.main:app --reload --port 8002
```

## API

- `POST /auth/login` — returns a JWT
- `POST /auth/refresh` — refresh an expired token
- `GET /users/{id}/kyc` — KYC status
- `POST /users/{id}/kyc/verify` — submit KYC documents

## Testing

```bash
python -m pytest tests/
```

## Notes

KYC verification is async. After POST /users/{id}/kyc/verify the status moves to `pending`.
A webhook fires to `NOVAPAY_KYC_WEBHOOK_URL` when verification completes.
