import datetime
import hashlib
import json
import os
import re
import secrets

import segno
from django.db import transaction
from django.db.models import Max
from django.http import Http404, HttpResponseNotModified, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .daily_puzzles import DAILY_PUZZLES, build_bot_clover_data, get_daily_puzzle
from .game_logic import (
    POSITIONS,
    append_activity,
    clue_conflicts_with_cards,
    compute_team_rank,
    empty_draft_board,
    evaluate_arrangement,
    get_edge_words,
    get_rotation,
    normalize_draft_board,
)
from .models import (
    ALLOWED_AI_CLOVERS,
    ALLOWED_DECOY_COUNTS,
    ALLOWED_MODES,
    ALLOWED_TIMERS,
    ALLOWED_WORD_PACKS,
    HOST_TIMEOUT_SECONDS,
    MAX_PLAYERS,
    Clover,
    Guess,
    Player,
    Room,
    create_room_with_retry,
    generate_rejoin_token,
)
from .ratelimit import rate_limit
from .words import WORD_PACK_LABELS, build_custom_deck, get_deck_for_room

_csprng = secrets.SystemRandom()
LAST_ACTIVE_THROTTLE_SECONDS = 5


# ─────────────────────────── helpers ────────────────────────────────────────


def ensure_session(request):
    sk = request.session.get("_player_id")
    if not sk:
        sk = secrets.token_hex(16)
        request.session["_player_id"] = sk
    return sk


def get_player(request, room):
    sk = request.session.get("_player_id")
    if not sk:
        return None
    return Player.objects.filter(room=room, session_key=sk, is_bot=False).first()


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
        top = room.players.filter(is_bot=False).order_by("-score", "order").first()
        team_score = top.score if top else 0
        max_score = len(clover_players) * 4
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
            clover.draft_board = candidate
            room.status = Room.STATUS_SCORING
            room.save(update_fields=["status"])
            act_msg = "solved all 4 on Attempt 1 (6/6)!"
        else:
            next_board = empty_draft_board()
            for pos in correct_positions:
                entry = candidate[pos]
                entry["locked"] = True
                next_board[pos] = entry
            clover.draft_board = next_board
            clover.attempt = 2
            act_msg = f"submitted Attempt 1 ({len(correct_positions)}/4 locked)"
    else:
        clover.score = len(correct_positions)
        clover.resolved = True
        for pos in POSITIONS:
            candidate[pos]["locked"] = pos in correct_positions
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

    if removed_clover_idx is None:
        if (
            room.game_mode == Room.MODE_COMPETITIVE
            and room.status == Room.STATUS_GUESSING
        ):
            remaining_clovers = clover_players_list(room)
            if remaining_clovers and room.current_clover_index < len(remaining_clovers):
                cur_owner = remaining_clovers[room.current_clover_index]
                cur_clover = cur_owner.clover
                total_g = sum(
                    1
                    for p in remaining_humans
                    if p.id != cur_owner.id and not p.is_visitor
                )
                if (
                    total_g > 0
                    and Guess.objects.filter(clover=cur_clover, submitted=True).count() >= total_g
                ):
                    cur_clover.resolved = True
                    cur_clover.save(update_fields=["resolved"])
                    room.status = Room.STATUS_SCORING
                    room.save(update_fields=["status"])
        return

    remaining_clovers = clover_players_list(room)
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


# ─────────────────────────── page views ─────────────────────────────────────


@rate_limit("home_post", limit=20, window_seconds=300, html=True, methods=("POST",))
def home(request):
    error = None
    if request.method == "POST":
        action = request.POST.get("action")
        player_name = request.POST.get("name", "").strip()[:50]

        if not player_name:
            error = "Please enter your name."
        else:
            sk = ensure_session(request)

            if action == "create":
                try:
                    room = create_room_with_retry()
                except RuntimeError:
                    return render(
                        request,
                        "game/home.html",
                        {
                            "error": "Could not create room. Please try again.",
                            "max_players": MAX_PLAYERS,
                            "code_preset": "",
                        },
                    )
                Player.objects.create(
                    room=room,
                    name=player_name,
                    session_key=sk,
                    rejoin_token=generate_rejoin_token(),
                    is_host=True,
                    order=0,
                )
                return redirect("lobby", code=room.code)

            elif action == "join":
                code = request.POST.get("code", "").strip().upper()
                room = Room.objects.filter(code=code).first()
                if not room:
                    error = "Room not found. Check the code and try again."
                elif room.status == Room.STATUS_FINISHED:
                    error = "That game has already ended."
                else:
                    with transaction.atomic():
                        locked_room = Room.objects.select_for_update().get(id=room.id)
                        existing_by_name = locked_room.players.filter(
                            name__iexact=player_name, is_bot=False
                        ).first()
                        existing_by_session = locked_room.players.filter(
                            session_key=sk, is_bot=False
                        ).first()

                        if existing_by_name and existing_by_name.session_key != sk:
                            error = (
                                "That name is already taken in this room. "
                                "Please choose another name."
                            )
                        elif existing_by_session:
                            if existing_by_session.name != player_name:
                                existing_by_session.name = player_name
                                existing_by_session.save(update_fields=["name"])
                            dest = (
                                "lobby"
                                if locked_room.status == Room.STATUS_LOBBY
                                else "game_view"
                            )
                            return redirect(dest, code=locked_room.code)
                        elif locked_room.players.filter(is_bot=False).count() >= MAX_PLAYERS:
                            error = f"Room is full (max {MAX_PLAYERS} players)."
                        else:
                            is_visitor = locked_room.status != Room.STATUS_LOBBY
                            max_order = locked_room.players.aggregate(
                                max_order=Max("order")
                            )["max_order"]
                            next_order = (max_order + 1) if max_order is not None else 0
                            Player.objects.create(
                                room=locked_room,
                                name=player_name,
                                session_key=sk,
                                rejoin_token=generate_rejoin_token(),
                                is_host=False,
                                is_visitor=is_visitor,
                                order=next_order,
                            )
                            dest = (
                                "lobby"
                                if locked_room.status == Room.STATUS_LOBBY
                                else "game_view"
                            )
                            return redirect(dest, code=locked_room.code)

    code_preset = request.GET.get("code", "").strip().upper()
    return render(
        request,
        "game/home.html",
        {
            "error": error,
            "max_players": MAX_PLAYERS,
            "code_preset": code_preset,
        },
    )


