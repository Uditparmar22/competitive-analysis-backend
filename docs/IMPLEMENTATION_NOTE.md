# Implementation note

## Architecture

```
Customer (API key)
   |
FastAPI backend ---- PostgreSQL
   |        ^   \
   | JWT    |    \-- Gmail SMTP, with the report owner's app password
   v        | service token
n8n: one workflow, "analyze" and "deliver" branches --> public websites, Gemini
```

n8n does the research, the LLM calls and the orchestration. The backend owns identity, data, credentials and the final check on every report. PostgreSQL was chosen because its foreign keys can enforce customer separation and its JSONB columns suit the report.

## Workflow reuse

There is one workflow. Each run gets its data from the webhook request, and nothing in the workflow is specific to a customer. Two customers' runs are two executions of the same workflow ID.

The Code nodes are generated from `n8n/src/` by `n8n/build.js`, so their code can be reviewed and tested as normal files.

## Status tracking: callbacks

n8n calls the backend when a run starts, succeeds or fails. I chose this over polling because n8n knows the exact reason for a failure, and the backend needs no n8n API key.

- Analysis: `queued -> running -> completed | failed`
- Email: `pending -> sending -> sent | failed`, stored separately

A callback is accepted only from the execution that started the run, and only while it is running, so late or duplicate callbacks are refused. A callback could also never arrive, so every run has a deadline. A run past its deadline is marked failed the next time its status is read.

## Customer isolation

1. **Identity comes only from the API key.** Keys are random and stored as hashes. Unknown request fields are rejected, so sending a `customer_id` returns 422.
2. **Every customer query filters by that customer.** Another customer's record returns 404, the same as one that doesn't exist.
3. **The database enforces it too.** A delivery references its analysis and its email connection through composite foreign keys that share `customer_id`. PostgreSQL refuses a row that pairs customer A's report with customer B's account, even if the code has a bug.
4. **n8n is not trusted with identity.** It receives an analysis ID or delivery ID, never a customer ID, sender or recipient.

## Sender and recipient

The recipient is set on each analysis. It must differ from the connected sender, and Gmail dot and plus variants count as the same mailbox.

For a delivery, n8n receives only a `delivery_id` and asks the backend to send it. The backend goes from the delivery to its customer to that customer's connection, then logs in to Gmail as that account. Each delivery records the sender, recipient, Message-ID and time, which can be compared with "Show original" in Gmail.

## Credential protection

- App passwords are encrypted with AES-256-GCM. The key is in the environment, not the database. The customer ID is bound into the encryption, so a password copied to another customer's row can't be decrypted.
- They never appear in n8n, API responses or logs. FastAPI's default validation error repeats the submitted input, so it is replaced with one that doesn't.
- n8n stores incoming request headers in its execution history. The backend therefore signs each webhook call with a token that expires after 60 seconds instead of sending a fixed secret.
- The Gemini key and service token are n8n credentials created at startup. The exported workflow has only their names.

**Why app passwords instead of OAuth:** they need no Google Cloud project or consent screen, so a reviewer can set them up quickly. The cost is that an app password gives wider mailbox access than Gmail's send-only OAuth permission, and Google recommends OAuth where possible. OAuth is the right choice for production. Only the connection endpoint and `mailer.py` would change.

## Research sources

For each company, the workflow reads robots.txt, the homepage, and up to four linked pages on the same site, such as pricing, features, customers and about. It identifies itself, waits between requests, skips what robots.txt disallows, and never logs in.

Customers supply the URLs, so the backend rejects IP addresses and non-public names, and n8n's SSRF protection blocks private addresses, including after redirects.

**Limitations:**
- Official sites show what companies say about themselves. There are no independent reviews or news.
- Pages aren't run in a browser, so content loaded by JavaScript can be missed.
- Long pages are cut at 12,000 characters.

Each report lists the limitations that applied to it.

## LLM approach

There are four Gemini calls per analysis:

1. **Extract, once per company** (`gemini-3.5-flash-lite` or `gemini-3.1-flash-lite`). Each fact needs an exact quote and its source. A fact is dropped if the quote isn't on the page. Separate calls keep one company's facts from being attributed to another.
2. **Write, once** (`gemini-3.8-flash`, falling back to smaller models). The model sees only the verified facts and must label each statement as a fact or an interpretation. 

Free Gemini models are often overloaded. A failed call is retried every 15 seconds for up to about ten minutes, switching to the next model each time. The larger models also have a small daily limit on the free tier (Gemini reported 20 requests a day for `gemini-3.6-flash`), so they are used only for writing the report. Only the calls that failed are repeated. The report's JSON records which models were used.

The backend then checks the result without relying on n8n or the model:

- Every quote must appear in its source, and every cited fact must exist. Otherwise the analysis fails.
- Figures in a factual statement must appear in the quotes it cites. Interpretations can't introduce prices or percentages.
- A table cell must be supported by that company's own evidence. If it isn't, the cell shows the verified facts instead, or "Not found on the pages reviewed" when there are none.
- A "sourced fact" covers one company only. A statement that combines companies is labelled as interpretation, because that is where the model is most likely to mix them up.
- Unsupported statements are removed, and the report says how many.

These checks confirm that quotes and figures are real. They don't prove that the model's wording is a fair reading of a quote, or that a feature missing from the collected facts is missing from the product, so each sourced fact links to the page it came from.

Page text is untrusted. The model has no tools, so instructions hidden in a page can't trigger actions, and report text is escaped. Gemini's free tier may use submitted content to improve Google's products, so no email address or customer ID is sent.

## Errors

| Code | Meaning |
|---|---|
| `n8n_unavailable` | The backend couldn't start the workflow |
| `research_failed` | A company had no readable page |
| `evidence_insufficient` | No verifiable facts were found for a company |
| `llm_rate_limited`, `llm_unavailable`, `llm_rejected`, `llm_bad_output` | Gemini problems |
| `report_invalid` | The report failed the evidence check |
| `workflow_failed`, `timed_out` | The workflow crashed or never finished |
| `email_auth_failed` | Gmail rejected the app password. A revoked app password makes Gmail close the connection at login instead of replying 535, so a close at login that repeats on a fresh connection is also counted as rejection; the connection is marked `needs_reauth` |
| `recipient_rejected`, `email_rejected`, `email_provider_unavailable` | Gmail refused the message or couldn't be reached |
| `delivery_unconfirmed` | The connection dropped mid-send, so the outcome is unknown |

Page fetches that fail are noted in the report. Gemini calls and analysis callbacks are retried. Email is never retried automatically, because that could send it twice. The customer can request a new delivery after a failure.

`sent` means Gmail accepted the message. A later bounce arrives in the sender's inbox and isn't detected.

## Left out of this proof of concept

Database migrations, API key rotation, HTTPS and request rate limiting are needed for production but were outside the scope.
