"""Pure game logic for official cooperative and competitive So Clover! rules."""

import re

POSITIONS = ("nw", "ne", "sw", "se")
EDGES = ("n", "e", "s", "w")
DIR_INDEX = {"n": 0, "e": 1, "s": 2, "w": 3}


def get_rotation(card_entry):
    """Return clockwise rotation (0..3) from a card entry, supporting legacy 'flipped'."""
    if not isinstance(card_entry, dict):
        return 0
    if "rotation" in card_entry and card_entry["rotation"] is not None:
        return int(card_entry["rotation"]) % 4
    return 2 if card_entry.get("flipped") else 0


def word_at(card_entry, direction):
    """Return the word on a card facing the given edge direction ('n', 'e', 's', 'w')."""
    words = card_entry["words"]
    rot = get_rotation(card_entry)
    idx = (DIR_INDEX[direction] - rot) % 4
    return words[idx]


def get_edge_words(arrangement):
    """Return the two words along each outer edge ('n', 'e', 's', 'w') of a 2x2 clover."""
    nw, ne, sw, se = (arrangement[p] for p in POSITIONS)
    return {
        "n": [word_at(nw, "n"), word_at(ne, "n")],
        "e": [word_at(ne, "e"), word_at(se, "e")],
        "s": [word_at(sw, "s"), word_at(se, "s")],
        "w": [word_at(nw, "w"), word_at(sw, "w")],
    }


def all_clover_words(arrangement):
    """Return the uppercase set of all 16 words appearing on a clover's 4 cards."""
    out = set()
    for pos in POSITIONS:
        card = arrangement.get(pos) or {}
        for w in card.get("words", ()):
            out.add(str(w).strip().upper())
    return out


def normalize_stem(word):
    """Normalize a single word to an uppercase alphanumeric stem for conflict checks."""
    clean = re.sub(r"[^A-Z]", "", str(word).strip().upper())
    if len(clean) <= 3:
        return clean
    if clean.endswith("IES") and len(clean) > 4:
        return clean[:-3] + "Y"
    if clean.endswith(("CHES", "SHES", "XES", "ZES", "SES", "OES")) and len(clean) >= 5:
        return clean[:-2]
    if clean.endswith("S") and not clean.endswith("SS") and len(clean) > 4:
        return clean[:-1]
    if clean.endswith("ING") and len(clean) > 6:
        return clean[:-3]
    if clean.endswith("ED") and len(clean) > 5:
        return clean[:-2]
    return clean


def clue_conflicts_with_cards(clue, arrangement):
    """Return conflicting card word if clue matches a card word or its simple stem/plural."""
    raw = str(clue).strip().upper()
    alpha = re.sub(r"[^A-Z]", "", raw)
    clue_stem = normalize_stem(raw)
    for card_word in sorted(all_clover_words(arrangement)):
        card_alpha = re.sub(r"[^A-Z]", "", card_word)
        if raw == card_word or (alpha and alpha == card_alpha):
            return card_word
        card_stem = normalize_stem(card_word)
        if len(clue_stem) >= 4 and len(card_stem) >= 4 and clue_stem == card_stem:
            return card_word
    return None


def append_activity(clover, actor_name, text, pos=None):
    """Append a concise live-board activity item, capped at the most recent 8 events."""
    log = list(clover.activity_log or [])
    log.append(
        {
            "id": clover.board_version,
            "by": actor_name,
            "text": text,
            "pos": pos,
        }
    )
    clover.activity_log = log[-8:]


def empty_draft_board():
    """Return a blank 4-slot draft board."""
    return {pos: None for pos in POSITIONS}


def normalize_draft_board(draft_board):
    """Return a draft board dict guaranteed to have all 4 keys ('nw', 'ne', 'sw', 'se')."""
    src = draft_board if isinstance(draft_board, dict) else {}
    out = {}
    for pos in POSITIONS:
        entry = src.get(pos)
        if isinstance(entry, dict) and isinstance(entry.get("idx"), int):
            out[pos] = {
                "idx": entry["idx"],
                "rotation": get_rotation(entry),
                "locked": bool(entry.get("locked", False)),
                "pinned": bool(entry.get("pinned", False)),
                "by": str(entry.get("by", "")),
            }
        else:
            out[pos] = None
    return out


def evaluate_arrangement(candidate, correct_arrangement):
    """Compare a candidate board against the true clover arrangement.

    A position is correct only when BOTH the card index AND rotation (0..3) match.
    Returns (correct_positions, wrong_positions) in POSITIONS order.
    """
    correct_positions = []
    wrong_positions = []
    for pos in POSITIONS:
        cand = candidate.get(pos)
        truth = correct_arrangement[pos]
        cand_idx = cand.get("idx") if isinstance(cand, dict) else None
        if (
            cand_idx == truth["card_idx"]
            and get_rotation(cand) == get_rotation(truth)
        ):
            correct_positions.append(pos)
        else:
            wrong_positions.append(pos)
    return correct_positions, wrong_positions


def compute_team_rank(score, max_score):
    """Return the cooperative team rank tier for the final score."""
    if max_score <= 0:
        percent = 0
    else:
        percent = round(score * 100 / max_score)

    if percent >= 95:
        return {
            "title": "Legendary Telepaths",
            "emoji": "🍀✨",
            "description": "Uncanny shared minds — virtually flawless across every clover!",
            "percent": percent,
        }
    if percent >= 80:
        return {
            "title": "Clover Masters",
            "emoji": "🌟",
            "description": "Sharp clues and spot-on teamwork from start to finish.",
            "percent": percent,
        }
    if percent >= 65:
        return {
            "title": "Sharp Minds",
            "emoji": "🧠",
            "description": "Solid connections! Most cards clicked right into place.",
            "percent": percent,
        }
    if percent >= 45:
        return {
            "title": "Growing Sprouts",
            "emoji": "🌱",
            "description": "A few tricky pairings, with plenty of room to grow.",
            "percent": percent,
        }
    return {
        "title": "Wild Weeds",
        "emoji": "🌿",
        "description": "Chaos reigned at the table — shuffle up and try another round!",
        "percent": percent,
    }
