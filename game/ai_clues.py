"""Optional LLM-powered AI CloverBot clue generator using stdlib HTTP."""

import json
import logging
import os
import secrets
import urllib.error
import urllib.request

from .game_logic import POSITIONS, clue_conflicts_with_cards, get_edge_words

logger = logging.getLogger(__name__)
_csprng = secrets.SystemRandom()


def _resolve_llm_config():
    """Return (api_key, endpoint_url, model) or None when no API key is configured."""
    gateway_key = os.environ.get("AI_GATEWAY_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    override_url = os.environ.get("AI_CLOVER_BASE_URL", "").strip()

    if gateway_key:
        endpoint = override_url or "https://ai-gateway.vercel.sh/v1/chat/completions"
        model = os.environ.get("AI_CLOVER_MODEL", "openai/gpt-4o-mini").strip()
        return gateway_key, endpoint, model

    if openai_key:
        endpoint = override_url or "https://api.openai.com/v1/chat/completions"
        model = os.environ.get("AI_CLOVER_MODEL", "gpt-4o-mini").strip()
        return openai_key, endpoint, model

    return None


def _parse_clues_json(raw_text):
    """Extract {'n','e','s','w'} from model response content."""
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        return None
    out = {}
    for edge in ("n", "e", "s", "w"):
        val = str(parsed.get(edge, "")).strip().upper()
        if not val or len(val) > 30 or any(ch.isspace() for ch in val):
            return None
        out[edge] = val
    return out


def generate_ai_clover_for_deck(deck, excluded_indices, decoy_count=1, timeout=8):
    """Deal 4 cards (+ decoys) from `deck` and generate 4 single-word clues via LLM.

    Returns `(clover_data, dealt_indices_list)` or `None` if no LLM key is configured,
    the API call fails, or generated clues fail rule validation.
    """
    cfg = _resolve_llm_config()
    if cfg is None:
        return None

    api_key, endpoint, model = cfg
    decoy_count = max(0, int(decoy_count))
    needed = 4 + decoy_count
    excluded = set(excluded_indices or ())
    available = [i for i in range(len(deck)) if i not in excluded]
    if len(available) < needed:
        return None

    chosen = _csprng.sample(available, needed)
    clover_indices = chosen[:4]
    decoy_indices = chosen[4:]

    arrangement = {}
    for pos, card_idx in zip(POSITIONS, clover_indices):
        arrangement[pos] = {
            "words": list(deck[card_idx]),
            "rotation": _csprng.choice((0, 1, 2, 3)),
            "card_idx": card_idx,
        }

    edges = get_edge_words(arrangement)
    prompt = (
        "You are playing the cooperative word board game So Clover!.\n"
        "Give exactly one single uppercase English word clue (no spaces, hyphens, or punctuation, max 20 chars) "
        "for each of the 4 edges so players can connect the pair of words on that edge.\n"
        "Rule: a clue MUST NOT match or share an obvious stem/plural with ANY of the 16 card words.\n"
        f"North pair: {edges['n'][0]} + {edges['n'][1]}\n"
        f"East pair: {edges['e'][0]} + {edges['e'][1]}\n"
        f"South pair: {edges['s'][0]} + {edges['s'][1]}\n"
        f"West pair: {edges['w'][0]} + {edges['w'][1]}\n"
        'Respond ONLY with JSON object: {"n":"WORD","e":"WORD","s":"WORD","w":"WORD"}.'
    )

    payload = json.dumps(
        {
            "model": model,
            "temperature": 0.6,
            "messages": [
                {"role": "system", "content": "Return valid JSON only."},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        clues = _parse_clues_json(content)
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("AI clue generation fallback to curated puzzle: %s", exc)
        return None

    if not clues:
        logger.warning("AI clue generation returned invalid clue schema; falling back.")
        return None

    for v in clues.values():
        if clue_conflicts_with_cards(v, arrangement):
            logger.warning("AI clue %r conflicted with card words; falling back.", v)
            return None

    pool_cards = [
        {"idx": arrangement[pos]["card_idx"], "words": list(arrangement[pos]["words"])}
        for pos in POSITIONS
    ]
    for di in decoy_indices:
        pool_cards.append({"idx": di, "words": list(deck[di])})
    _csprng.shuffle(pool_cards)

    return (
        {
            "arrangement": arrangement,
            "clues": clues,
            "cards": pool_cards,
            "ai_generated": True,
        },
        chosen,
    )