def lobby(request, code):
    code = code.upper()
    try:
        room = get_room_or_json404(code)
    except Http404:
        return redirect("home")
    player = get_player(request, room)

    if not player:
        return redirect(f"{reverse('home')}?code={code}")
    if room.status != Room.STATUS_LOBBY:
        return redirect("game_view", code=code)

    player.ensure_rejoin_token()
    invite_url = request.build_absolute_uri(f"{reverse('home')}?code={room.code}")
    qr_svg = segno.make(invite_url, error="m").svg_inline(
        scale=4, border=2, dark="#144d2a", light="#ffffff"
    )
    return render(
        request,
        "game/lobby.html",
        {
            "room": room,
            "player": player,
            "invite_url": invite_url,
            "qr_svg": qr_svg,
            "word_pack_labels": WORD_PACK_LABELS,
        },
    )


def game_view(request, code):
    code = code.upper()
    try:
        room = get_room_or_json404(code)
    except Http404:
        return redirect("home")
    player = get_player(request, room)

    if not player:
        return redirect(f"{reverse('home')}?code={code}")
    if room.status == Room.STATUS_LOBBY:
        return redirect("lobby", code=code)

    player.ensure_rejoin_token()
    return render(request, "game/game.html", {"room": room, "player": player})


def rejoin_player(request, code, token):
    code = code.upper()
    if not token:
        return redirect("home")
    player = (
        Player.objects.select_related("room")
        .filter(room__code=code, rejoin_token=token, is_bot=False)
        .first()
    )
    if not player:
        return redirect(f"{reverse('home')}?code={code}")

    request.session["_player_id"] = player.session_key
    request.session.modified = True
    Player.objects.filter(id=player.id).update(last_active=timezone.now())
    dest = "lobby" if player.room.status == Room.STATUS_LOBBY else "game_view"
    return redirect(dest, code=player.room.code)


def daily_view(request):
    return render(request, "game/daily.html")


# ─────────────────────────── Daily Challenge APIs ───────────────────────────


def _parse_daily_date(raw_date):
    today = timezone.now().date()
    if not raw_date:
        return today
    try:
        parsed = datetime.date.fromisoformat(str(raw_date).strip())
    except ValueError:
        return None
    if parsed > today:
        return today
    return parsed


@require_GET
def daily_today(request):
    target_date = _parse_daily_date(request.GET.get("date"))
    if target_date is None:
        return JsonResponse({"error": "Invalid date format."}, status=400)
    daily = get_daily_puzzle(target_date)
    return JsonResponse(
        {
            "date": daily["date_str"],
            "puzzle_number": daily["puzzle_number"],
            "title": daily["puzzle"]["title"],
            "clues": daily["puzzle"]["clues"],
            "cards": daily["pool_cards"],
        }
    )


@require_POST
@rate_limit("daily_check", limit=30, window_seconds=60)
def daily_check(request):
    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    target_date = _parse_daily_date(body.get("date"))
    if target_date is None:
        return JsonResponse({"error": "Invalid date."}, status=400)

    attempt = body.get("attempt", 1)
    if attempt not in (1, 2):
        return JsonResponse({"error": "Attempt must be 1 or 2."}, status=400)

    daily = get_daily_puzzle(target_date)
    dealt_indices = {c["idx"] for c in daily["pool_cards"]}
    candidate, err_resp = _validate_candidate_arrangement(
        body.get("arrangement"), dealt_indices
    )
    if err_resp is not None:
        return err_resp

    correct_positions, wrong_positions = evaluate_arrangement(
        candidate, daily["arrangement"]
    )
    if attempt == 1:
        if len(correct_positions) == 4:
            return JsonResponse(
                {
                    "success": True,
                    "resolved": True,
                    "score": 6,
                    "correct_positions": correct_positions,
                    "wrong_positions": wrong_positions,
                    "solution": {
                        "arrangement": daily["arrangement"],
                        "edges": daily["edges"],
                    },
                }
            )
        return JsonResponse(
            {
                "success": True,
                "resolved": False,
                "score": 0,
                "correct_positions": correct_positions,
                "wrong_positions": wrong_positions,
            }
        )

    return JsonResponse(
        {
            "success": True,
            "resolved": True,
            "score": len(correct_positions),
            "correct_positions": correct_positions,
            "wrong_positions": wrong_positions,
            "solution": {
                "arrangement": daily["arrangement"],
                "edges": daily["edges"],
            },
        }
    )


# ─────────────────────────── Room API endpoints ─────────────────────────────


