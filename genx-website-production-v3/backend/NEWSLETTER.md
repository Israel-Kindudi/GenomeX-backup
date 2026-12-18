# GenX Newsletter Operations

## Safety defaults

- Sending is disabled unless `NEWSLETTER_ENABLED=true`.
- `NEWSLETTER_ENABLED=true` requires `RESEND_API_KEY`; the backend refuses startup if the key is missing.
- New and existing users receive marketing mail only with recorded opt-in, active account, and verified email. Historical users without a preference row are **not consented**.
- The account verification email is transactional and includes GenX support contacts. The newsletter welcome is queued only after a verified user has opted in.
- The daily digest contains master/operator closed trades only, for the previous full UTC day. It highlights profitable trades and includes all closed-trade counts, win/loss/breakeven counts, net recorded P&L, and a past-performance disclaimer. Client MT5 account data is never read for this digest.
- Days without a profitable close are recorded as `no_winners` and do not send a daily email.
- Resend requests use stable idempotency keys; queued deliveries and daily campaign dates are persisted in the backend database.

## Resend configuration

Set these in the backend service environment, not source control:

```dotenv
RESEND_API_KEY=<secret>
NEWSLETTER_ENABLED=false
NEWSLETTER_FROM_EMAIL="GenX <genxinbox@genx.vortech.markets>"
NEWSLETTER_REPLY_TO=genxinbox@genx.vortech.markets
NEWSLETTER_DAILY_UTC_HOUR=9
```

Verify the sender domain/address in Resend before enabling delivery. Keep `NEWSLETTER_ENABLED=false` for local tests and preview builds. Production uses a single backend worker; keep the newsletter scheduler in that same single-worker deployment until campaign locking and scheduling are moved to shared infrastructure.

## Consent and campaign operations

1. New registrations can independently opt in; the consent timestamp and source are stored in `newsletter_preferences`.
2. Existing users default to opted out. They can opt in from **Dashboard → Email preferences**.
3. Signed-in admin users can review **Daily performance preview** in that dashboard page. It shows the report window and eligible recipient count.
4. The **Queue welcome for existing opted-in users** action queues one idempotent welcome delivery per verified, active subscriber. It does not include users without consent or users who unsubscribed.
5. Delivery processing runs every 30 seconds when enabled. The admin action should only be used after sender verification and a preview. No code change automatically sends a bulk campaign.
6. Users can unsubscribe through the email confirmation page or one-click `List-Unsubscribe` POST. The receiver is rechecked immediately before each send, so queued mail for someone who unsubscribes is suppressed.

The application creates the newsletter tables through the existing `Base.metadata.create_all()` startup path. For production, first verify the running backend version, take a database backup, deploy the reviewed release, and confirm the new tables before enabling mail.

## Reporting methodology

- Source: `backend/live_results/master/trades.jsonl`, read through the master-history fold in `app.routers.master_router`.
- Window: prior UTC calendar day, `[00:00:00Z, next 00:00:00Z)`.
- Includes trades with `status=closed`, a parseable exit timestamp, and finite recorded P&L.
- Profitable highlights are positive-P&L closes, newest first, capped at ten.
- Aggregate net P&L sums all qualifying closes in the same window. Fees/slippage are included only if they were included in the source P&L.
- This is historical performance information, not investment advice or a guarantee of future performance. Obtain jurisdiction-specific compliance review before production marketing.

## Local checks

From `C:\Users\PC\GenomeX\genx-website-production-v3\backend`:

```powershell
$env:PYTHONPATH = 'C:\Users\PC\GenomeX'
python -m pytest -q tests\test_newsletter.py
python -m pytest -q tests\test_bridge_ops.py
```

Tests use fake Resend responses and in-memory SQLite. They do not send email.
