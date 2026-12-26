"""Room, gameplay, reaction, and multiplayer JSON API endpoints."""

import datetime
import hashlib
import json
import re
import secrets

from django.db import transaction
from django.db.models import Max
from django.http import Http404, HttpResponseNotModified, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from ..ai_clues import generate_ai_clover_for_deck
from ..daily_puzzles import DAILY_PUZZLES, build_bot_clover_data, get_daily_puzzle
from ..game_logic import (
    POSITIONS,
    append_activity,
    clue_conflicts_with_cards,
    compute_team_rank,
    empty_draft_board,
    get_edge_words,
    get_rotation,
    normalize_draft_board,
)
from ..models import (
    ALLOWED_AI_CLOVERS,
    ALLOWED_DECOY_COUNTS,
    ALLOWED_MODES,
    ALLOWED_TIMERS,
    ALLOWED_WORD_PACKS,
    Clover,
    Guess,
    Player,
    Room,
)
from ..ratelimit import rate_limit
from ..words import build_custom_deck, get_deck_for_room
from .helpers import (
    ALLOWED_REACTIONS,
    LAST_ACTIVE_THROTTLE_SECONDS,
    _apply_coop_guess,
    _csprng,
    _deal_decoy_indices,
    _maybe_handover_host,
    _record_round_history,
    _remove_player_from_room,
    _session_stats,
    _validate_candidate_arrangement,
    clover_players_list,
    eligible_coop_guessers,
    get_player,
    get_room_or_json404,
    players_list,
)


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
            fallback_puzzles = _csprng.sample(avail_puzzles, room.ai_clover_count)

            for b_idx, pz in enumerate(fallback_puzzles):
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

                ai_res = generate_ai_clover_for_deck(
                    deck,
                    used_set | dealt_total,
                    decoy_count=room.decoy_count,
                )
                if ai_res is not None:
                    bot_data, bot_card_indices = ai_res
                    dealt_total.update(bot_card_indices[:4])
                else:
                    bot_data = build_bot_clover_data(pz)
                    used_bot_ids.append(pz["id"])

                Clover.objects.create(
                    player=bot_player,
                    data=bot_data,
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

        room.used_card_indices = sorted(used_set | dealt_total)
        room.used_bot_puzzles = used_bot_ids
        room.recent_reactions = []
        room.status = Room.STATUS_WRITING
        room.current_clover_index = 0
        room.writing_started_at = timezone.now()
        room.save(
            update_fields=[
                "used_card_indices",
                "used_bot_puzzles",
                "recent_reactions",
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
        "recent_reactions": (room.recent_reactions or [])[-12:],
        "my_player_id": player.id,
        "my_rejoin_token": my_token,
        "is_host": player.is_host,
        "is_visitor": player.is_visitor,
        "team_score": team_score,
        "max_team_score": max_team_score,
    }

    include_submitted = False
    include_guess_submitted = None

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
        clear_ready_voters = True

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
                "pinned": False,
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

        elif action == "pin":
            pos = body.get("pos")
            if pos not in POSITIONS:
                return JsonResponse({"error": "Invalid position."}, status=400)
            slot = board[pos]
            if not slot:
                return JsonResponse({"error": "No card in that slot."}, status=400)
            if slot.get("locked"):
                return JsonResponse(
                    {"error": "Cannot pin a locked card."}, status=400
                )
            new_pinned = not bool(slot.get("pinned", False))
            slot["pinned"] = new_pinned
            slot["by"] = player.name
            activity_text = f"{'pinned' if new_pinned else 'unpinned'} {pos.upper()}"
            activity_pos = pos
            clear_ready_voters = False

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
            include_pinned = bool(body.get("include_pinned", False))
            kept_pinned = False
            for pos in POSITIONS:
                slot = board[pos]
                if not slot or slot.get("locked"):
                    continue
                if slot.get("pinned") and not include_pinned:
                    kept_pinned = True
                    continue
                board[pos] = None
            activity_text = (
                "cleared unpinned slots" if kept_pinned else "cleared unlocked slots"
            )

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
                for k_locked in POSITIONS:
                    if (
                        board.get(k_locked)
                        and board[k_locked].get("locked")
                        and board[k_locked]["idx"] == idx
                    ):
                        return JsonResponse(
                            {"error": "Cannot move a locked card."}, status=400
                        )
                seen_idx.add(idx)
                restored[pos] = {
                    "idx": idx,
                    "rotation": get_rotation(entry),
                    "locked": False,
                    "pinned": bool(entry.get("pinned", False)),
                    "by": player.name,
                }
            board = restored
            activity_text = "undid last board change"

        else:
            return JsonResponse({"error": "Unknown board action."}, status=400)

        clover.draft_board = board
        clover.board_version += 1
        update_fields = ["draft_board", "board_version", "activity_log"]
        if clear_ready_voters:
            clover.ready_voters = []
            update_fields.append("ready_voters")
        if activity_text:
            append_activity(clover, player.name, activity_text, pos=activity_pos)
        clover.save(update_fields=update_fields)

    return JsonResponse(
        {
            "success": True,
            "board_version": clover.board_version,
            "draft_board": board,
            "activity_log": clover.activity_log,
            "ready_voters": clover.ready_voters or [],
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

            from ..game_logic import evaluate_arrangement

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
        room.recent_reactions = []
        room.round_number += 1
        room.save(
            update_fields=[
                "status",
                "current_clover_index",
                "writing_started_at",
                "recent_reactions",
                "round_number",
            ]
        )

    return JsonResponse({"success": True, "round_number": room.round_number})


@require_POST
@rate_limit("react", limit=30, window_seconds=60)
def send_reaction(request, code):
    try:
        room = get_room_or_json404(code)
    except Http404:
        return JsonResponse({"error": "Room not found."}, status=404)

    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    emoji = str(body.get("emoji", "")).strip()
    if emoji not in ALLOWED_REACTIONS:
        return JsonResponse(
            {"error": f"Emoji must be one of {list(ALLOWED_REACTIONS)}."},
            status=400,
        )

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)
        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        if room.status == Room.STATUS_WRITING:
            return JsonResponse(
                {"error": "Reactions are disabled while writing clues."},
                status=400,
            )
        if room.status == Room.STATUS_GUESSING:
            clover_players = clover_players_list(room)
            if clover_players and 0 <= room.current_clover_index < len(clover_players):
                owner = clover_players[room.current_clover_index]
                is_solo = room.players.filter(is_bot=False).count() == 1
                is_spectator = (not owner.is_bot) and (player.id == owner.id) and not is_solo
                if is_spectator:
                    return JsonResponse(
                        {"error": "Clover owner stays silent during guessing!"},
                        status=403,
                    )

        room.reaction_seq += 1
        entry = {"id": room.reaction_seq, "by": player.name, "emoji": emoji}
        reactions = list(room.recent_reactions or [])
        reactions.append(entry)
        room.recent_reactions = reactions[-12:]
        room.save(update_fields=["reaction_seq", "recent_reactions"])

    return JsonResponse({"success": True, "reaction": entry})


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
