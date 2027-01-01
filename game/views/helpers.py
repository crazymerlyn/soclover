"""Shared room, player, presence, and cooperative-board helpers."""

import datetime
import json
import secrets

from django.db import transaction
from django.db.models import Max
from django.http import Http404, JsonResponse
from django.utils import timezone

from ..game_logic import (
    POSITIONS,
    append_activity,
    empty_draft_board,
    evaluate_arrangement,
    get_rotation,
)
from ..models import Clover, Guess, HOST_TIMEOUT_SECONDS, Player, Room

_csprng = secrets.SystemRandom()
LAST_ACTIVE_THROTTLE_SECONDS = 5
ONLINE_THRESHOLD_SECONDS = 25
ALLOWED_REACTIONS = ("😂", "🤯", "👏", "🔥", "🍀")


def ensure_session(request, room_code=None):
    sk = request.session.get("_player_id")
    if not sk:
        sk = secrets.token_hex(16)
        request.session["_player_id"] = sk
    if room_code:
        code = room_code.upper()
        room_sessions = dict(request.session.get("room_sessions") or {})
        if code not in room_sessions:
            room_sessions[code] = sk
            request.session["room_sessions"] = room_sessions
            request.session.modified = True
        return room_sessions[code]
    return sk


def get_player(request, room):
    room_sessions = request.session.get("room_sessions")
    sk = None
    if isinstance(room_sessions, dict):
        sk = room_sessions.get(room.code)
    if not sk:
        sk = request.session.get("_player_id")
    if not sk:
        return None
    return Player.objects.filter(room=room, session_key=sk, is_bot=False).first()


def parse_json_body(request, allow_empty=False):
    raw = request.body
    if allow_empty and not raw:
        return {}, None
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
        return None, JsonResponse({"error": "Invalid JSON."}, status=400)
    if not isinstance(body, dict):
        return None, JsonResponse({"error": "JSON body must be an object."}, status=400)
    return body, None


def get_room_or_json404(code):
    try:
        return Room.objects.get(code=code.upper())
    except Room.DoesNotExist:
        raise Http404("Room not found.")


def clover_players_list(room):
    """Return ordered list of players who have a Clover in the current round."""
    return list(
        room.players.filter(clover__isnull=False)
        .select_related("clover")
        .order_by("order")
    )


def eligible_coop_guessers(room, owner):
    """Return ordered list of human player IDs eligible to vote/guess on `owner`'s clover."""
    humans = list(room.players.filter(is_bot=False).order_by("order"))
    is_solo = len(humans) == 1
    return [
        p.id
        for p in humans
        if p.id != owner.id or is_solo or owner.is_bot
    ]


def players_list(
    room,
    include_submitted=False,
    include_guess_submitted=None,
    include_rejoin_tokens=False,
):
    qs = room.players.select_related("clover").order_by("order")
    online_cutoff = timezone.now() - datetime.timedelta(seconds=ONLINE_THRESHOLD_SECONDS)
    guess_map = {}
    if include_guess_submitted is not None:
        guess_map = dict(
            Guess.objects.filter(
                guesser__room=room, clover=include_guess_submitted
            ).values_list("guesser_id", "submitted")
        )

    out = []
    for p in qs:
        try:
            clover = p.clover
        except Clover.DoesNotExist:
            clover = None
        d = {
            "id": p.id,
            "name": p.name,
            "is_host": p.is_host,
            "is_visitor": p.is_visitor,
            "is_bot": p.is_bot,
            "is_online": True if p.is_bot else (p.last_active >= online_cutoff),
            "score": p.score,
            "clover_resolved": clover.resolved if clover else False,
            "clover_score": clover.score if clover else 0,
        }
        if include_submitted:
            d["clues_submitted"] = clover.clues_submitted if clover else False
        if include_guess_submitted is not None:
            d["guess_submitted"] = guess_map.get(p.id, False)
        if include_rejoin_tokens and not p.is_bot:
            d["rejoin_token"] = p.ensure_rejoin_token()
        out.append(d)
    return out


