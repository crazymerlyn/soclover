"""Lightweight cache-backed per-IP rate limiting for write endpoints."""

from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render


def client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def rate_limit(prefix, limit, window_seconds, html=False, methods=None):
    """Enforce simple fixed-window rate limits using Django's cache backend."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not getattr(settings, "RATE_LIMIT_ENABLED", True):
                return view_func(request, *args, **kwargs)
            if methods and request.method not in methods:
                return view_func(request, *args, **kwargs)

            key = f"rl:{prefix}:{client_ip(request)}"
            added = cache.add(key, 1, timeout=window_seconds)
            if added:
                count = 1
            else:
                try:
                    count = cache.incr(key)
                except ValueError:
                    cache.set(key, 1, timeout=window_seconds)
                    count = 1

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
