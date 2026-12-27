"""Blind-solver verified So Clover! puzzles for Daily Challenge & AI CloverBot."""

import datetime
import json
import random
from pathlib import Path

from .game_logic import POSITIONS, get_edge_words

DAILY_EPOCH = datetime.date(2026, 1, 1)
_PUZZLES_PATH = Path(__file__).resolve().parent / "data" / "daily_puzzles.json"


def _rot_words(n, e, s, w, rotation):
    """Return base (top, right, bottom, left) words so that at `rotation` they face N, E, S, W."""
    target = [n, e, s, w]
    return [target[(k + rotation) % 4] for k in range(4)]


def _make_puzzle(pid, title, nw, ne, sw, se, decoy, clues):
    """Build a verified puzzle dict where nw/ne/sw/se are (n_word, e_word, s_word, w_word, rot)."""
    return {
        "id": pid,
        "title": title,
        "cards": {
            "nw": {"card_idx": 0, "words": _rot_words(*nw), "rotation": nw[4]},
            "ne": {"card_idx": 1, "words": _rot_words(*ne), "rotation": ne[4]},
            "sw": {"card_idx": 2, "words": _rot_words(*sw), "rotation": sw[4]},
            "se": {"card_idx": 3, "words": _rot_words(*se), "rotation": se[4]},
        },
        "decoy": list(decoy),
        "clues": dict(clues),
    }


def _load_daily_puzzles():
    with _PUZZLES_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


DAILY_PUZZLES = _load_daily_puzzles()


def get_daily_puzzle(target_date=None):
    """Return deterministic daily puzzle data for the given date (defaults to UTC today)."""
    if target_date is None:
        target_date = datetime.datetime.now(datetime.timezone.utc).date()
    days_since = (target_date - DAILY_EPOCH).days
    idx = days_since % len(DAILY_PUZZLES)
    puzzle = DAILY_PUZZLES[idx]

    pool_cards = [
        {"idx": puzzle["cards"][pos]["card_idx"], "words": list(puzzle["cards"][pos]["words"])}
        for pos in POSITIONS
    ]
    pool_cards.append({"idx": 4, "words": list(puzzle["decoy"])})

    rng = random.Random(f"soclover-daily-{target_date.isoformat()}")
    rng.shuffle(pool_cards)

    return {
        "date_str": target_date.isoformat(),
        "puzzle_number": max(1, days_since + 1),
        "puzzle": puzzle,
        "arrangement": puzzle["cards"],
        "edges": get_edge_words(puzzle["cards"]),
        "pool_cards": pool_cards,
    }


def build_bot_clover_data(puzzle):
    """Build Clover.data JSON payload from a verified DAILY_PUZZLES entry."""
    pool_cards = [
        {"idx": puzzle["cards"][pos]["card_idx"], "words": list(puzzle["cards"][pos]["words"])}
        for pos in POSITIONS
    ]
    pool_cards.append({"idx": 4, "words": list(puzzle["decoy"])})
    rng = random.Random()
    rng.shuffle(pool_cards)
    return {
        "arrangement": {pos: dict(puzzle["cards"][pos]) for pos in POSITIONS},
        "clues": dict(puzzle["clues"]),
        "cards": pool_cards,
        "puzzle_id": puzzle["id"],
    }
