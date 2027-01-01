from pathlib import Path
import os
import sys

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Vercel provides VERCEL_URL / VERCEL_PROJECT_PRODUCTION_URL
ON_VERCEL = bool(os.environ.get('VERCEL'))

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    if ON_VERCEL and os.environ.get('VERCEL_ENV') in ('production', 'preview'):
        # Vercel's Python builder runs `python -c` settings introspection during
        # build before runtime secrets are always exposed; enforce at runtime.
        if os.environ.get('VERCEL_REGION') or sys.argv[:1] != ['-c']:
            raise ImproperlyConfigured('DJANGO_SECRET_KEY environment variable must be set on Vercel')
        SECRET_KEY = 'django-insecure-soclover-build-introspection-placeholder'
    elif ON_VERCEL:
        raise ImproperlyConfigured('DJANGO_SECRET_KEY environment variable must be set on Vercel')
    else:
        SECRET_KEY = 'django-insecure-soclover-dev-key-change-in-production'

DEBUG = os.environ.get('DJANGO_DEBUG', 'False' if ON_VERCEL else 'True').lower() in ('true', '1', 'yes')

if DEBUG:
    import warnings
    warnings.warn(
        "DJANGO_DEBUG is True. Set DJANGO_DEBUG=False in production!",
        stacklevel=2,
    )

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
    if h.strip()
]
if ON_VERCEL:
    for _host in (
        os.environ.get('VERCEL_URL'),
        os.environ.get('VERCEL_PROJECT_PRODUCTION_URL'),
        '.vercel.app',
        'soclover.crazymerlyn.com',
    ):
        if _host and _host not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(_host)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.messages',
    'django.contrib.sessions',
    'django.contrib.staticfiles',
    'game',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'soclover.urls'
WSGI_APPLICATION = 'soclover.wsgi.application'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.template.context_processors.csrf',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

import dj_database_url
_DEFAULT_DB = f'sqlite:////tmp/db.sqlite3' if ON_VERCEL else f'sqlite:///{BASE_DIR / "db.sqlite3"}'
DATABASES = {
    'default': dj_database_url.config(
        default=_DEFAULT_DB,
        conn_max_age=0 if ON_VERCEL else 60,
        conn_health_checks=True,
    )
}

if DATABASES['default']['ENGINE'].endswith('sqlite3'):
    DATABASES['default'].setdefault('OPTIONS', {})['timeout'] = 20

SESSION_ENGINE = 'django.contrib.sessions.backends.signed_cookies'
SESSION_COOKIE_AGE = 86400  # 24 hours

# Security headers that should always be enabled
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # Needed for AJAX CSRF
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
X_FRAME_OPTIONS = 'DENY'

if ON_VERCEL:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',')
    if o.strip()
]
for _h in ALLOWED_HOSTS:
    if _h in ('localhost', '127.0.0.1', '*'):
        continue
    _origin = f'https://*{_h}' if _h.startswith('.') else f'https://{_h}'
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)
if ON_VERCEL and 'https://soclover.crazymerlyn.com' not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append('https://soclover.crazymerlyn.com')

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'soclover-cache',
    }
}
RATE_LIMIT_ENABLED = (
    os.environ.get('DJANGO_RATE_LIMIT', 'True').lower() in ('true', '1', 'yes')
    and ('test' not in sys.argv)
)

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
