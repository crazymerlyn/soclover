"""Database-backed per-IP rate limiting (with cache fallback) for serverless instances."""

import datetime
import logging
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from .models import RateLimitBucket

logger = logging.getLogger(__name__)


def client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def _increment_db_bucket(key, window_seconds):
    now = timezone.now()
    next_expiry = now + datetime.timedelta(seconds=window_seconds)
    with transaction.atomic():
        bucket = RateLimitBucket.objects.select_for_update().filter(key=key).first()
        if bucket is None:
            try:
                with transaction.atomic():
                    RateLimitBucket.objects.create(
                        key=key, count=1, expires_at=next_expiry
                    )
                    return 1
            except IntegrityError:
                bucket = RateLimitBucket.objects.select_for_update().get(key=key)

        if bucket.expires_at <= now:
            bucket.count = 1
            bucket.expires_at = next_expiry
            bucket.save(update_fields=["count", "expires_at"])
            return 1

        RateLimitBucket.objects.filter(id=bucket.id).update(count=F("count") + 1)
        bucket.refresh_from_db(fields=["count"])
        return bucket.count


def _increment_cache_bucket(key, window_seconds):
    added = cache.add(key, 1, timeout=window_seconds)
    if added:
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        return 1


def rate_limit(prefix, limit, window_seconds, html=False, methods=None):
    """Enforce fixed-window per-IP rate limits shared across serverless workers."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not getattr(settings, "RATE_LIMIT_ENABLED", True):
                return view_func(request, *args, **kwargs)
            if methods and request.method not in methods:
                return view_func(request, *args, **kwargs)

            key = f"rl:{prefix}:{client_ip(request)}"[:128]
            try:
                count = _increment_db_bucket(key, window_seconds)
            except DatabaseError as exc:
                logger.warning("DB rate limit fallback to cache: %s", exc)
                count = _increment_cache_bucket(key, window_seconds)

            if count > limit:
                if html:
                    return render(
                        request,
                        "game/home.html",
                        {
                            "error": "Too many requests. Please wait a moment and try again.",
                            "max_players": 8,
                            "code_preset": "",
                        },
                        status=429,
                    )
                return JsonResponse(
                    {"error": "Too many requests. Please slow down."},
                    status=429,
                )

            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator
