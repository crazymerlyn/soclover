"""Daily Challenge endpoints (with community stats & archive) and cleanup cron."""

import datetime
import json
import os
import secrets

from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from ..daily_puzzles import DAILY_EPOCH, get_daily_puzzle
from ..game_logic import evaluate_arrangement
from ..models import DailyResult, RateLimitBucket, Room
from ..ratelimit import rate_limit
from .helpers import _validate_candidate_arrangement

SCORE_BUCKETS = (6, 4, 3, 2, 1, 0)


def _parse_daily_date(raw_date, today=None):
    if today is None:
        today = timezone.now().date()
    if not raw_date:
        return today
    try:
        parsed = datetime.date.fromisoformat(str(raw_date).strip())
    except ValueError:
        return None
    if parsed < DAILY_EPOCH:
        return None
    if parsed > today:
        return today
    return parsed


def _daily_community_stats(target_date, player_score=None):
    rows = (
        DailyResult.objects.filter(date=target_date)
        .values("score")
        .annotate(count=Count("id"))
    )
    dist = {str(s): 0 for s in SCORE_BUCKETS}
    total = 0
    total_score = 0
    for row in rows:
        sc = int(row["score"])
        cnt = int(row["count"])
        total += cnt
        total_score += sc * cnt
        if str(sc) in dist:
            dist[str(sc)] += cnt

    avg_score = round(total_score / total, 1) if total else 0.0
    perfect_pct = round(dist["6"] * 100 / total) if total else 0

    out = {
        "total_players": total,
        "avg_score": avg_score,
        "perfect_pct": perfect_pct,
        "distribution": dist,
    }
    if player_score is not None and total > 0:
        ge_count = sum(
            cnt for s_str, cnt in dist.items() if int(s_str) >= int(player_score)
        )
        lt_count = sum(
            cnt for s_str, cnt in dist.items() if int(s_str) < int(player_score)
        )
        out["top_pct"] = max(1, round(ge_count * 100 / total))
        out["beat_pct"] = round(lt_count * 100 / total)
    return out


def _archive_dates(today, limit=30):
    items = []
    for offset in range(limit):
        d = today - datetime.timedelta(days=offset)
        if d < DAILY_EPOCH:
            break
        info = get_daily_puzzle(d)
        items.append(
            {
                "date": info["date_str"],
                "puzzle_number": info["puzzle_number"],
                "title": info["puzzle"]["title"],
                "is_today": offset == 0,
            }
        )
    return items


@require_GET
def daily_today(request):
    today = timezone.now().date()
    target_date = _parse_daily_date(request.GET.get("date"), today=today)
    if target_date is None:
        return JsonResponse({"error": "Invalid date format."}, status=400)
    daily = get_daily_puzzle(target_date)
    return JsonResponse(
        {
            "date": daily["date_str"],
            "today": today.isoformat(),
            "is_archive": target_date < today,
            "puzzle_number": daily["puzzle_number"],
            "title": daily["puzzle"]["title"],
            "clues": daily["puzzle"]["clues"],
            "cards": daily["pool_cards"],
            "community_stats": _daily_community_stats(target_date),
            "archive_dates": _archive_dates(today),
        }
    )


@require_POST
@rate_limit("daily_check", limit=30, window_seconds=60)
def daily_check(request):
    try:
        body = json.loads(request.body or "{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid JSON."}, status=400)

    today = timezone.now().date()
    target_date = _parse_daily_date(body.get("date"), today=today)
    if target_date is None:
        return JsonResponse({"error": "Invalid date."}, status=400)

    attempt = body.get("attempt", 1)
    if attempt not in (1, 2):
        return JsonResponse({"error": "Attempt must be 1 or 2."}, status=400)

    is_archive = target_date < today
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
    if attempt == 1 and len(correct_positions) < 4:
        return JsonResponse(
            {
                "success": True,
                "resolved": False,
                "is_archive": is_archive,
                "score": 0,
                "correct_positions": correct_positions,
                "wrong_positions": wrong_positions,
            }
        )

    final_score = 6 if (attempt == 1 and len(correct_positions) == 4) else len(correct_positions)
    if not is_archive:
        DailyResult.objects.create(
            date=target_date,
            score=final_score,
            attempts=attempt,
        )

    return JsonResponse(
        {
            "success": True,
            "resolved": True,
            "is_archive": is_archive,
            "score": final_score,
            "correct_positions": correct_positions,
            "wrong_positions": wrong_positions,
            "solution": {
                "arrangement": daily["arrangement"],
                "edges": daily["edges"],
            },
            "community_stats": _daily_community_stats(target_date, player_score=final_score),
        }
    )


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
    now = timezone.now()
    cutoff = now - datetime.timedelta(hours=hours)

    old_rooms = Room.objects.filter(created_at__lt=cutoff)
    room_count = old_rooms.count()
    old_rooms.delete()

    deleted_buckets, _ = RateLimitBucket.objects.filter(expires_at__lt=now).delete()
    return JsonResponse(
        {
            "ok": True,
            "deleted_rooms": room_count,
            "deleted_rate_buckets": deleted_buckets,
        }
    )
