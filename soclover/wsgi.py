import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'soclover.settings')

application = get_wsgi_application()

# Auto-run migrations on Vercel cold starts for external PostgreSQL
if os.environ.get('VERCEL'):
    from django.core.management import call_command

    try:
        call_command('migrate', verbosity=0)
    except Exception:
        logging.getLogger('soclover.wsgi').exception('Auto-migration failed on Vercel cold start')