def _maybe_handover_host(room, player):
    """Transfer host role only when host is missing or inactive past timeout (never to bots)."""
    now = timezone.now()
    cutoff = now - datetime.timedelta(seconds=HOST_TIMEOUT_SECONDS)

    current_host = room.players.filter(is_host=True, is_bot=False).first()
    if current_host is not None and current_host.last_active >= cutoff:
        return

    with transaction.atomic():
        locked_host = (
            Player.objects.select_for_update()
            .filter(room=room, is_host=True, is_bot=False)
            .first()
        )
        if locked_host is None:
            next_host = (
                Player.objects.select_for_update()
                .filter(room=room, is_bot=False)
                .order_by("is_visitor", "order", "joined_at")
                .first()
            )
            if next_host:
                next_host.is_host = True
                next_host.save(update_fields=["is_host"])
                player.refresh_from_db()
            return

        if locked_host.last_active < cutoff:
            next_host = (
                Player.objects.select_for_update()
                .filter(room=room, is_bot=False, last_active__gt=cutoff)
                .exclude(id=locked_host.id)
                .order_by("is_visitor", "order", "joined_at")
                .first()
            )
            if next_host:
                locked_host.is_host = False
                locked_host.save(update_fields=["is_host"])
                next_host.is_host = True
                next_host.save(update_fields=["is_host"])
                player.refresh_from_db()


def _deal_decoy_indices(room, clover, deck):
    """Pick room.decoy_count decoy card indices from the room's deck."""
    decoy_count = max(0, int(room.decoy_count))
    if decoy_count == 0:
        return []

    arrangement = clover.data["arrangement"]
    own_indices = {arrangement[pos]["card_idx"] for pos in POSITIONS}

    room_used_indices = set(own_indices)
    for other_clover in Clover.objects.filter(player__room=room).exclude(id=clover.id):
        other_arr = (other_clover.data or {}).get("arrangement") or {}
        for pos in POSITIONS:
            entry = other_arr.get(pos)
            if isinstance(entry, dict) and isinstance(entry.get("card_idx"), int):
                room_used_indices.add(entry["card_idx"])

    pool = [i for i in range(len(deck)) if i not in room_used_indices]
    if len(pool) < decoy_count:
        pool = [i for i in range(len(deck)) if i not in own_indices]
    if len(pool) < decoy_count:
        return []
    return _csprng.sample(pool, decoy_count)


def _record_round_history(room):
    """Record completed round metrics into room.session_history once per round_number."""
    history = list(room.session_history or [])
    if any(h.get("round") == room.round_number for h in history):
        return

    clover_players = clover_players_list(room)
    if not clover_players:
        return

    if room.game_mode == Room.MODE_COMPETITIVE:
        humans = list(room.players.filter(is_bot=False))
        top = room.players.filter(is_bot=False).order_by("-score", "order").first()
        team_score = top.score if top else 0
        bot_clovers = sum(1 for p in clover_players if p.is_bot)
        human_clovers = len(clover_players) - bot_clovers
        guessable_clovers = (
            (max(0, human_clovers - 1) if len(humans) > 1 else human_clovers)
            + bot_clovers
        )
        max_score = guessable_clovers * 4
        perfect_clovers = 0
        winner = top.name if top else ""
    else:
        team_score = sum(p.clover.score for p in clover_players)
        max_score = len(clover_players) * 6
        perfect_clovers = sum(1 for p in clover_players if p.clover.score == 6)
        winner = ""

    percent = round(team_score * 100 / max_score) if max_score > 0 else 0
    history.append(
        {
            "round": room.round_number,
            "mode": room.game_mode,
            "team_score": team_score,
            "max_score": max_score,
            "percent": percent,
            "perfect_clovers": perfect_clovers,
            "winner": winner,
        }
    )
    room.session_history = history[-20:]
    room.save(update_fields=["session_history"])


def _session_stats(room):
    history = list(room.session_history or [])
    return {
        "rounds_played": len(history),
        "best_percent": max((h.get("percent", 0) for h in history), default=0),
        "best_score": max((h.get("team_score", 0) for h in history), default=0),
        "total_perfect_clovers": sum(h.get("perfect_clovers", 0) for h in history),
        "history": history[-5:],
    }


def _validate_candidate_arrangement(
    source_arr, dealt_indices, current_draft=None, actor_name=""
):
    """Validate and normalize a 4-card candidate board. Returns (candidate, error_response)."""
    candidate = {}
    seen_indices = set()

    for pos in POSITIONS:
        entry = source_arr.get(pos) if isinstance(source_arr, dict) else None
        if (
            not isinstance(entry, dict)
            or isinstance(entry.get("idx"), bool)
            or not isinstance(entry.get("idx"), int)
        ):
            return None, JsonResponse(
                {"error": "All four card slots must be filled."}, status=400
            )
        idx = entry["idx"]
        if idx not in dealt_indices:
            return None, JsonResponse({"error": "Invalid card in guess."}, status=400)
        if idx in seen_indices:
            return None, JsonResponse(
                {"error": "Duplicate card in arrangement."}, status=400
            )
        seen_indices.add(idx)

        rot = get_rotation(entry)
        locked_slot = current_draft.get(pos) if current_draft else None
        if locked_slot and locked_slot.get("locked"):
            if idx != locked_slot["idx"] or rot != locked_slot["rotation"]:
                return None, JsonResponse(
                    {"error": f"Slot {pos.upper()} is locked from Attempt 1."},
                    status=400,
                )

        candidate[pos] = {
            "idx": idx,
            "rotation": rot,
            "locked": bool(locked_slot and locked_slot.get("locked")),
            "pinned": False,
            "by": str(entry.get("by") or (locked_slot or {}).get("by") or actor_name),
        }
    return candidate, None


def _apply_coop_guess(room, clover, candidate, actor_name):
    """Evaluate a Co-op board arrangement and advance Attempt 1 -> Attempt 2 or Scoring."""
    correct_positions, wrong_positions = evaluate_arrangement(
        candidate, clover.data["arrangement"]
    )
    attempt_just_played = clover.attempt

    history = list(clover.attempt_history or [])
    history.append(
        {
            "attempt": attempt_just_played,
            "submitted_by": actor_name,
            "board": {
                pos: {
                    "idx": candidate[pos]["idx"],
                    "rotation": candidate[pos]["rotation"],
                }
                for pos in POSITIONS
            },
            "correct_positions": correct_positions,
            "wrong_positions": wrong_positions,
        }
    )
    clover.attempt_history = history
    clover.ready_voters = []

    if attempt_just_played == 1:
        if len(correct_positions) == 4:
            clover.score = 6
            clover.resolved = True
            for pos in POSITIONS:
                candidate[pos]["locked"] = True
                candidate[pos]["pinned"] = False
            clover.draft_board = candidate
            room.status = Room.STATUS_SCORING
            room.save(update_fields=["status"])
            act_msg = "solved all 4 on Attempt 1 (6/6)!"
        else:
            next_board = empty_draft_board()
            for pos in correct_positions:
                entry = candidate[pos]
                entry["locked"] = True
                entry["pinned"] = False
                next_board[pos] = entry
            clover.draft_board = next_board
            clover.attempt = 2
            act_msg = f"submitted Attempt 1 ({len(correct_positions)}/4 locked)"
    else:
        clover.score = len(correct_positions)
        clover.resolved = True
        for pos in POSITIONS:
            candidate[pos]["locked"] = pos in correct_positions
            candidate[pos]["pinned"] = False
        clover.draft_board = candidate
        room.status = Room.STATUS_SCORING
        room.save(update_fields=["status"])
        act_msg = f"submitted Attempt 2 ({clover.score}/4)"

    clover.board_version += 1
    append_activity(clover, actor_name, act_msg)
    clover.save(
        update_fields=[
            "attempt_history",
            "draft_board",
            "attempt",
            "score",
            "resolved",
            "board_version",
            "activity_log",
            "ready_voters",
        ]
    )

    return {
        "attempt": attempt_just_played,
        "next_attempt": clover.attempt,
        "resolved": clover.resolved,
        "score": clover.score,
        "correct_positions": correct_positions,
        "wrong_positions": wrong_positions,
        "draft_board": clover.draft_board,
        "board_version": clover.board_version,
        "activity_log": clover.activity_log,
    }


