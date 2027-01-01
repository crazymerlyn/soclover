"""HTML page views and PWA manifest endpoint."""

import json

import segno
from django.db import transaction
from django.db.models import Max
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from ..models import MAX_PLAYERS, Player, Room, create_room_with_retry, generate_rejoin_token
from ..ratelimit import rate_limit
from ..words import WORD_PACK_LABELS
from .helpers import ensure_session, get_player, get_room_or_json404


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
                sk = ensure_session(request, room.code)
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
                    sk = ensure_session(request, room.code)
                    with transaction.atomic():
                        try:
                            locked_room = Room.objects.select_for_update().get(id=room.id)
                        except Room.DoesNotExist:
                            error = "Room not found. Check the code and try again."
                        else:
                            if locked_room.status == Room.STATUS_FINISHED:
                                error = "That game has already ended."
                            else:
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

    room_sessions = dict(request.session.get("room_sessions") or {})
    room_sessions[player.room.code] = player.session_key
    request.session["room_sessions"] = room_sessions
    request.session.modified = True
    player.rejoin_token = generate_rejoin_token()
    player.last_active = timezone.now()
    player.save(update_fields=["rejoin_token", "last_active"])
    dest = "lobby" if player.room.status == Room.STATUS_LOBBY else "game_view"
    return redirect(dest, code=player.room.code)


def daily_view(request):
    return render(request, "game/daily.html")


@require_GET
def manifest_json(request):
    payload = {
        "name": "So Clover Online",
        "short_name": "So Clover",
        "description": "Play the cooperative and daily So Clover word association game online with friends.",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#f3efe6",
        "theme_color": "#1f6f3e",
        "icons": [
            {
                "src": static("game/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": static("game/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": static("game/icon.svg"),
                "sizes": "any",
                "type": "image/svg+xml",
            },
        ],
    }
    return HttpResponse(
        json.dumps(payload),
        content_type="application/manifest+json",
    )
