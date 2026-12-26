# 🍀 So Clover Online

An online cooperative implementation of the **So Clover!** board game built with Django + vanilla JavaScript, ready for local play or Vercel + PostgreSQL deployment.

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

For local multiplayer on the same network:
```bash
python manage.py runserver 0.0.0.0:8000
```

---

## How to Play (Official Cooperative Rules)

### 1. Lobby & Setup
1. One player creates a room and shares the 6-letter room code or invite link (`/?code=XXXXXX`).
2. The host selects the difficulty (**0, 1, or 2 decoy cards**; 1 decoy is official standard).
3. Any player clicks **Start Game** (supports 2–8 players, plus solo practice).

### 2. Writing Phase ✏️
Each player secretly receives a **4-leaf clover** board with 4 randomly oriented keyword cards in the `NW / NE / SW / SE` slots. Each card has 4 unrelated words on its edges.

- Write **one single-word clue** on each outer leaf (`N`, `E`, `S`, `W`) linking the two words facing that edge.
- You cannot use any word printed on your 4 cards as a clue.
- Once everyone submits, guessing begins!

### 3. Collaborative Guessing Phase 🔍
Take turns solving each player's clover together:
1. The clover's owner is the **Spectator** (stays silent and watches the live board; can optionally peek at their own solution).
2. Everyone else collaborates on the **shared live board** using the 4 clue words and the shuffled card pool (`4` real cards + `0/1/2` decoys).
3. **Click** or **drag & drop** cards onto slots, swap cards between slots, and rotate any unlocked card **90°** (`↺ / ↻` buttons or `R` / `Shift+R`).
4. **Attempt 1:** Solve all 4 cards and rotations on the first try to earn the full **6 points**! If not, exact cards lock in place (`✓`) and wrong cards return to the pool.
5. **Attempt 2:** Fix the remaining slots to earn **1 point** per exact card (max 4 points).

### 4. Team Score & Play Again 🏆
After all clovers are solved, compare your **Team Score** (`max = 6 × number of clovers`) and see your team rank. The host can click **Play Again** to return everyone (including late-joining visitors) to the lobby for another round.

---

## Architecture

```
soclover/
├── manage.py
├── requirements.txt
├── setup.sh
├── vercel.json
├── soclover/               ← Django project config & WSGI
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py
└── game/
    ├── game_logic.py       ← Pure 4-way rotation, evaluation & team rank logic
    ├── models.py           ← Room, Player, Clover, Guess (legacy)
    ├── views.py            ← Pages & JSON API endpoints
    ├── urls.py
    ├── words.py            ← 160 cards (640 unique unrelated words)
    ├── tests.py
    ├── static/game/
    │   ├── soclover.css    ← Tabletop 4-leaf clover styling
    │   └── game.js         ← Polling, drag/drop, rotation & co-op board sync
    └── templates/game/
        ├── base.html
        ├── home.html
        ├── lobby.html
        └── game.html
```
