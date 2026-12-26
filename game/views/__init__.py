"""Re-export all view callables so URL routing and imports stay unified."""

from .daily_api import cleanup_cron, daily_check, daily_today
from .pages import daily_view, game_view, home, lobby, manifest_json, rejoin_player
from .room_api import (
    get_state,
    kick_player,
    leave_room,
    next_clover,
    play_again,
    send_reaction,
    start_game,
    submit_clues,
    submit_guess,
    toggle_ready,
    transfer_host,
    unsubmit_clues,
    update_board,
    update_settings,
)

__all__ = [
    "cleanup_cron",
    "daily_check",
    "daily_today",
    "daily_view",
    "game_view",
    "get_state",
    "home",
    "kick_player",
    "leave_room",
    "lobby",
    "manifest_json",
    "next_clover",
    "play_again",
    "rejoin_player",
    "send_reaction",
    "start_game",
    "submit_clues",
    "submit_guess",
    "toggle_ready",
    "transfer_host",
    "unsubmit_clues",
    "update_board",
    "update_settings",
]
