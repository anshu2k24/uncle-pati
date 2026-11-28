# Deploying Uncle Counsel to a Fly.io Sprite

These steps run Uncle Counsel persistently on a Fly.io Sprite with **zero API keys** stored inside the Sprite.

## 1. Set Up Connectors in the Fly Dashboard

1. Open your Fly.io / Sprites dashboard and go to **Connectors**.
2. Create two connectors:
   - **AgentMail** (`agentmail`): enter your AgentMail API key and save. Copy the `connection_id`.
   - **LLM** (`gemini` or `ollama`): enter your Gemini or Ollama Cloud API key (or use a managed connector if offered) and save. Copy the `connection_id`.
3. **Grant Access Policy (Critical):** Connectors are **deny-by-default**. Open each connector's **Access Policy** and explicitly grant access to your target Sprite. Without this, the gateway returns `403 Forbidden`.

## 2. Clone and Install on the Sprite

Open a shell on your Sprite and inspect `/.sprite/llm.txt` first if you want to verify any Sprite-specific paths:

```bash
cat /.sprite/llm.txt
```

Then clone the repository and install `requests`:

```bash
cd /home/sprite
git clone https://github.com/<your-username>/uncle-counsel.git
cd uncle-counsel
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p data
```

## 3. Configure `.env` (No Secrets!)

Copy `.env.example` to `.env` on the Sprite and fill in **only** non-secret settings and the Sprites Gateway URLs:

```bash
cp .env.example .env
```

Example `.env` on the Sprite:

```ini
MODE=sprite
ALLOWED_SENDERS=your-personal-email@example.com
DB_PATH=/home/sprite/uncle-counsel/data/uncle_counsel.db
LOG_FILE=/home/sprite/uncle-counsel/data/uncle_counsel.log
PERSONA_PATH=/home/sprite/uncle-counsel/PERSONA.md
POLL_INTERVAL_SECONDS=45
FOLLOWUP_DAYS=2
DEBUG=false

LLM_PROVIDER=gemini
GEMINI_MODEL=gemini-2.5-flash
AGENTMAIL_INBOX_ID=uncle-counsel@agentmail.to

SPRITE_LLM_CONNECTOR_URL=https://api.sprites.dev/v1/gateway/gemini/<LLM_CONNECTION_ID>
SPRITE_MAIL_CONNECTOR_URL=https://api.sprites.dev/v1/gateway/agentmail/<MAIL_CONNECTION_ID>
```

> Tip: For live hackathon demos, set `DEBUG=true` so follow-up check-ins fire in **1 minute** instead of 2 days.

## 4. Verify Gateway Access from the Sprite

Test that your Sprite can reach the AgentMail connector without any API key:

```bash
curl -s "https://api.sprites.dev/v1/gateway/agentmail/<MAIL_CONNECTION_ID>/v0/inboxes/<AGENTMAIL_INBOX_ID>/messages?limit=1"
```

## 5. Run as a Persistent Sprite Service

Sprites do not use `systemd`; register the polling loop with `sprite-env services create`:

```bash
sprite-env services create uncle-counsel \
  --cmd /home/sprite/uncle-counsel/.venv/bin/python \
  --args "-m,app.main" \
  --dir /home/sprite/uncle-counsel \
  --env "MODE=sprite"
```

Check service status and logs:

```bash
sprite-env services list
tail -f /home/sprite/uncle-counsel/data/uncle_counsel.log
```
