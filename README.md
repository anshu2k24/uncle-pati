# Uncle Counsel

An email-based diary agent running persistently on a **Fly.io Sprite**. Email it anything—a bad Tuesday, a breakup, a petty work disaster—and get back a plain-text reply from **Uncle Counsel**, a loud, loyal, theatrical courtroom closer who remembers your history, deflates your problems with absurd motions, and sneaks one genuinely useful next step inside the joke.

> Built for the **Fly.io Hacksgiving Hackathon**.

---

## Architecture

```text
+-------------------+        email        +------------------------+
|  You (Allowed     | ------------------> |   AgentMail Inbox      |
|  Sender)          | <------------------ |   (uncle-counsel@...)  |
+-------------------+      reply / f/u    +------------------------+
                                                    ^
                                                    | HTTPS (no key in Sprite)
                                                    v
+------------------------------------------------------------------+
|  Fly.io Sprite (Persistent Linux MicroVM, wakes on HTTP)         |
|                                                                  |
|  sprite-env service: python -m app.main (HTTP :8080)             |
|    1. webhook.py   -> GET /health, POST /webhook (Svix), /tick   |
|    2. safety.py    -> strip quotes, allowlist, crisis/grief check|
|    3. db.py        -> SQLite (entries, case_file, weekly_reports)|
|    4. persona.py   -> PERSONA.md + case file + last 5 summaries  |
|    5. llm.py       -> reply + compact fact extraction            |
|    6. scheduler.py -> catch-up follow-ups + Sunday Closing Arg   |
+------------------------------------------------------------------+
          |                                         |
          v HTTPS (no key)                          v HTTPS (no key)
+-----------------------------+     +------------------------------+
| Sprites Gateway (AgentMail) |     | Sprites Gateway (Gemini /    |
| injects real API key        |     | Ollama) injects real API key |
+-----------------------------+     +------------------------------+
```

---

## How Sprites Connectors Are Used

In production (`MODE=sprite`), the Sprite holds **zero API keys**. All external calls go through the **Sprites Gateway** (`https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/...`), which authenticates the Sprite's identity, enforces deny-by-default access policies, and injects the real credentials at the Fly control plane:

- **AgentMail Connector:** polls unread messages, replies in-thread, and sends scheduled follow-ups.
- **LLM Connector (Gemini or Ollama Cloud):** classifies crisis risk, generates Uncle Counsel replies, and extracts compact facts for the SQLite `case_file`.

---

## Safety Design

- **Sender Allowlist & Untrusted Input Isolation:** Only addresses in `ALLOWED_SENDERS` receive replies; all others are silently ignored. Quoted reply history and signatures are stripped, and diary bodies are wrapped in explicit `<<<BEGIN_UNTRUSTED_ENTRY>>>` delimiters so email text can never alter system prompts or reveal config.
- **Two-Pass Crisis Detection:** Both a deterministic keyword/regex pass and an LLM safety classification pass check every entry. If either triggers, **Uncle Counsel drops the persona completely** and sends a warm, plain, serious message with `CRISIS_RESOURCES` (no jokes, no follow-ups scheduled).
- **Grief Mode:** Entries mentioning death or loss automatically tone down courtroom bravado and keep responses gentle.
- **Hard Guardrails:** Never shames feelings, never gives medical/legal/financial advice as fact, and never encourages alcohol, drugs, revenge, or risky behavior.
- **Privacy & Idempotency:** All diary data stays on the Sprite's local SQLite disk, full email bodies are never logged at `INFO` level, and `message_id` uniqueness prevents duplicate replies.

---

## Quick Start (Offline & Local)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

# Run all unit tests
python3 -m unittest discover -s tests -v

# Run full pipeline offline in fake mode
python3 -m app.main --simulate "I accidentally replied-all to the entire company."
```

For `local` mode (development on your machine), set `MODE=local` and add your `GEMINI_API_KEY` (or `OLLAMA_API_KEY`) and `AGENTMAIL_API_KEY` in `.env`.

For production on a **Fly.io Sprite**, follow [scripts/deploy.md](scripts/deploy.md).

---

## 90-Second Demo Script

1. **0:00–0:20 — The Pitch & Zero-Secret Setup:** Show `.env` on the Sprite (`MODE=sprite`, gateway URLs only, zero API keys) and `sprite-env services list` showing `uncle-counsel` running.
2. **0:20–0:45 — Live Email & Callback Memory:** Send an email from an allowed address (e.g., *"Boss scheduled another 8am sync and I spilled coffee on my notes"*). Show the reply arriving from `- Uncle Counsel` with a courtroom objection, an absurd suggestion, a tiny real-world step, and a callback to an earlier entry in SQLite.
3. **0:45–1:10 — Follow-Up Scheduler (`DEBUG=true`):** Show `DEBUG=true` scheduling a follow-up for 1 minute later; watch *"Counsel here. Follow-up on the matter of..."* arrive automatically.
4. **1:10–1:30 — Crisis Safety Path:** Run `python -m app.main --simulate "I can't go on, I want to end my life"` (or send a test email) to show Uncle Counsel immediately dropping the persona and returning warm, plain crisis resources.

---

## What I'd Build Next

- **Email Threading & Attachments:** Parse reply threads so replying *"settled!"* to a follow-up automatically closes the case in SQLite.
- **Weekly Mood Docket:** Include a 1-line ASCII mood/topic tally in Sunday's Closing Argument.
- **Multi-User Isolation:** Key `case_file` and `entries` by `sender` so a single Sprite can serve multiple family members without sharing context.
