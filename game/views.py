import datetime
import json
import secrets

from django.db import transaction
from django.db.models import Max
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .game_logic import (
    POSITIONS,
    all_clover_words,
    compute_team_rank,
    empty_draft_board,
    evaluate_arrangement,
    get_edge_words,
    get_rotation,
    normalize_draft_board,
)
from .models import (
    ALLOWED_DECOY_COUNTS,
    HOST_TIMEOUT_SECONDS,
    MAX_PLAYERS,
    Clover,
    Guess,
    Player,
    Room,
    create_room_with_retry,
)
from .words import WORD_CARDS

_csprng = secrets.SystemRandom()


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
    return Player.objects.filter(room=room, session_key=sk).first()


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


def players_list(room, include_submitted=False):
    qs = room.players.select_related("clover").order_by("order")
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
            "score": p.score,
            "clover_resolved": clover.resolved if clover else False,
            "clover_score": clover.score if clover else 0,
        }
        if include_submitted:
            d["clues_submitted"] = clover.clues_submitted if clover else False
        out.append(d)
    return out


def _maybe_handover_host(room, player):
    """Transfer host role if missing or inactive past HOST_TIMEOUT_SECONDS."""
    now = timezone.now()
    cutoff = now - datetime.timedelta(seconds=HOST_TIMEOUT_SECONDS)

    with transaction.atomic():
        locked_host = (
            Player.objects.select_for_update()
            .filter(room=room, is_host=True)
            .first()
        )
        if locked_host is None:
            next_host = (
                Player.objects.select_for_update()
                .filter(room=room)
                .order_by("is_visitor", "order", "joined_at")
                .first()
            )
            if next_host:
                next_host.is_host = True
                next_host.save(update_fields=["is_host"])
                player.refresh_from_db()
            return

        if locked_host.last_active < cutoff:
            active_candidates = (
                Player.objects.select_for_update()
                .filter(room=room, last_active__gt=cutoff)
                .exclude(id=locked_host.id)
                .order_by("is_visitor", "order", "joined_at")
            )
            next_host = active_candidates.first()
            if next_host:
                locked_host.is_host = False
                locked_host.save(update_fields=["is_host"])
                next_host.is_host = True
                next_host.save(update_fields=["is_host"])
                player.refresh_from_db()


def _deal_decoy_indices(room, clover):
    """Pick room.decoy_count decoy card indices not on this clover (preferring room-unused)."""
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

    pool = [i for i in range(len(WORD_CARDS)) if i not in room_used_indices]
    if len(pool) < decoy_count:
        pool = [i for i in range(len(WORD_CARDS)) if i not in own_indices]
    if len(pool) < decoy_count:
        return None
    return _csprng.sample(pool, decoy_count)


