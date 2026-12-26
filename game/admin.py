from django.contrib import admin

from .models import Room, Player, Clover, Guess


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "status",
        "game_mode",
        "word_pack",
        "ai_clover_count",
        "decoy_count",
        "writing_timer_seconds",
        "round_number",
        "created_at",
    )
    list_filter = ("status", "game_mode")
    search_fields = ("code",)


@admin.register(Player)
class PlayerAdmin(admin.ModelAdmin):
    list_display = ("name", "room", "is_host", "is_visitor", "is_bot", "score", "order")
    list_filter = ("is_host", "is_visitor", "is_bot", "room__status")
    search_fields = ("name", "room__code")


@admin.register(Clover)
class CloverAdmin(admin.ModelAdmin):
    list_display = ("player", "clues_submitted", "attempt", "score", "resolved", "board_version")
    list_filter = ("clues_submitted", "resolved")


@admin.register(Guess)
class GuessAdmin(admin.ModelAdmin):
    list_display = ("guesser", "clover", "score", "submitted")
    list_filter = ("submitted",)
