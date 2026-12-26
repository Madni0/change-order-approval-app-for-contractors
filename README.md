# Change Order Approval App for Contractors (homeowners sign on their phone, no login)

**Open-source demo web app.** Remodelers, home builders and trade contractors write a change order on site, text the homeowner a link, and get a finger signature **before** the changed work starts. The signed version is locked, the office dashboard updates live, and the final invoice is built only from signed change orders.

Works for US "change orders" and UK/Irish "variations". Currency is a setting (`$`, `£`, `€`).

![Demo](docs/change-order-approval-thumbnail.jpg)

Demo video (28 s, real run, fictional data): [`docs/change-order-approval-demo.mp4`](docs/change-order-approval-demo.mp4)

---

## Who has this problem

- **Remodeling contractors, home builders and trade contractors** (US, UK, Ireland, rest of Europe) whose homeowners ask for "just one more thing" in the middle of a job.
- The change is agreed in the hallway, the price lives in someone's head, and at the end the homeowner looks at the final invoice and says *"I never agreed to that"*. Or the change never makes the invoice and the contractor eats the cost.
- Homeowners have the mirror problem: a bill with **change orders that were never approved**.

What people say (public sources, Dec 2026):
- A remodeler on Rocket Lawyer: added recessed lighting at the homeowner's request, contract said changes need a signed change order, *"which we skipped"*. Payment is now harder to get.
- Homeowner forums (Brownstoner, askaboutmoney.com in Ireland, Mumsnet and DIYnot in the UK): builders billing for work that was *"never priced, approved or agreed as variations"*.
- California's SB 440 (Civil Code 8850, from 1 Jan 2026) adds stricter change-order dispute procedures for private works; law firms note a change order must be written and signed **before** the changed work starts.
- LinkedIn (Dec 2026): posts on unsigned change orders being chased "on day thirty", and on cabinet tariff changes from 1 Jan leading to surprise change orders in February.

## What the app does

1. **Crew writes it on site** (phone page `/new`): what changes, why, line items, days added. Price is calculated live.
2. **Homeowner gets a text + email link** (`/co/<token>`): no app, no account. They see the change, the cost, the contract total if they sign and the new finish date.
3. **Finger signature + e-sign consent.** Name, signature pad, "I agree to sign electronically" checkbox.
4. **Locked record.** The exact content shown is hashed (SHA-256) when sent; the signature record hash ties content + name + time + signature together. Signed change orders cannot be edited (HTTP 409); editing an unsigned one issues **version 2** and voids the old link. `/api/change-orders/{id}/verify` detects any tampering.
5. **Office dashboard** (`/`, polls every second): original contract, signed changes, revised contract, waiting for signature, revised finish date, and **"On hold: crew waits for the signature"** until it is signed. Audit trail: created, sent, viewed, signed/declined.
6. **Final invoice** (`/invoice`): contract + signed change orders only, each with signer, date and record hash. Unsigned/declined ones are listed as "not billed".
7. **Reminders**: `/api/run-reminders` (hourly from n8n) texts the homeowner after 24 h unsigned and alerts the office after 72 h. No duplicates.

## Stack

- **Backend:** Python, FastAPI, SQLite (`BEGIN IMMEDIATE` so a link can only be signed once)
- **Frontend:** plain HTML/CSS/JS, mobile-first pages, canvas signature pad
- **Automation:** n8n workflow template (`n8n/change-order-approval-workflow.json`): app webhook -> Twilio SMS / Gmail, hourly reminders
- **Tests:** pytest (11 tests)
- **Demo recording:** Playwright (phone + desktop contexts), PIL + ffmpeg

## Run it

```bash
pip install -r requirements.txt
cd backend
uvicorn app:app --reload
```

- Office dashboard: http://127.0.0.1:8000/
- Crew page (open on a phone or narrow window): http://127.0.0.1:8000/new
- The homeowner link is in the outbox: `GET /api/outbox` (messages are **simulated** unless `N8N_WEBHOOK_URL` is set)
- Final invoice: http://127.0.0.1:8000/invoice
- Reset demo data: `POST /api/reset`

Settings (environment variables): `CURRENCY` (`$`, `£`, `€`), `PUBLIC_URL` (base for links in messages), `N8N_WEBHOOK_URL` (forward every message to n8n), `CO_DB` (database path).

### API

| Method | Path | What it does |
|---|---|---|
| GET | `/api/jobs/1` | Job, totals, change orders, audit trail |
| POST | `/api/jobs/1/change-orders` | Create + send a change order |
| PUT | `/api/change-orders/{id}` | Revise an unsigned one (new version, old link voided) |
| GET | `/api/co/{token}` | Homeowner view (marks "viewed") |
| POST | `/api/co/{token}/approve` | Sign (name, PNG signature, consent) |
| POST | `/api/co/{token}/decline` | Decline with a reason |
| GET | `/api/change-orders/{id}/verify` | Re-check content and signature hashes |
| GET | `/api/jobs/1/invoice` | Final invoice from signed change orders |
| POST | `/api/run-reminders` | 24 h / 72 h reminders (call hourly) |
| POST | `/api/inbound` | Create from n8n (form, email, WhatsApp flow) |

## Tests

```bash
pytest -q
```

Covers totals, sending, viewed tracking, consent/name/signature checks, locking after signature, double-sign refusal, tamper detection, versioning, decline, invoice from signed only, and 24 h / 72 h reminders without duplicates.

## Demo run (measured)

From `docs/demo-run.json` (one Playwright run on a laptop-class container): server processing to create a change order about 2 ms, to record a signature about 2 ms; the office dashboard showed "Signed" **0.82 s** after the homeowner tapped Approve (it polls every second). Numbers will differ on your machine.

## Honest notes

- Sample data is **fictional** (Oakline Remodeling, Jordan Ellis, 14 Birchwood Lane). No real client.
- SMS and email are simulated in the demo outbox.
- This is not legal advice. E-signature and change-order rules differ by state and country (for example US ESIGN/UETA, UK and EU eIDAS rules, and state home-improvement laws). Check your contract and local law.
- Not a replacement for full construction suites (Buildertrend, JobTread, Houzz Pro and others). It is a small, self-hostable piece you can plug into your own website or CRM.

## Author

Built by **Muhammad Madni**, freelance AI automation, web and mobile app developer.

- Portfolio: https://madniautomates.com
- LinkedIn: https://www.linkedin.com/in/muhammad-madni-215929371/
- GitHub: https://github.com/Madni0

Need a change order flow, client portal or automation like this for your business? Get in touch through the portfolio.

## License

MIT