def _maybe_complete_competitive_turn(room, remaining_clovers=None):
    if (
        room.game_mode != Room.MODE_COMPETITIVE
        or room.status != Room.STATUS_GUESSING
    ):
        return
    if remaining_clovers is None:
        remaining_clovers = clover_players_list(room)
    if not remaining_clovers or room.current_clover_index >= len(remaining_clovers):
        return
    cur_owner = remaining_clovers[room.current_clover_index]
    cur_clover = cur_owner.clover
    if cur_clover.resolved:
        return
    total_g = len(eligible_coop_guessers(room, cur_owner))
    if (
        total_g > 0
        and Guess.objects.filter(clover=cur_clover, submitted=True).count() >= total_g
    ):
        cur_clover.score = (
            Guess.objects.filter(clover=cur_clover, submitted=True)
            .aggregate(Max("score"))["score__max"]
            or 0
        )
        cur_clover.resolved = True
        cur_clover.save(update_fields=["score", "resolved"])
        room.status = Room.STATUS_SCORING
        room.save(update_fields=["status"])


def _remove_player_from_room(room, player_to_remove):
    """Remove a human player from `room` cleanly, preserving host and turn invariants."""
    was_host = player_to_remove.is_host
    clover_players_before = clover_players_list(room)
    removed_clover_idx = next(
        (i for i, cp in enumerate(clover_players_before) if cp.id == player_to_remove.id),
        None,
    )

    player_to_remove.delete()

    remaining_players = list(room.players.order_by("order"))
    for i, p in enumerate(remaining_players):
        if p.order != i:
            p.order = i
            p.save(update_fields=["order"])

    remaining_humans = [p for p in remaining_players if not p.is_bot]
    if was_host and remaining_humans:
        new_host = remaining_humans[0]
        new_host.is_host = True
        new_host.save(update_fields=["is_host"])

    if not remaining_humans and room.status != Room.STATUS_LOBBY:
        room.status = Room.STATUS_FINISHED
        room.save(update_fields=["status"])
        _record_round_history(room)
        return

    remaining_clovers = clover_players_list(room)
    if removed_clover_idx is None:
        _maybe_complete_competitive_turn(room, remaining_clovers)
        return

    if room.status != Room.STATUS_LOBBY and len(remaining_clovers) == 0:
        room.status = Room.STATUS_FINISHED
        room.save(update_fields=["status"])
        _record_round_history(room)
        return

    if room.status == Room.STATUS_WRITING:
        if all(p.clover.clues_submitted for p in remaining_clovers):
            room.status = Room.STATUS_GUESSING
            room.current_clover_index = 0
            room.save(update_fields=["status", "current_clover_index"])

    elif room.status in (Room.STATUS_GUESSING, Room.STATUS_SCORING):
        if room.current_clover_index == removed_clover_idx:
            if room.current_clover_index >= len(remaining_clovers):
                room.status = Room.STATUS_FINISHED
                room.save(update_fields=["status"])
                _record_round_history(room)
            else:
                next_clover_obj = remaining_clovers[room.current_clover_index].clover
                room.status = (
                    Room.STATUS_SCORING
                    if next_clover_obj.resolved
                    else Room.STATUS_GUESSING
                )
                room.save(update_fields=["status", "current_clover_index"])
        elif room.current_clover_index > removed_clover_idx:
            room.current_clover_index = max(0, room.current_clover_index - 1)
            room.save(update_fields=["current_clover_index"])
        _maybe_complete_competitive_turn(room, remaining_clovers)