@require_POST
def update_settings(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    allowed_keys = (
        "decoy_count",
        "game_mode",
        "writing_timer_seconds",
        "word_pack",
        "custom_words",
        "ai_clover_count",
    )
    if not any(k in body for k in allowed_keys):
        return JsonResponse({"error": "No valid settings provided."}, status=400)

    updates = {}
    if "decoy_count" in body:
        decoy_count = body.get("decoy_count")
        if (
            isinstance(decoy_count, bool)
            or not isinstance(decoy_count, int)
            or decoy_count not in ALLOWED_DECOY_COUNTS
        ):
            return JsonResponse(
                {"error": f"decoy_count must be one of {list(ALLOWED_DECOY_COUNTS)}."},
                status=400,
            )
        updates["decoy_count"] = decoy_count

    if "game_mode" in body:
        game_mode = body.get("game_mode")
        if game_mode not in ALLOWED_MODES:
            return JsonResponse(
                {"error": f"game_mode must be one of {list(ALLOWED_MODES)}."},
                status=400,
            )
        updates["game_mode"] = game_mode

    if "writing_timer_seconds" in body:
        timer = body.get("writing_timer_seconds")
        if (
            isinstance(timer, bool)
            or not isinstance(timer, int)
            or timer not in ALLOWED_TIMERS
        ):
            return JsonResponse(
                {
                    "error": f"writing_timer_seconds must be one of {list(ALLOWED_TIMERS)}."
                },
                status=400,
            )
        updates["writing_timer_seconds"] = timer

    if "ai_clover_count" in body:
        ai_count = body.get("ai_clover_count")
        if (
            isinstance(ai_count, bool)
            or not isinstance(ai_count, int)
            or ai_count not in ALLOWED_AI_CLOVERS
        ):
            return JsonResponse(
                {"error": f"ai_clover_count must be one of {list(ALLOWED_AI_CLOVERS)}."},
                status=400,
            )
        updates["ai_clover_count"] = ai_count

    if "word_pack" in body:
        pack = body.get("word_pack")
        if pack not in ALLOWED_WORD_PACKS:
            return JsonResponse(
                {"error": f"word_pack must be one of {list(ALLOWED_WORD_PACKS)}."},
                status=400,
            )
        updates["word_pack"] = pack

    parsed_custom = None
    if "custom_words" in body:
        raw_cw = body.get("custom_words")
        if isinstance(raw_cw, str):
            tokens = [t.strip().upper() for t in re.split(r"[\s,;]+", raw_cw) if t.strip()]
        elif isinstance(raw_cw, list):
            tokens = []
            for item in raw_cw:
                tokens.extend(
                    t.strip().upper() for t in re.split(r"[\s,;]+", str(item)) if t.strip()
                )
        else:
            return JsonResponse({"error": "Invalid custom_words."}, status=400)
        seen = set()
        parsed_custom = []
        for t in tokens:
            if len(t) <= 24 and t not in seen:
                seen.add(t)
                parsed_custom.append(t)
        updates["custom_words"] = parsed_custom

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)
        if not player or not player.is_host:
            return JsonResponse({"error": "Only the host can change settings."}, status=403)
        if room.status != Room.STATUS_LOBBY:
            return JsonResponse(
                {"error": "Settings can only be changed in the lobby."}, status=400
            )

        target_pack = updates.get("word_pack", room.word_pack)
        target_custom = updates.get("custom_words", room.custom_words)
        if target_pack == "custom" and (
            "word_pack" in updates or "custom_words" in updates
        ):
            if len(build_custom_deck(target_custom)) < 4:
                return JsonResponse(
                    {
                        "error": "Custom word pack requires at least 16 unique single words."
                    },
                    status=400,
                )

        if (
            updates.get("word_pack") not in (None, room.word_pack)
            or "custom_words" in updates
        ):
            updates["used_card_indices"] = []

        for field, val in updates.items():
            setattr(room, field, val)
        room.save(update_fields=list(updates.keys()))

    return JsonResponse(
        {
            "success": True,
            "decoy_count": room.decoy_count,
            "game_mode": room.game_mode,
            "writing_timer_seconds": room.writing_timer_seconds,
            "word_pack": room.word_pack,
            "custom_word_count": len(room.custom_words or []),
            "ai_clover_count": room.ai_clover_count,
        }
    )


@require_POST
def start_game(request, code):
    with transaction.atomic():
        try:
            room = Room.objects.select_for_update().get(code=code.upper())
        except Room.DoesNotExist:
            return JsonResponse({"error": "Room not found."}, status=404)
        player = get_player(request, room)

        if not player:
            return JsonResponse({"error": "Player not found."}, status=403)
        if room.status != Room.STATUS_LOBBY:
            return JsonResponse({"error": "Game already started."}, status=400)

        room.players.filter(is_bot=True).delete()
        humans = list(room.players.filter(is_bot=False).order_by("order"))
        if len(humans) < 1:
            return JsonResponse({"error": "Need at least 1 player."}, status=400)

        deck = get_deck_for_room(room)
        needed = len(humans) * 4
        if needed > len(deck):
            return JsonResponse(
                {
                    "error": f"Selected word pack has {len(deck)} cards, need at least {needed} for {len(humans)} players."
                },
                status=400,
            )

        used_set = set(room.used_card_indices or [])
        fresh_indices = [i for i in range(len(deck)) if i not in used_set]
        if len(fresh_indices) < needed:
            used_set = set()
            fresh_indices = list(range(len(deck)))

        _csprng.shuffle(fresh_indices)
        dealt_total = set()
        used = 0

        for idx_order, p in enumerate(humans):
            p.is_visitor = False
            p.score = 0
            p.order = idx_order
            p.ensure_rejoin_token()
            p.save(update_fields=["is_visitor", "score", "order"])

            chosen = fresh_indices[used : used + 4]
            used += 4
            dealt_total.update(chosen)
            arrangement = {}
            for pos, card_idx in zip(POSITIONS, chosen):
                arrangement[pos] = {
                    "words": list(deck[card_idx]),
                    "rotation": _csprng.choice((0, 1, 2, 3)),
                    "card_idx": card_idx,
                }
            Clover.objects.create(
                player=p,
                data={"arrangement": arrangement, "clues": {}, "cards": []},
                draft_board=empty_draft_board(),
                attempt=1,
                score=0,
                resolved=False,
                board_version=0,
                attempt_history=[],
                activity_log=[],
                ready_voters=[],
            )

        used_bot_ids = list(room.used_bot_puzzles or [])
        if room.ai_clover_count > 0:
            today_pid = get_daily_puzzle(timezone.now().date())["puzzle"]["id"]
            avail_puzzles = [
                pz
                for pz in DAILY_PUZZLES
                if pz["id"] != today_pid and pz["id"] not in used_bot_ids
            ]
            if len(avail_puzzles) < room.ai_clover_count:
                used_bot_ids = []
                avail_puzzles = [pz for pz in DAILY_PUZZLES if pz["id"] != today_pid]
            chosen_puzzles = _csprng.sample(avail_puzzles, room.ai_clover_count)
            for b_idx, pz in enumerate(chosen_puzzles):
                bot_name = "CloverBot 🤖" if b_idx == 0 else f"CloverBot #{b_idx + 1} 🤖"
                bot_player = Player.objects.create(
                    room=room,
                    name=bot_name,
                    session_key=f"bot-{secrets.token_hex(8)}",
                    is_host=False,
                    is_visitor=False,
                    is_bot=True,
                    order=len(humans) + b_idx,
                )
                Clover.objects.create(
                    player=bot_player,
                    data=build_bot_clover_data(pz),
                    clues_submitted=True,
                    draft_board=empty_draft_board(),
                    attempt=1,
                    score=0,
                    resolved=False,
                    board_version=0,
                    attempt_history=[],
                    activity_log=[],
                    ready_voters=[],
                )
                used_bot_ids.append(pz["id"])

        room.used_card_indices = sorted(used_set | dealt_total)
        room.used_bot_puzzles = used_bot_ids
        room.status = Room.STATUS_WRITING
        room.current_clover_index = 0
        room.writing_started_at = timezone.now()
        room.save(
            update_fields=[
                "used_card_indices",
                "used_bot_puzzles",
                "status",
                "current_clover_index",
                "writing_started_at",
            ]
        )

    return JsonResponse({"success": True})


