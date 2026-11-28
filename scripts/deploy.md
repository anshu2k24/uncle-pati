# Deploying Uncle Counsel to a Fly.io Sprite (Webhook Mode)

Fly Sprites sleep when idle, so **Webhook Mode** (`WEBHOOK_MODE=true`) is the production path: incoming AgentMail webhooks or `/health` / `/tick` requests wake the Sprite automatically, process the email, and run a catch-up pass for due follow-ups and the Sunday Closing Argument.

---

## 1. Set Up Connectors in the Fly Dashboard

1. Open your Fly.io / Sprites dashboard and go to **Connectors**.
2. Create / verify your two connectors and grant this Sprite access in each connector's **Access Policy**:
   - **AgentMail:** `https://api.sprites.dev/v1/gateway/agentmail/qnt_UlJx5TxtZw7zGkaJ8Q`
   - **Gemini:** `https://api.sprites.dev/v1/gateway/gemini/yJJMZc_Xcobre5ZDM2M_4g`

---

## 2. Clone and Install on the Sprite

```bash
sprite exec -- bash -lc '
  cd /home/sprite &&
  git clone https://github.com/<your-username>/uncle-counsel.git &&
  cd uncle-counsel &&
  python3 -m venv .venv &&
  .venv/bin/pip install -r requirements.txt &&
  mkdir -p data
'
```

---

## 3. Make the Sprite URL Public & Register the AgentMail Webhook

1. Expose your Sprite's HTTP URL publicly (only `/health` is open; `/webhook` verifies Svix signatures and `/tick` requires `WEBHOOK_SECRET`):

```bash
sprite config update --url-auth public
```

2. Note your Sprite's public URL (e.g., `https://<your-sprite>.sprites.app`), then register the webhook with AgentMail **through the Sprites connector gateway** (zero API key needed):

```bash
sprite exec -- curl -s -X POST \
  "https://api.sprites.dev/v1/gateway/agentmail/qnt_UlJx5TxtZw7zGkaJ8Q/v0/webhooks" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://<YOUR_SPRITE_URL>/webhook",
    "event_types": ["message.received"],
    "inbox_ids": ["<YOUR_AGENTMAIL_INBOX_ID>"]
  }'
```

Copy the `secret` field (`whsec_...`) from the JSON response—that is your `WEBHOOK_SECRET`.

---

## 4. Configure `.env` on the Sprite (No API Keys!)

Create `/home/sprite/uncle-counsel/.env`:

```ini
MODE=sprite
WEBHOOK_MODE=true
WEBHOOK_PORT=8080
WEBHOOK_SECRET=whsec_<FROM_STEP_3>

ALLOWED_SENDERS=your-personal-email@example.com
DB_PATH=/home/sprite/uncle-counsel/data/uncle_counsel.db
LOG_FILE=/home/sprite/uncle-counsel/data/uncle_counsel.log
PERSONA_PATH=/home/sprite/uncle-counsel/PERSONA.md

FOLLOWUP_DAYS=2
DEBUG=false

LLM_PROVIDER=gemini
GEMINI_MODEL=gemini-2.5-flash
AGENTMAIL_INBOX_ID=<YOUR_AGENTMAIL_INBOX_ID>

SPRITE_LLM_CONNECTOR_URL=https://api.sprites.dev/v1/gateway/gemini/yJJMZc_Xcobre5ZDM2M_4g
SPRITE_MAIL_CONNECTOR_URL=https://api.sprites.dev/v1/gateway/agentmail/qnt_UlJx5TxtZw7zGkaJ8Q
```

> Tip: Set `DEBUG=true` for demos so follow-up delays drop to **1 minute**.

---

## 5. Create the Persistent Sprite Service

Register the webhook server with `--http-port 8080` so incoming HTTP requests wake the Sprite and route directly to `app.main`:

```bash
sprite exec -- sprite-env services create uncle-counsel \
  --cmd /home/sprite/uncle-counsel/.venv/bin/python \
  --args "-m,app.main" \
  --dir /home/sprite/uncle-counsel \
  --env "MODE=sprite,WEBHOOK_MODE=true,WEBHOOK_PORT=8080" \
  --http-port 8080
```

Verify health:

```bash
curl -i https://<YOUR_SPRITE_URL>/health
```

---

## 6. Optional External Cron for Scheduled Follow-Ups (`/tick`)

Every wake (`/webhook` or `/health`) runs a catch-up pass for due follow-ups and Sunday's Closing Argument. If you want guaranteed on-time delivery even when no new emails arrive, point any external cron (e.g. GitHub Actions or cron-job.org) at `POST /tick` using the same `WEBHOOK_SECRET`:

```bash
curl -X POST https://<YOUR_SPRITE_URL>/tick \
  -H "Authorization: Bearer $WEBHOOK_SECRET"
```
