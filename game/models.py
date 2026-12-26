import secrets
from django.db import models, IntegrityError
from django.utils import timezone


MAX_PLAYERS = 8
ROOM_CODE_LENGTH = 6
HOST_TIMEOUT_SECONDS = 20
DEFAULT_DECOY_COUNT = 1
ALLOWED_DECOY_COUNTS = (0, 1, 2)

MODE_COOP = 'coop'
MODE_COMPETITIVE = 'competitive'
GAME_MODE_CHOICES = [
    (MODE_COOP, 'Co-op'),
    (MODE_COMPETITIVE, 'Competitive'),
]
ALLOWED_MODES = (MODE_COOP, MODE_COMPETITIVE)
ALLOWED_TIMERS = (0, 120, 180, 300)
ALLOWED_WORD_PACKS = ('classic', 'pop_culture', 'food_travel', 'family', 'custom')
ALLOWED_AI_CLOVERS = (0, 1, 2)

_SAFE_CHARS = "ABCDEFGHJKLMNPRTUVWXYZ"  # no I, O, Q, S (avoid ambiguity)


def generate_room_code():
    return ''.join(secrets.choice(_SAFE_CHARS) for _ in range(ROOM_CODE_LENGTH))


def generate_rejoin_token():
    return secrets.token_urlsafe(18)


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

    MODE_COOP = MODE_COOP
    MODE_COMPETITIVE = MODE_COMPETITIVE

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
    game_mode = models.CharField(max_length=20, choices=GAME_MODE_CHOICES, default=MODE_COOP)
    writing_timer_seconds = models.IntegerField(default=0)
    writing_started_at = models.DateTimeField(null=True, blank=True)
    used_card_indices = models.JSONField(default=list)
    word_pack = models.CharField(max_length=24, default='classic')
    custom_words = models.JSONField(default=list)
    ai_clover_count = models.IntegerField(default=0)
    used_bot_puzzles = models.JSONField(default=list)
    session_history = models.JSONField(default=list)
    recent_reactions = models.JSONField(default=list)
    reaction_seq = models.IntegerField(default=0)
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
    rejoin_token = models.CharField(max_length=32, blank=True, default='')
    is_host = models.BooleanField(default=False)
    is_visitor = models.BooleanField(default=False)
    is_bot = models.BooleanField(default=False)
    score = models.IntegerField(default=0)
    order = models.IntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)
    last_active = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [('room', 'session_key')]

    def ensure_rejoin_token(self):
        if not self.rejoin_token:
            self.rejoin_token = generate_rejoin_token()
            self.save(update_fields=['rejoin_token'])
        return self.rejoin_token

    def __str__(self):
        return f"{self.name} in {self.room.code}"


class Clover(models.Model):
    """
    One player's clover board for a round.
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
    activity_log = models.JSONField(default=list)
    ready_voters = models.JSONField(default=list)

    def __str__(self):
        return f"Clover({self.player.name})"


class Guess(models.Model):
    """Per-player guess model used in Competitive mode (and preserved for migrations)."""
    guesser = models.ForeignKey(Player, on_delete=models.CASCADE, related_name='guesses_made')
    clover = models.ForeignKey(Clover, on_delete=models.CASCADE, related_name='guesses')
    data = models.JSONField(default=dict)
    score = models.IntegerField(default=0)
    submitted = models.BooleanField(default=False)

    class Meta:
        unique_together = [('guesser', 'clover')]

    def __str__(self):
        return f"Guess by {self.guesser.name} for {self.clover.player.name} (score={self.score})"


class DailyResult(models.Model):
    """Anonymous daily challenge result for community score distributions."""
    date = models.DateField(db_index=True)
    score = models.IntegerField()
    attempts = models.IntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['date', 'score'])]

    def __str__(self):
        return f"DailyResult({self.date}: {self.score}/6 in {self.attempts})"


class RateLimitBucket(models.Model):
    """Fixed-window per-IP rate-limit counter shared across serverless containers."""
    key = models.CharField(max_length=128, unique=True)
    count = models.IntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"RateLimitBucket({self.key}={self.count})"
