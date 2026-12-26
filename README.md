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

## Features & How to Play

### 1. Daily Clover Challenge (`/daily/`) 🌟
- One shared puzzle every day (`45` curated hand-crafted puzzles), playable solo in 60 seconds with local streak tracking and a shareable emoji result card.

### 2. Lobby, QR Invites & Party Settings
1. Create a room and share the 6-letter code, invite link (`/?code=XXXXXX`), or scannable **QR code**.
2. Host controls:
   - **Mode:** **Official Co-op** (shared live board, 2 attempts, Ready consensus voting) or **Competitive** (independent guesses, individual leaderboard).
   - **Word Pack:** **Classic (220)**, **Pop Culture (40)**, **Food & Travel (40)**, **Family & Kids (40)**, or **Custom Words**.
   - **Decoy Cards:** `0` (Easy), `1` (Official Standard), or `2` (Expert).
   - **AI CloverBot Clovers:** Add `0`, `1`, or `2` extra bot-clued puzzles for solo or 2-player sessions.
   - **Writing Timer:** `Off`, `2 min`, `3 min`, or `5 min`.
3. Players can bookmark their **Rejoin Link** (`/room/<CODE>/rejoin/<TOKEN>/`), pass the host crown (`👑`), or leave cleanly at any time.

### 3. Tabletop Controls & Accessibility
- **Clue Spotlight:** Click any clue leaf to highlight its two edge words and dim unrelated cards.
- **Pre-rotate & Undo:** Spin cards directly in the pool (`↻`), place via click/tap-to-swap/drag/touch-drag, and undo moves (`↶ Undo` or `Ctrl+Z`).
- **Keyboard Shortcuts:** `1`–`6` selects pool cards, Arrow keys move slot focus, `R`/`Shift+R` rotates, `Delete`/`Backspace` removes, `Ctrl+Z` undoes.
- **Dark Mode & Sound:** Persistent light/dark theme toggle (`🌙 / ☀️`) and synthesized Web Audio chimes (`🔊 / 🔇`).
- **Session Stats:** Multi-round highlights (`Rounds`, `Best %`, `High Score`, `Perfect 6/6s`) across `Play Again` rounds with non-repeating card dealing.

### 4. Production Hardening
- Weak `ETag` / `304 Not Modified` polling, throttled `last_active` writes, lock-free healthy host checks, cache-backed `@rate_limit` protection on write endpoints, and daily room cleanup via `/api/cron/cleanup/`.
