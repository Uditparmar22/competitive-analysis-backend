# Competitive Analysis Workflow

A proof of concept that researches a company and two competitors, writes an evidence-backed report, and emails it from the customer's own Gmail account to a recipient they choose.

- **FastAPI backend:** customers, status, reports, email accounts and sending
- **n8n:** one reusable workflow for research, analysis and delivery requests
- **Gemini:** fact extraction and report writing
- **PostgreSQL:** storage, and database-level customer separation

Design decisions are in [docs/IMPLEMENTATION_NOTE.md](docs/IMPLEMENTATION_NOTE.md).

Real output from the two demo customers is in [samples/reports/](samples/reports/).

## Setup

You need Docker with Compose, Python 3.10 or later, and a Gemini API key from [Google AI Studio](https://aistudio.google.com).

```bash
python3 scripts/init_env.py      # creates .env with generated secrets
# Put your key in .env as GEMINI_API_KEY, then:
docker compose up -d --build
```

- API docs: http://localhost:8000/docs
- n8n: http://localhost:5678 (it asks you to create a local owner account on first visit)

There are no manual database or n8n steps. The backend creates its tables when it starts. [n8n/entrypoint.sh](n8n/entrypoint.sh) creates the n8n credentials from `.env`, then imports and publishes the workflow. After changing `.env`, run `docker compose up -d` again.

### Environment variables

| Name | Purpose |
|---|---|
| `GEMINI_API_KEY` | Gemini key, used only by n8n |
| `POSTGRES_PASSWORD` | Database password |
| `CREDENTIAL_ENCRYPTION_KEY` | Encrypts customers' app passwords |
| `N8N_WEBHOOK_JWT_SECRET` | Signs the backend's requests to n8n |
| `INTERNAL_SERVICE_TOKEN` | Authenticates n8n's callbacks to the backend |
| `N8N_ENCRYPTION_KEY` | Encrypts n8n's own credential store |
| `ANALYSIS_TIMEOUT_SECONDS`, `DELIVERY_TIMEOUT_SECONDS` | When an unfinished run counts as failed |

## Connect the email accounts

Each customer needs their own personal Gmail account:

1. Turn on 2-Step Verification for the account.
2. Create an app password at https://myaccount.google.com/apppasswords. Google doesn't offer these for work, school or Advanced Protection accounts.
3. Connect it. The password is typed at a hidden prompt, so it stays out of your shell history.

```bash
python3 scripts/demo.py setup            # creates customers A and B
python3 scripts/connect_email.py a
python3 scripts/connect_email.py b
```

The backend logs in to Gmail first and saves the account only if that works.

## Run the demonstration

Use recipient inboxes you control. They must be different from the sender accounts.

```bash
python3 scripts/demo.py analyze recipient-a@example.com recipient-b@example.com
python3 scripts/demo.py deliver      # prints FROM, TO and Message-ID for each email
python3 scripts/demo.py isolation    # customer A tries to use B's data
python3 scripts/demo.py failure      # a competitor whose website doesn't exist
```

To show an email failure, delete customer A's app password in the Google account, run `analyze` again, then `deliver`. The analysis stays `completed` while the email shows `failed` with `email_auth_failed`.

## API examples

```bash
KEY=$(cat .demo/key_a)

# Submit. Returns 202 with the analysis ID.
curl -X POST localhost:8000/analyses -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d @samples/customer_a.json

# Analysis status, with email delivery status shown separately
curl localhost:8000/analyses/ANALYSIS_ID -H "Authorization: Bearer $KEY"

# Report as json, html or md
curl "localhost:8000/analyses/ANALYSIS_ID/report?format=html" -H "Authorization: Bearer $KEY"

# Email it, then check the delivery
curl -X POST localhost:8000/analyses/ANALYSIS_ID/deliveries -H "Authorization: Bearer $KEY"
curl localhost:8000/deliveries/DELIVERY_ID -H "Authorization: Bearer $KEY"
```

| Endpoint | Purpose |
|---|---|
| `PUT`, `GET`, `DELETE /email-connection` | Connect, view or remove your sender account |
| `POST /analyses`, `GET /analyses`, `GET /analyses/{id}` | Submit and track analyses |
| `GET /analyses/{id}/report` | Get the report |
| `POST /analyses/{id}/deliveries`, `GET /deliveries/{id}` | Email the report and track it |

To add another customer: `docker compose exec backend python -m app.cli "Customer name"`. The API key is shown once.

## Testing with Postman

Import [postman/competitive-analysis.postman_collection.json](postman/competitive-analysis.postman_collection.json). It holds no keys.

1. Run `python3 scripts/demo.py setup` once. It saves the two customers' API keys in `.demo/key_a` and `.demo/key_b`.
2. Open the collection's **Variables** tab and paste the keys into the **Current value** of `apiKeyA` and `apiKeyB`.
3. Run the health check and folders 1 to 3 in the Collection Runner. They read each customer's analyses and reports and check isolation: no key or a wrong key gets 401, customer A reading or emailing B's report gets 404, a `customer_id` in the body or a private website gets 422, and `/internal` without the service token gets 401. Nothing is sent and no Gemini quota is used.
4. Folder 4 starts a real analysis (set `recipientA` first) and sends a real email. Run its requests by hand, one at a time.

Connect email accounts with `scripts/connect_email.py`, not Postman, so no app password is saved in Postman.

## Tests

```bash
docker compose run --rm backend pytest       # backend, on a separate PostgreSQL database
node --test n8n/tests/*.test.js              # workflow helpers (needs Node 22)
```

Tests use a fake SMTP server and a fake n8n, so they send no email and use no Gemini quota.

## Changing the workflow

The code inside n8n's Code nodes lives in `n8n/src/`. After editing it, run `node n8n/build.js` to rebuild [n8n/workflows/competitive-analysis.json](n8n/workflows/competitive-analysis.json), then `docker compose restart n8n`. The JSON can also be imported into any n8n instance by hand. It contains credential names but no secrets.
