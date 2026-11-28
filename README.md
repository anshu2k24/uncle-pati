# Uncle Counsel

An email-based diary agent running on a Fly.io Sprite. Email it anything—a bad day, a breakup, a petty fear—and get back a reply from **Uncle Counsel**, a loud, loyal, theatrical, elite-lawyer "dear uncle" who remembers your history, deflates your problems with absurd courtroom bravado, and sneaks in one genuinely useful next step.

> Built for the Fly.io Hacksgiving Hackathon.

## Status

- [x] Step 1: Project scaffold & configuration
- [ ] Step 2: SQLite memory & case file (`db.py`)
- [ ] Step 3: Persona & safety guardrails (`persona.py`, `safety.py`)
- [ ] Step 4: Offline `fake` mode & CLI simulator
- [ ] Step 5: `local` mode tuning
- [ ] Step 6: `sprite` mode connectors
- [ ] Step 7: Sprite deployment guide (`scripts/deploy.md`)
- [ ] Step 8: Final docs & demo script

## Quick Start (Offline Simulate)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