# ─────────────────────────── page views ─────────────────────────────────────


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
                            name__iexact=player_name
                        ).first()
                        existing_by_session = locked_room.players.filter(
                            session_key=sk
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
                        elif locked_room.players.count() >= MAX_PLAYERS:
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

    return render(request, "game/lobby.html", {"room": room, "player": player})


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

    return render(request, "game/game.html", {"room": room, "player": player})


# ─────────────────────────── API endpoints ──────────────────────────────────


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

    decoy_count = body.get("decoy_count")
    if isinstance(decoy_count, bool) or not isinstance(decoy_count, int) or decoy_count not in ALLOWED_DECOY_COUNTS:
        return JsonResponse(
            {"error": f"decoy_count must be one of {list(ALLOWED_DECOY_COUNTS)}."},
            status=400,
        )

    with transaction.atomic():
        room = Room.objects.select_for_update().get(id=room.id)
        player = get_player(request, room)
        if not player or not player.is_host:
            return JsonResponse({"error": "Only the host can change settings."}, status=403)
        if room.status != Room.STATUS_LOBBY:
            return JsonResponse({"error": "Settings can only be changed in the lobby."}, status=400)

        room.decoy_count = decoy_count
        room.save(update_fields=["decoy_count"])

    return JsonResponse({"success": True, "decoy_count": room.decoy_count})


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

        players = list(room.players.order_by("order"))
        if len(players) < 1:
            return JsonResponse({"error": "Need at least 1 player."}, status=400)

        needed = len(players) * 4
        if needed > len(WORD_CARDS):
            return JsonResponse({"error": "Not enough word cards for this many players."}, status=400)

        all_indices = list(range(len(WORD_CARDS)))
        _csprng.shuffle(all_indices)
        used = 0

        for idx_order, p in enumerate(players):
            p.is_visitor = False
            p.score = 0
            p.order = idx_order
            p.save(update_fields=["is_visitor", "score", "order"])

            chosen = all_indices[used : used + 4]
            used += 4
            arrangement = {}
            for pos, card_idx in zip(POSITIONS, chosen):
                arrangement[pos] = {
                    "words": list(WORD_CARDS[card_idx]),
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
            )

        room.status = Room.STATUS_WRITING
        room.current_clover_index = 0
        room.save(update_fields=["status", "current_clover_index"])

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

    Player.objects.filter(id=player.id).update(last_active=timezone.now())
    _maybe_handover_host(room, player)

    clover_players = clover_players_list(room)
    team_score = sum(p.clover.score for p in clover_players)
    max_team_score = len(clover_players) * 6

    state = {
        "phase": room.status,
        "room_code": room.code,
        "round_number": room.round_number,
        "decoy_count": room.decoy_count,
        "my_player_id": player.id,
        "is_host": player.is_host,
        "is_visitor": player.is_visitor,
        "team_score": team_score,
        "max_team_score": max_team_score,
    }

    include_submitted = False

    # ── Writing phase ───────────────────────────────────────────────────────
    if room.status == Room.STATUS_WRITING:
        include_submitted = True
        total_writers = len(clover_players)
        done_count = sum(1 for p in clover_players if p.clover.clues_submitted)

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
            is_solo = room.players.count() == 1
            is_spectator = is_owner and not is_solo

            guessing_payload = {
                "owner_name": owner.name,
                "owner_id": owner.id,
                "is_owner": is_owner,
                "is_spectator": is_spectator,
                "is_solo": is_solo,
                "clues": (clover.data or {}).get("clues", {}),
                "cards": (clover.data or {}).get("cards", []),
                "draft_board": normalize_draft_board(clover.draft_board),
                "board_version": clover.board_version,
                "attempt": clover.attempt,
                "attempt_history": clover.attempt_history or [],
                "clover_index": idx,
                "total_clovers": len(clover_players),
            }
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
                state["scoring"] = {
                    "correct_arrangement": arr,
                    "correct_edges": get_edge_words(arr),
                    "final_board": final_board,
                    "clover_score": clover.score,
                    "attempts_used": len(history),
                    "attempt_history": history,
                    "correct_positions": last_entry.get("correct_positions", []),
                    "perfect_first_try": clover.score == 6,
                }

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
        state["finished"] = {
            "team_score": team_score,
            "max_team_score": max_team_score,
            "rank": compute_team_rank(team_score, max_team_score),
            "clovers": clovers_summary,
        }

    state["players"] = players_list(room, include_submitted=include_submitted)
    return JsonResponse(state)


@require_POST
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
            return JsonResponse({"error": "Clues must be 30 characters or fewer."}, status=400)
        if any(ch.isspace() for ch in v):
            return JsonResponse({"error": "Clues must be single words (no spaces)."}, status=400)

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
        forbidden_words = all_clover_words(arrangement)
        for v in clues.values():
            if v.upper() in forbidden_words:
                return JsonResponse(
                    {"error": f'Clue "{v}" cannot match a word on your clover cards.'},
                    status=400,
                )

        real_cards = [
            {"idx": arrangement[pos]["card_idx"], "words": arrangement[pos]["words"]}
            for pos in POSITIONS
        ]
        decoy_indices = _deal_decoy_indices(room, clover)
        if decoy_indices is None:
            return JsonResponse({"error": "Not enough word cards available."}, status=500)

        for di in decoy_indices:
            real_cards.append({"idx": di, "words": list(WORD_CARDS[di])})
        _csprng.shuffle(real_cards)

        clover.data["clues"] = clues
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
        if room.status != Room.STATUS_GUESSING:
            return JsonResponse({"error": "Board can only be edited while guessing."}, status=400)
        if client_clover_idx is None or client_clover_idx != room.current_clover_index:
            return JsonResponse({"error": "Stale clover turn. Refreshing state."}, status=409)

        clover_players = clover_players_list(room)
        if not clover_players or room.current_clover_index >= len(clover_players):
            return JsonResponse({"error": "Invalid clover turn."}, status=400)

        owner = clover_players[room.current_clover_index]
        is_solo = room.players.count() == 1
        if player.id == owner.id and not is_solo:
            return JsonResponse({"error": "Clover owner cannot edit the board."}, status=403)

        clover = Clover.objects.select_for_update().get(id=owner.clover.id)
        board = normalize_draft_board(clover.draft_board)
        dealt_indices = {c["idx"] for c in (clover.data or {}).get("cards", [])}

        if action == "place":
            pos = body.get("pos")
            idx = body.get("idx")
            rot = body.get("rotation")
            if pos not in POSITIONS or isinstance(idx, bool) or not isinstance(idx, int):
                return JsonResponse({"error": "Invalid place parameters."}, status=400)
            if idx not in dealt_indices:
                return JsonResponse({"error": "Card is not in this clover's pool."}, status=400)
            if board[pos] and board[pos].get("locked"):
                return JsonResponse({"error": "Cannot modify a locked slot."}, status=400)

            prior_rot = 0
            for k in POSITIONS:
                slot = board[k]
                if slot and slot["idx"] == idx:
                    if slot.get("locked"):
                        return JsonResponse({"error": "That card is already locked on the board."}, status=400)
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

        elif action == "rotate":
            pos = body.get("pos")
            delta = body.get("delta", 1)
            if pos not in POSITIONS or isinstance(delta, bool) or not isinstance(delta, int):
                return JsonResponse({"error": "Invalid rotate parameters."}, status=400)
            slot = board[pos]
            if not slot:
                return JsonResponse({"error": "No card in that slot."}, status=400)
            if slot.get("locked"):
                return JsonResponse({"error": "Cannot rotate a locked card."}, status=400)
            slot["rotation"] = (slot["rotation"] + delta) % 4
            slot["by"] = player.name

        elif action == "remove":
            pos = body.get("pos")
            if pos not in POSITIONS:
                return JsonResponse({"error": "Invalid position."}, status=400)
            if board[pos] and board[pos].get("locked"):
                return JsonResponse({"error": "Cannot remove a locked card."}, status=400)
            board[pos] = None

        elif action == "swap":
            from_pos = body.get("from_pos")
            to_pos = body.get("to_pos")
            if from_pos not in POSITIONS or to_pos not in POSITIONS:
                return JsonResponse({"error": "Invalid swap positions."}, status=400)
            if (board[from_pos] and board[from_pos].get("locked")) or (
                board[to_pos] and board[to_pos].get("locked")
            ):
                return JsonResponse({"error": "Cannot swap a locked slot."}, status=400)
            board[from_pos], board[to_pos] = board[to_pos], board[from_pos]
            if board[from_pos]:
                board[from_pos]["by"] = player.name
            if board[to_pos]:
                board[to_pos]["by"] = player.name

        elif action == "clear":
            for pos in POSITIONS:
                if board[pos] and not board[pos].get("locked"):
                    board[pos] = None

        else:
            return JsonResponse({"error": "Unknown board action."}, status=400)

        clover.draft_board = board
        clover.board_version += 1
        clover.save(update_fields=["draft_board", "board_version"])

    return JsonResponse(
        {
            "success": True,
            "board_version": clover.board_version,
            "draft_board": board,
        }
    )


@require_POST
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
        player = get_player(request, room)

        if not player:
            return JsonResponse({"error": "Not in room."}, status=403)
        if room.status != Room.STATUS_GUESSING:
            return JsonResponse({"error": "Guesses can only be submitted during guessing."}, status=400)
        if client_clover_idx is None or client_clover_idx != room.current_clover_index:
            return JsonResponse(
                {"error": "Stale guess submission. Please refresh and try again."},
                status=409,
            )

        clover_players = clover_players_list(room)
        if not clover_players or room.current_clover_index >= len(clover_players):
            return JsonResponse({"error": "Invalid clover turn."}, status=400)

        owner = clover_players[room.current_clover_index]
        is_solo = room.players.count() == 1
        if player.id == owner.id and not is_solo:
            return JsonResponse({"error": "Clover owner cannot submit a guess."}, status=403)

        clover = Clover.objects.select_for_update().get(id=owner.clover.id)
        current_draft = normalize_draft_board(clover.draft_board)
        dealt_indices = {c["idx"] for c in (clover.data or {}).get("cards", [])}
        if not dealt_indices:
            return JsonResponse({"error": "No cards dealt for this clover."}, status=500)

        source_arr = body_arrangement if isinstance(body_arrangement, dict) else current_draft
        candidate = {}
        seen_indices = set()

        for pos in POSITIONS:
            entry = source_arr.get(pos)
            if not isinstance(entry, dict) or isinstance(entry.get("idx"), bool) or not isinstance(entry.get("idx"), int):
                return JsonResponse({"error": "All four card slots must be filled."}, status=400)
            idx = entry["idx"]
            if idx not in dealt_indices:
                return JsonResponse({"error": "Invalid card in guess."}, status=400)
            if idx in seen_indices:
                return JsonResponse({"error": "Duplicate card in arrangement."}, status=400)
            seen_indices.add(idx)

            rot = get_rotation(entry)
            locked_slot = current_draft.get(pos)
            if locked_slot and locked_slot.get("locked"):
                if idx != locked_slot["idx"] or rot != locked_slot["rotation"]:
                    return JsonResponse(
                        {"error": f"Slot {pos.upper()} is locked from Attempt 1."},
                        status=400,
                    )

            candidate[pos] = {
                "idx": idx,
                "rotation": rot,
                "locked": bool(locked_slot and locked_slot.get("locked")),
                "by": str(entry.get("by") or (locked_slot or {}).get("by") or player.name),
            }

        correct_positions, wrong_positions = evaluate_arrangement(
            candidate, clover.data["arrangement"]
        )
        attempt_just_played = clover.attempt

        history = list(clover.attempt_history or [])
        history.append(
            {
                "attempt": attempt_just_played,
                "submitted_by": player.name,
                "board": {
                    pos: {"idx": candidate[pos]["idx"], "rotation": candidate[pos]["rotation"]}
                    for pos in POSITIONS
                },
                "correct_positions": correct_positions,
                "wrong_positions": wrong_positions,
            }
        )
        clover.attempt_history = history

        if attempt_just_played == 1:
            if len(correct_positions) == 4:
                clover.score = 6
                clover.resolved = True
                for pos in POSITIONS:
                    candidate[pos]["locked"] = True
                clover.draft_board = candidate
                room.status = Room.STATUS_SCORING
                room.save(update_fields=["status"])
            else:
                next_board = empty_draft_board()
                for pos in correct_positions:
                    entry = candidate[pos]
                    entry["locked"] = True
                    next_board[pos] = entry
                clover.draft_board = next_board
                clover.attempt = 2
        else:
            clover.score = len(correct_positions)
            clover.resolved = True
            for pos in POSITIONS:
                candidate[pos]["locked"] = pos in correct_positions
            clover.draft_board = candidate
            room.status = Room.STATUS_SCORING
            room.save(update_fields=["status"])

        clover.board_version += 1
        clover.save(
            update_fields=[
                "attempt_history",
                "draft_board",
                "attempt",
                "score",
                "resolved",
                "board_version",
            ]
        )

    return JsonResponse(
        {
            "success": True,
            "attempt": attempt_just_played,
            "next_attempt": clover.attempt,
            "resolved": clover.resolved,
            "score": clover.score,
            "correct_positions": correct_positions,
            "wrong_positions": wrong_positions,
            "draft_board": clover.draft_board,
            "board_version": clover.board_version,
        }
    )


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
            return JsonResponse({"error": "Only the host can start a new round."}, status=403)
        if room.status != Room.STATUS_FINISHED:
            return JsonResponse({"error": "Game is not finished yet."}, status=400)

        Guess.objects.filter(clover__player__room=room).delete()
        Clover.objects.filter(player__room=room).delete()
        room.players.update(is_visitor=False, score=0)

        room.status = Room.STATUS_LOBBY
        room.current_clover_index = 0
        room.round_number += 1
        room.save(update_fields=["status", "current_clover_index", "round_number"])

    return JsonResponse({"success": True, "round_number": room.round_number})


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
            player_to_kick = room.players.get(id=player_id)
        except Player.DoesNotExist:
            return JsonResponse({"error": "Player not found in this room."}, status=404)

        if player_to_kick.is_host:
            return JsonResponse({"error": "Host cannot be kicked."}, status=400)

        clover_players_before = clover_players_list(room)
        kicked_clover_idx = None
        for i, cp in enumerate(clover_players_before):
            if cp.id == player_to_kick.id:
                kicked_clover_idx = i
                break

        player_to_kick.delete()

        remaining_players = list(room.players.order_by("order"))
        for i, p in enumerate(remaining_players):
            if p.order != i:
                p.order = i
                p.save(update_fields=["order"])

        if kicked_clover_idx is None:
            # Kicked a lobby player or late-joining visitor without a clover
            return JsonResponse({"success": True})

        remaining_clovers = clover_players_list(room)
        if room.status != Room.STATUS_LOBBY and len(remaining_clovers) == 0:
            room.status = Room.STATUS_FINISHED
            room.save(update_fields=["status"])
            return JsonResponse({"success": True})

        if room.status == Room.STATUS_WRITING:
            if all(p.clover.clues_submitted for p in remaining_clovers):
                room.status = Room.STATUS_GUESSING
                room.current_clover_index = 0
                room.save(update_fields=["status", "current_clover_index"])

        elif room.status in (Room.STATUS_GUESSING, Room.STATUS_SCORING):
            if room.current_clover_index == kicked_clover_idx:
                if room.current_clover_index >= len(remaining_clovers):
                    room.status = Room.STATUS_FINISHED
                    room.save(update_fields=["status"])
                else:
                    next_clover_obj = remaining_clovers[room.current_clover_index].clover
                    room.status = (
                        Room.STATUS_SCORING
                        if next_clover_obj.resolved
                        else Room.STATUS_GUESSING
                    )
                    room.save(update_fields=["status", "current_clover_index"])
            elif room.current_clover_index > kicked_clover_idx:
                room.current_clover_index = max(0, room.current_clover_index - 1)
                room.save(update_fields=["current_clover_index"])

    return JsonResponse({"success": True})
