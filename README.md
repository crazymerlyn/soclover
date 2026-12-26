# 🍀 So Clover Online

An online implementation of the **So Clover!** board game built with Django + vanilla JavaScript, deployed on Vercel with PostgreSQL.

## Quick Start

```bash
# 1. Install Python 3.12+ and run setup
./setup.sh

# Or manually:
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver

# 2. Open http://localhost:8000 in your browser
```

For end-to-end headless browser tests (requires Chrome + `requirements-dev.txt`):
```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/python manage.py test game.tests --verbosity=2
./venv/bin/python manage.py test game.e2e_tests --verbosity=2
```

---

## How to Play

### 1. Lobby & Settings
1. Create a room and share the 6-letter code or invite link (`/?code=XXXXXX`).
2. The host can choose:
   - **Mode:** **Official Co-op** (shared live board, 2 attempts, team score) or **Competitive** (independent guesses, individual leaderboard).
   - **Decoy Cards:** `0` (Easy), `1` (Official Standard), or `2` (Expert).
   - **Writing Timer:** `Off`, `2 min`, `3 min`, or `5 min`.
3. Players can bookmark their **My Rejoin Link** (`/room/<CODE>/rejoin/<TOKEN>/`) in case they disconnect.

### 2. Writing Phase ✏️
Each player secretly receives 4 cards in a `2×2` clover (`NW / NE / SW / SE`). Across rounds in the same room, previously dealt cards are tracked so players get fresh cards.
- Write **one single-word clue** on each outer leaf (`N`, `E`, `S`, `W`).
- Clues cannot match any card word or simple plural/stem variant on your clover.
- Typed clues auto-save locally in `localStorage`, and submitted clues can be reopened via **Edit Clues** while others are still writing.

### 3. Guessing & Scoring 🔍
- **Official Co-op:** The clover owner watches silently (with optional secret solution peek) while teammates collaborate live via click, tap-to-swap, desktop drag-and-drop, or touch drag-and-drop, rotating cards 90° (`↺ / ↻` or `R` / `Shift+R`).
  - **Attempt 1:** Exact 4/4 match earns **6 points**! Otherwise exact cards lock in (`✓`) and wrong cards return to the pool.
  - **Attempt 2:** Earn **1 point** per exact card (max 4 points).
- **Competitive:** Everyone guesses privately on their own board (1 point per exact card) and compares scores on the leaderboard.

### 4. Final Scoreboard & Play Again 🏆
Share a Wordle-style summary via **Copy Results**, or click **Play Again** to return everyone to the lobby for the next round.

---

## Architecture & Operations

- `game/words.py` — 220 curated cards (880 strictly unique everyday single words).
- `game/game_logic.py` — Pure 4-way rotation math, stem/plural clue checks, evaluation, activity log, and team rank tiers.
- `game/views.py` — ETag/`304 Not Modified` polling, throttled `last_active` writes, lock-free healthy host checks, Co-op/Competitive endpoints, session rejoin, and `/api/cron/cleanup/` (secured with `CRON_SECRET`).
- `vercel.json` — Vercel Django config + daily cleanup schedule (`0 4 * * *` → `/api/cron/cleanup/`).