@require_GET
def get_state(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)
    player = get_player(request, room)

    if not player:
        return JsonResponse({"error": "Not in room."}, status=403)

    now = timezone.now()
    if (now - player.last_active).total_seconds() >= LAST_ACTIVE_THROTTLE_SECONDS:
        Player.objects.filter(id=player.id).update(last_active=now)
        player.last_active = now

    _maybe_handover_host(room, player)
    my_token = player.ensure_rejoin_token()

    clover_players = clover_players_list(room)
    team_score = sum(p.clover.score for p in clover_players)
    max_team_score = len(clover_players) * 6

    writing_deadline_ts = None
    if room.writing_timer_seconds > 0 and room.writing_started_at:
        writing_deadline_ts = int(
            (
                room.writing_started_at
                + datetime.timedelta(seconds=room.writing_timer_seconds)
            ).timestamp()
        )

    state = {
        "phase": room.status,
        "room_code": room.code,
        "round_number": room.round_number,
        "decoy_count": room.decoy_count,
        "game_mode": room.game_mode,
        "writing_timer_seconds": room.writing_timer_seconds,
        "writing_deadline_ts": writing_deadline_ts,
        "word_pack": room.word_pack,
        "custom_word_count": len(room.custom_words or []),
        "ai_clover_count": room.ai_clover_count,
        "session_stats": _session_stats(room),
        "my_player_id": player.id,
        "my_rejoin_token": my_token,
        "is_host": player.is_host,
        "is_visitor": player.is_visitor,
        "team_score": team_score,
        "max_team_score": max_team_score,
    }

    include_submitted = False
    include_guess_submitted = None

    # ── Writing phase ───────────────────────────────────────────────────────
    if room.status == Room.STATUS_WRITING:
        include_submitted = True
        human_clovers = [p for p in clover_players if not p.is_bot]
        total_writers = len(human_clovers)
        done_count = sum(1 for p in human_clovers if p.clover.clues_submitted)

        if player.is_visitor:
            state["writing"] = {
                "visitor": True,
                "submitted": True,
                "done_count": done_count,
                "total_writers": total_writers,
            }
        else:
            try:
                clover = player.clover
            except Clover.DoesNotExist:
                state["writing"] = {
                    "visitor": True,
                    "submitted": True,
                    "done_count": done_count,
                    "total_writers": total_writers,
                }
            else:
                arrangement = (clover.data or {}).get("arrangement")
                if not arrangement:
                    state["writing"] = {"error": "Clover not yet assigned."}
                else:
                    state["writing"] = {
                        "visitor": False,
                        "edges": get_edge_words(arrangement),
                        "arrangement": arrangement,
                        "clues": clover.data.get("clues", {}),
                        "submitted": clover.clues_submitted,
                        "done_count": done_count,
                        "total_writers": total_writers,
                    }

    # ── Guessing / Scoring phase ────────────────────────────────────────────
    elif room.status in (Room.STATUS_GUESSING, Room.STATUS_SCORING):
        if not clover_players:
            state["guessing"] = {"error": "No active clovers in room."}
        else:
            idx = room.current_clover_index
            if idx < 0 or idx >= len(clover_players):
                idx = 0

            owner = clover_players[idx]
            clover = owner.clover
            is_owner = player.id == owner.id
            is_solo = room.players.filter(is_bot=False).count() == 1
            is_spectator = (not owner.is_bot) and is_owner and not is_solo

            eligible_ids = eligible_coop_guessers(room, owner)
            eligible_set = set(eligible_ids)
            active_ready = [
                pid for pid in (clover.ready_voters or []) if pid in eligible_set
            ]

            guessing_payload = {
                "owner_name": owner.name,
                "owner_id": owner.id,
                "owner_is_bot": owner.is_bot,
                "is_owner": is_owner,
                "is_spectator": is_spectator,
                "is_solo": is_solo,
                "clues": (clover.data or {}).get("clues", {}),
                "cards": (clover.data or {}).get("cards", []),
                "draft_board": normalize_draft_board(clover.draft_board),
                "board_version": clover.board_version,
                "attempt": clover.attempt,
                "attempt_history": clover.attempt_history or [],
                "activity_log": (clover.activity_log or [])[-6:],
                "ready_voters": active_ready,
                "eligible_guesser_count": len(eligible_ids),
                "clover_index": idx,
                "total_clovers": len(clover_players),
            }

            if room.game_mode == Room.MODE_COMPETITIVE:
                include_guess_submitted = clover
                total_guessers = len(eligible_ids)
                submitted_count = Guess.objects.filter(
                    clover=clover, submitted=True
                ).count()
                my_guess = None
                if not is_spectator:
                    g = Guess.objects.filter(guesser=player, clover=clover).first()
                    if g:
                        my_guess = {
                            "arrangement": g.data,
                            "submitted": g.submitted,
                            "score": g.score,
                        }
                guessing_payload["submitted_count"] = submitted_count
                guessing_payload["total_guessers"] = total_guessers
                guessing_payload["my_guess"] = my_guess

            if is_spectator:
                arr = clover.data["arrangement"]
                guessing_payload["owner_solution"] = {
                    "arrangement": arr,
                    "edges": get_edge_words(arr),
                }
            state["guessing"] = guessing_payload

            if room.status == Room.STATUS_SCORING:
                arr = clover.data["arrangement"]
                final_board = normalize_draft_board(clover.draft_board)
                history = clover.attempt_history or []
                last_entry = history[-1] if history else {}
                scoring_payload = {
                    "correct_arrangement": arr,
                    "correct_edges": get_edge_words(arr),
                    "final_board": final_board,
                    "clover_score": clover.score,
                    "attempts_used": len(history),
                    "attempt_history": history,
                    "correct_positions": last_entry.get("correct_positions", []),
                    "perfect_first_try": clover.score == 6,
                }
                if room.game_mode == Room.MODE_COMPETITIVE:
                    comp_guesses = []
                    for g in (
                        Guess.objects.filter(clover=clover, submitted=True)
                        .select_related("guesser")
                        .order_by("-score", "guesser__order")
                    ):
                        comp_guesses.append(
                            {
                                "guesser_id": g.guesser_id,
                                "guesser_name": g.guesser.name,
                                "score": g.score,
                                "arrangement": g.data,
                            }
                        )
                    scoring_payload["competitive_guesses"] = comp_guesses
                state["scoring"] = scoring_payload

    # ── Finished ────────────────────────────────────────────────────────────
    elif room.status == Room.STATUS_FINISHED:
        clovers_summary = []
        for p in clover_players:
            c = p.clover
            arr = (c.data or {}).get("arrangement", {})
            history = c.attempt_history or []
            clovers_summary.append(
                {
                    "owner_id": p.id,
                    "owner_name": p.name,
                    "clues": (c.data or {}).get("clues", {}),
                    "score": c.score,
                    "attempts_used": len(history),
                    "perfect_first_try": c.score == 6,
                    "correct_arrangement": arr,
                    "correct_edges": get_edge_words(arr) if arr else {},
                    "final_board": normalize_draft_board(c.draft_board),
                }
            )
        finished_payload = {
            "team_score": team_score,
            "max_team_score": max_team_score,
            "rank": compute_team_rank(team_score, max_team_score),
            "clovers": clovers_summary,
        }
        if room.game_mode == Room.MODE_COMPETITIVE:
            finished_payload["leaderboard"] = [
                {"id": p.id, "name": p.name, "score": p.score}
                for p in room.players.filter(is_bot=False).order_by("-score", "order")
            ]
        state["finished"] = finished_payload

    state["players"] = players_list(
        room,
        include_submitted=include_submitted,
        include_guess_submitted=include_guess_submitted,
        include_rejoin_tokens=player.is_host,
    )

    payload_bytes = json.dumps(state, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    etag = f'W/"{hashlib.sha256(payload_bytes).hexdigest()[:16]}"'
    if request.headers.get("If-None-Match") == etag:
        resp = HttpResponseNotModified()
        resp["ETag"] = etag
        resp["Cache-Control"] = "no-cache"
        return resp

    resp = JsonResponse(state)
    resp["ETag"] = etag
    resp["Cache-Control"] = "no-cache"
    return resp


@require_POST
@rate_limit("submit_clues", limit=30, window_seconds=60)
def submit_clues(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    raw_clues = body.get("clues") if isinstance(body.get("clues"), dict) else body
    clues = {k: str(raw_clues.get(k, "")).strip() for k in ("n", "e", "s", "w")}

    if not all(clues.values()):
        return JsonResponse({"error": "All four clues are required."}, status=400)

    for v in clues.values():
        if len(v) > 30:
            return JsonResponse(
                {"error": "Clues must be 30 characters or fewer."}, status=400
            )
        if any(ch.isspace() for ch in v):
            return JsonResponse(
                {"error": "Clues must be single words (no spaces)."}, status=400
            )

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player or room.status != Room.STATUS_WRITING:
            return JsonResponse({"error": "Invalid state."}, status=400)
        if player.is_visitor:
            return JsonResponse({"error": "Visitors cannot submit clues."}, status=403)

        try:
            clover = Clover.objects.select_for_update().get(player=player)
        except Clover.DoesNotExist:
            return JsonResponse({"error": "Clover not found."}, status=400)

        if clover.clues_submitted:
            return JsonResponse({"error": "Clues already submitted."}, status=400)

        arrangement = clover.data["arrangement"]
        for v in clues.values():
            conflict = clue_conflicts_with_cards(v, arrangement)
            if conflict:
                return JsonResponse(
                    {"error": f'Clue "{v}" is too close to card word "{conflict}".'},
                    status=400,
                )

        clover.data["clues"] = clues
        if not clover.data.get("cards"):
            deck = get_deck_for_room(room)
            real_cards = [
                {"idx": arrangement[pos]["card_idx"], "words": arrangement[pos]["words"]}
                for pos in POSITIONS
            ]
            decoy_indices = _deal_decoy_indices(room, clover, deck)
            for di in decoy_indices:
                real_cards.append({"idx": di, "words": list(deck[di])})
            _csprng.shuffle(real_cards)
            clover.data["cards"] = real_cards

        clover.clues_submitted = True
        clover.draft_board = empty_draft_board()
        clover.save()

        clover_qs = Clover.objects.filter(player__room=room)
        total_writers = clover_qs.count()
        done_writers = clover_qs.filter(clues_submitted=True).count()
        if total_writers > 0 and done_writers >= total_writers:
            room.status = Room.STATUS_GUESSING
            room.current_clover_index = 0
            room.save(update_fields=["status", "current_clover_index"])

    return JsonResponse({"success": True})


@require_POST
def unsubmit_clues(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player or room.status != Room.STATUS_WRITING:
            return JsonResponse(
                {"error": "Clues can only be edited while writing."}, status=400
            )
        if player.is_visitor:
            return JsonResponse({"error": "Visitors have no clues."}, status=403)

        try:
            clover = Clover.objects.select_for_update().get(player=player)
        except Clover.DoesNotExist:
            return JsonResponse({"error": "Clover not found."}, status=400)

        if not clover.clues_submitted:
            return JsonResponse({"error": "Clues are not submitted yet."}, status=400)

        clover.clues_submitted = False
        clover.save(update_fields=["clues_submitted"])

    return JsonResponse({"success": True, "clues": clover.data.get("clues", {})})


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
            "by": str(entry.get("by") or (locked_slot or {}).get("by") or actor_name),
        }
    return candidate, None


@require_POST
@rate_limit("update_board", limit=120, window_seconds=60)
def update_board(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    action = body.get("action")
    client_clover_idx = body.get("clover_index")

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        if room.game_mode != Room.MODE_COOP:
            return JsonResponse(
                {"error": "Shared board editing is only available in Co-op mode."},
                status=400,
            )
        if room.status != Room.STATUS_GUESSING:
            return JsonResponse(
                {"error": "Board can only be edited while guessing."}, status=400
            )
        if client_clover_idx is None or client_clover_idx != room.current_clover_index:
            return JsonResponse(
                {"error": "Stale clover turn. Refreshing state."}, status=409
            )

        clover_players = clover_players_list(room)
        if not clover_players or room.current_clover_index >= len(clover_players):
            return JsonResponse({"error": "Invalid clover turn."}, status=400)

        owner = clover_players[room.current_clover_index]
        is_solo = room.players.filter(is_bot=False).count() == 1
        if (not owner.is_bot) and player.id == owner.id and not is_solo:
            return JsonResponse(
                {"error": "Clover owner cannot edit the board."}, status=403
            )

        clover = Clover.objects.select_for_update().get(id=owner.clover.id)
        board = normalize_draft_board(clover.draft_board)
        cards_by_idx = {
            c["idx"]: c for c in (clover.data or {}).get("cards", [])
        }
        dealt_indices = set(cards_by_idx.keys())
        activity_text = None
        activity_pos = None

        if action == "place":
            pos = body.get("pos")
            idx = body.get("idx")
            rot = body.get("rotation")
            if pos not in POSITIONS or isinstance(idx, bool) or not isinstance(idx, int):
                return JsonResponse({"error": "Invalid place parameters."}, status=400)
            if idx not in dealt_indices:
                return JsonResponse(
                    {"error": "Card is not in this clover's pool."}, status=400
                )
            if board[pos] and board[pos].get("locked"):
                return JsonResponse(
                    {"error": "Cannot modify a locked slot."}, status=400
                )

            prior_rot = 0
            for k in POSITIONS:
                slot = board[k]
                if slot and slot["idx"] == idx:
                    if slot.get("locked"):
                        return JsonResponse(
                            {"error": "That card is already locked on the board."},
                            status=400,
                        )
                    prior_rot = slot["rotation"]
                    board[k] = None

            if rot is None:
                final_rot = prior_rot
            elif isinstance(rot, bool) or not isinstance(rot, int):
                return JsonResponse({"error": "Invalid rotation."}, status=400)
            else:
                final_rot = rot % 4

            board[pos] = {
                "idx": idx,
                "rotation": final_rot,
                "locked": False,
                "by": player.name,
            }
            card_label = cards_by_idx[idx]["words"][0]
            activity_text = f"placed {card_label} at {pos.upper()}"
            activity_pos = pos

        elif action == "rotate":
            pos = body.get("pos")
            delta = body.get("delta", 1)
            if pos not in POSITIONS or isinstance(delta, bool) or not isinstance(delta, int):
                return JsonResponse({"error": "Invalid rotate parameters."}, status=400)
            slot = board[pos]
            if not slot:
                return JsonResponse({"error": "No card in that slot."}, status=400)
            if slot.get("locked"):
                return JsonResponse(
                    {"error": "Cannot rotate a locked card."}, status=400
                )
            slot["rotation"] = (slot["rotation"] + delta) % 4
            slot["by"] = player.name
            arrow = "↻" if delta >= 0 else "↺"
            activity_text = f"rotated {pos.upper()} {arrow}"
            activity_pos = pos

        elif action == "remove":
            pos = body.get("pos")
            if pos not in POSITIONS:
                return JsonResponse({"error": "Invalid position."}, status=400)
            if board[pos] and board[pos].get("locked"):
                return JsonResponse(
                    {"error": "Cannot remove a locked card."}, status=400
                )
            board[pos] = None
            activity_text = f"removed {pos.upper()}"
            activity_pos = pos

        elif action == "swap":
            from_pos = body.get("from_pos")
            to_pos = body.get("to_pos")
            if from_pos not in POSITIONS or to_pos not in POSITIONS:
                return JsonResponse({"error": "Invalid swap positions."}, status=400)
            if (board[from_pos] and board[from_pos].get("locked")) or (
                board[to_pos] and board[to_pos].get("locked")
            ):
                return JsonResponse(
                    {"error": "Cannot swap a locked slot."}, status=400
                )
            board[from_pos], board[to_pos] = board[to_pos], board[from_pos]
            if board[from_pos]:
                board[from_pos]["by"] = player.name
            if board[to_pos]:
                board[to_pos]["by"] = player.name
            activity_text = f"swapped {from_pos.upper()} ↔ {to_pos.upper()}"
            activity_pos = to_pos

        elif action == "clear":
            for pos in POSITIONS:
                if board[pos] and not board[pos].get("locked"):
                    board[pos] = None
            activity_text = "cleared unlocked slots"

        elif action == "restore":
            target_board = body.get("board")
            if not isinstance(target_board, dict):
                return JsonResponse({"error": "Invalid restore board."}, status=400)
            restored = empty_draft_board()
            seen_idx = set()
            for pos in POSITIONS:
                locked_slot = board.get(pos)
                if locked_slot and locked_slot.get("locked"):
                    restored[pos] = locked_slot
                    seen_idx.add(locked_slot["idx"])
                    continue
                entry = target_board.get(pos)
                if entry is None:
                    restored[pos] = None
                    continue
                if (
                    not isinstance(entry, dict)
                    or isinstance(entry.get("idx"), bool)
                    or not isinstance(entry.get("idx"), int)
                ):
                    return JsonResponse({"error": "Invalid slot in restore."}, status=400)
                idx = entry["idx"]
                if idx not in dealt_indices or idx in seen_idx:
                    return JsonResponse(
                        {"error": "Invalid or duplicate card in restore."}, status=400
                    )
                # Reject moving a locked card out of its locked slot
                for k_locked in POSITIONS:
                    if board.get(k_locked) and board[k_locked].get("locked") and board[k_locked]["idx"] == idx:
                        return JsonResponse(
                            {"error": "Cannot move a locked card."}, status=400
                        )
                seen_idx.add(idx)
                restored[pos] = {
                    "idx": idx,
                    "rotation": get_rotation(entry),
                    "locked": False,
                    "by": player.name,
                }
            board = restored
            activity_text = "undid last board change"

        else:
            return JsonResponse({"error": "Unknown board action."}, status=400)

        clover.draft_board = board
        clover.board_version += 1
        clover.ready_voters = []
        if activity_text:
            append_activity(clover, player.name, activity_text, pos=activity_pos)
        clover.save(
            update_fields=[
                "draft_board",
                "board_version",
                "activity_log",
                "ready_voters",
            ]
        )

    return JsonResponse(
        {
            "success": True,
            "board_version": clover.board_version,
            "draft_board": board,
            "activity_log": clover.activity_log,
            "ready_voters": [],
        }
    )


@require_POST
@rate_limit("toggle_ready", limit=60, window_seconds=60)
def toggle_ready(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    client_clover_idx = body.get("clover_index")

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        if room.game_mode != Room.MODE_COOP or room.status != Room.STATUS_GUESSING:
            return JsonResponse({"error": "Ready vote unavailable."}, status=400)
        if client_clover_idx is None or client_clover_idx != room.current_clover_index:
            return JsonResponse(
                {"error": "Stale clover turn. Please refresh."}, status=409
            )

        clover_players = clover_players_list(room)
        if not clover_players or room.current_clover_index >= len(clover_players):
            return JsonResponse({"error": "Invalid clover turn."}, status=400)

        owner = clover_players[room.current_clover_index]
        eligible = eligible_coop_guessers(room, owner)
        if player.id not in eligible:
            return JsonResponse(
                {"error": "Clover owner cannot vote ready."}, status=403
            )

        clover = Clover.objects.select_for_update().get(id=owner.clover.id)
        board = normalize_draft_board(clover.draft_board)
        if not all(board[pos] is not None for pos in POSITIONS):
            return JsonResponse(
                {"error": "All four card slots must be filled before voting ready."},
                status=400,
            )

        eligible_set = set(eligible)
        voters = [pid for pid in (clover.ready_voters or []) if pid in eligible_set]
        if player.id in voters:
            voters.remove(player.id)
        else:
            voters.append(player.id)

        if len(voters) >= len(eligible):
            dealt_indices = {c["idx"] for c in (clover.data or {}).get("cards", [])}
            candidate, err_resp = _validate_candidate_arrangement(
                board, dealt_indices, current_draft=board, actor_name=player.name
            )
            if err_resp is not None:
                return err_resp
            result = _apply_coop_guess(room, clover, candidate, player.name)
            return JsonResponse({"success": True, "auto_submitted": True, **result})

        clover.ready_voters = voters
        clover.save(update_fields=["ready_voters"])
        return JsonResponse(
            {
                "success": True,
                "auto_submitted": False,
                "ready_voters": voters,
                "required_votes": len(eligible),
            }
        )


@require_POST
@rate_limit("submit_guess", limit=30, window_seconds=60)
def submit_guess(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    client_clover_idx = body.get("clover_index")
    body_arrangement = body.get("arrangement")

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        raw_player = get_player(request, room)
        player = (
            Player.objects.select_for_update().get(id=raw_player.id)
            if raw_player
            else None
        )

        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        if room.status != Room.STATUS_GUESSING:
            return JsonResponse(
                {"error": "Guesses can only be submitted during guessing."}, status=400
            )
        if client_clover_idx is None or client_clover_idx != room.current_clover_index:
            return JsonResponse(
                {"error": "Stale guess submission. Please refresh and try again."},
                status=409,
            )

        clover_players = clover_players_list(room)
        if not clover_players or room.current_clover_index >= len(clover_players):
            return JsonResponse({"error": "Invalid clover turn."}, status=400)

        owner = clover_players[room.current_clover_index]
        is_solo = room.players.filter(is_bot=False).count() == 1
        if (not owner.is_bot) and player.id == owner.id and not is_solo:
            return JsonResponse(
                {"error": "Clover owner cannot submit a guess."}, status=403
            )

        clover = Clover.objects.select_for_update().get(id=owner.clover.id)
        dealt_indices = {c["idx"] for c in (clover.data or {}).get("cards", [])}
        if not dealt_indices:
            return JsonResponse(
                {"error": "No cards dealt for this clover."}, status=500
            )

        if room.game_mode == Room.MODE_COMPETITIVE:
            existing = Guess.objects.filter(guesser=player, clover=clover).first()
            if existing and existing.submitted:
                return JsonResponse(
                    {"error": "You already submitted your guess."}, status=400
                )

            candidate, err_resp = _validate_candidate_arrangement(
                body_arrangement, dealt_indices, current_draft=None, actor_name=player.name
            )
            if err_resp is not None:
                return err_resp

            correct_positions, wrong_positions = evaluate_arrangement(
                candidate, clover.data["arrangement"]
            )
            score = len(correct_positions)
            clean_data = {
                pos: {"idx": candidate[pos]["idx"], "rotation": candidate[pos]["rotation"]}
                for pos in POSITIONS
            }

            Guess.objects.update_or_create(
                guesser=player,
                clover=clover,
                defaults={"data": clean_data, "score": score, "submitted": True},
            )
            player.score += score
            player.save(update_fields=["score"])

            submitted_count = Guess.objects.filter(clover=clover, submitted=True).count()
            total_guessers = len(eligible_coop_guessers(room, owner))
            if total_guessers > 0 and submitted_count >= total_guessers:
                clover.resolved = True
                clover.score = (
                    Guess.objects.filter(clover=clover, submitted=True)
                    .aggregate(best=Max("score"))["best"]
                    or 0
                )
                clover.save(update_fields=["resolved", "score"])
                room.status = Room.STATUS_SCORING
                room.save(update_fields=["status"])

            return JsonResponse(
                {
                    "success": True,
                    "competitive": True,
                    "score": score,
                    "correct_positions": correct_positions,
                    "wrong_positions": wrong_positions,
                    "submitted_count": submitted_count,
                    "total_guessers": total_guessers,
                }
            )

        current_draft = normalize_draft_board(clover.draft_board)
        source_arr = (
            body_arrangement if isinstance(body_arrangement, dict) else current_draft
        )
        candidate, err_resp = _validate_candidate_arrangement(
            source_arr, dealt_indices, current_draft=current_draft, actor_name=player.name
        )
        if err_resp is not None:
            return err_resp

        result = _apply_coop_guess(room, clover, candidate, player.name)

    return JsonResponse({"success": True, **result})


@require_POST
def next_clover(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player or not player.is_host:
            return JsonResponse({"error": "Only the host can advance."}, status=403)
        if room.status != Room.STATUS_SCORING:
            return JsonResponse({"error": "Not in scoring phase."}, status=400)

        clover_players = clover_players_list(room)
        next_idx = room.current_clover_index + 1
        if next_idx >= len(clover_players):
            room.status = Room.STATUS_FINISHED
            room.save(update_fields=["status", "current_clover_index"])
            _record_round_history(room)
        else:
            room.status = Room.STATUS_GUESSING
            room.current_clover_index = next_idx
            room.save(update_fields=["status", "current_clover_index"])

    return JsonResponse({"success": True})


@require_POST
def play_again(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)

        if not player or not player.is_host:
            return JsonResponse(
                {"error": "Only the host can start a new round."}, status=403
            )
        if room.status != Room.STATUS_FINISHED:
            return JsonResponse({"error": "Game is not finished yet."}, status=400)

        Guess.objects.filter(clover__player__room=room).delete()
        Clover.objects.filter(player__room=room).delete()
        room.players.filter(is_bot=True).delete()
        room.players.filter(is_bot=False).update(is_visitor=False, score=0)

        room.status = Room.STATUS_LOBBY
        room.current_clover_index = 0
        room.writing_started_at = None
        room.round_number += 1
        room.save(
            update_fields=[
                "status",
                "current_clover_index",
                "writing_started_at",
                "round_number",
            ]
        )

    return JsonResponse({"success": True, "round_number": room.round_number})


@require_POST
def leave_room(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)
        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        _remove_player_from_room(room, player)

    return JsonResponse({"success": True})


@require_POST
def transfer_host(request, code, player_id):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        requester = get_player(request, room)
        if not requester or not requester.is_host:
            return JsonResponse({"error": "Only the host can transfer the crown."}, status=403)

        target = room.players.filter(id=player_id, is_bot=False).first()
        if not target:
            return JsonResponse({"error": "Target player not found."}, status=404)
        if target.id == requester.id:
            return JsonResponse({"error": "You are already the host."}, status=400)

        requester.is_host = False
        requester.save(update_fields=["is_host"])
        target.is_host = True
        target.save(update_fields=["is_host"])

    return JsonResponse({"success": True})


@require_POST
def kick_player(request, code, player_id):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        requester = get_player(request, room)
        if not requester or not requester.is_host:
            return JsonResponse({"error": "Only the host can kick players."}, status=403)

        try:
            player_to_kick = room.players.get(id=player_id, is_bot=False)
        except Player.DoesNotExist:
            return JsonResponse({"error": "Player not found in this room."}, status=404)

        if player_to_kick.is_host:
            return JsonResponse({"error": "Host cannot be kicked."}, status=400)

        _remove_player_from_room(room, player_to_kick)

    return JsonResponse({"success": True})


@csrf_exempt
@require_http_methods(["GET", "POST"])
def cleanup_cron(request):
    secret = os.environ.get("CRON_SECRET", "")
    auth = request.headers.get("Authorization", "")
    if not secret or not secrets.compare_digest(auth, f"Bearer {secret}"):
        return JsonResponse({"error": "Unauthorized"}, status=401)

    try:
        hours = int(request.GET.get("hours", "24"))
    except ValueError:
        hours = 24
    hours = max(1, min(720, hours))
    cutoff = timezone.now() - datetime.timedelta(hours=hours)

    old_rooms = Room.objects.filter(created_at__lt=cutoff)
    room_count = old_rooms.count()
    old_rooms.delete()
    return JsonResponse({"ok": True, "deleted_rooms": room_count})
