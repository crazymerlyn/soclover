import secrets
from django.db import models, IntegrityError
from django.utils import timezone


MAX_PLAYERS = 8
ROOM_CODE_LENGTH = 6
HOST_TIMEOUT_SECONDS = 20
DEFAULT_DECOY_COUNT = 1
ALLOWED_DECOY_COUNTS = (0, 1, 2)

_SAFE_CHARS = "ABCDEFGHJKLMNPRTUVWXYZ"  # no I, O, Q, S (avoid ambiguity)


def generate_room_code():
    return ''.join(secrets.choice(_SAFE_CHARS) for _ in range(ROOM_CODE_LENGTH))


def create_room_with_retry(max_attempts=10):
    for _ in range(max_attempts):
        code = generate_room_code()
        try:
            room = Room.objects.create(code=code)
            return room
        except IntegrityError:
            continue
    raise RuntimeError("Could not generate unique room code")


class Room(models.Model):
    STATUS_LOBBY    = 'lobby'
    STATUS_WRITING  = 'writing'
    STATUS_GUESSING = 'guessing'
    STATUS_SCORING  = 'scoring'
    STATUS_FINISHED = 'finished'

    STATUS_CHOICES = [
        (STATUS_LOBBY, 'Lobby'),
        (STATUS_WRITING, 'Writing'),
        (STATUS_GUESSING, 'Guessing'),
        (STATUS_SCORING, 'Scoring'),
        (STATUS_FINISHED, 'Finished'),
    ]

    code = models.CharField(max_length=6, unique=True, default=generate_room_code)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_LOBBY)
    # Index into players with a Clover ordered by 'order'
    current_clover_index = models.IntegerField(default=0)
    decoy_count = models.IntegerField(default=DEFAULT_DECOY_COUNT)
    round_number = models.IntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        from django.core.exceptions import ValidationError
        clover_count = self.players.filter(clover__isnull=False).count()
        if clover_count and (self.current_clover_index < 0 or self.current_clover_index >= clover_count):
            raise ValidationError('current_clover_index is out of range')

    def __str__(self):
        return f"Room {self.code} ({self.status})"


class Player(models.Model):
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name='players')
    name = models.CharField(max_length=50)
    session_key = models.CharField(max_length=128)
    is_host = models.BooleanField(default=False)
    is_visitor = models.BooleanField(default=False)
    score = models.IntegerField(default=0)
    order = models.IntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)
    last_active = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [('room', 'session_key')]

    def __str__(self):
        return f"{self.name} in {self.room.code}"


class Clover(models.Model):
    """
    One player's clover board for a round.

    data layout (JSONField):
    {
      "arrangement": {
        "nw": {"words": ["PIRATE","PIANO","CACTUS","LASER"], "rotation": 0, "card_idx": 0},
        "ne": {"words": ["PENGUIN","SUBWAY","VELVET","VOLCANO"], "rotation": 1, "card_idx": 1},
        "sw": {"words": [...], "rotation": 2, "card_idx": 2},
        "se": {"words": [...], "rotation": 3, "card_idx": 3}
      },
      "clues": {"n": "music", "e": "cold", "s": "desert", "w": "ocean"},
      "cards": [           <-- filled after clues submitted, includes room.decoy_count decoys
        {"idx": 0, "words": ["PIRATE","PIANO","CACTUS","LASER"]},
        ...
      ]
    }

    Card rotation (0=0°, 1=90° CW, 2=180°, 3=270° CW):
      words[0]=top, words[1]=right, words[2]=bottom, words[3]=left (at rotation=0).
      word_facing(card, direction): words[(DIR_INDEX[direction] - rotation) % 4]

    Board layout (2×2 grid of square cards):
      N = NW.word_facing_N + NE.word_facing_N
      E = NE.word_facing_E + SE.word_facing_E
      S = SW.word_facing_S + SE.word_facing_S
      W = NW.word_facing_W + SW.word_facing_W

    Co-op guessing fields:
      - attempt: 1 or 2
      - score: 0..6 (6 on 1st-try solve, 0..4 on 2nd try)
      - resolved: True once scored
      - board_version: incremented on every draft_board / attempt update
      - draft_board: {"nw": {"idx": int, "rotation": 0..3, "locked": bool, "by": str} | None, ...}
      - attempt_history: [{"attempt": 1, "submitted_by": str, "board": {...},
                           "correct_positions": [...], "wrong_positions": [...]}]
    """
    player = models.OneToOneField(Player, on_delete=models.CASCADE, related_name='clover')
    data = models.JSONField(default=dict)
    clues_submitted = models.BooleanField(default=False)
    attempt = models.IntegerField(default=1)
    score = models.IntegerField(default=0)
    resolved = models.BooleanField(default=False)
    board_version = models.IntegerField(default=0)
    draft_board = models.JSONField(default=dict)
    attempt_history = models.JSONField(default=list)

    def __str__(self):
        return f"Clover({self.player.name})"


class Guess(models.Model):
    """Legacy per-player guess model kept intact for non-destructive migrations."""
    guesser = models.ForeignKey(Player, on_delete=models.CASCADE, related_name='guesses_made')
    clover = models.ForeignKey(Clover, on_delete=models.CASCADE, related_name='guesses')
    data = models.JSONField(default=dict)
    score = models.IntegerField(default=0)
    submitted = models.BooleanField(default=False)

    class Meta:
        unique_together = [('guesser', 'clover')]

    def __str__(self):
        return f"Guess by {self.guesser.name} for {self.clover.player.name} (score={self.score})"
