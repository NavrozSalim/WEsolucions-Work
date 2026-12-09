"""Run local security checks without loading real credentials or contacting services.

Usage: venv/Scripts/python.exe scripts/security_audit/run.py [Django test labels]
Default: targeted security probes. --deploy runs Django deployment checks using
synthetic production settings, NOT the actual server environment.
"""
import os
import sys
import tempfile
import platform
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))
sys.path.insert(0, str(Path(__file__).parent))
sys.dont_write_bytecode = True

# Retain only operating-system necessities, never application credentials.
preserved = {k: v for k, v in os.environ.items() if k.upper() in {
    'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'COMSPEC', 'PATHEXT',
    'SYSTEMDRIVE', 'PROCESSOR_ARCHITECTURE',
}}
os.environ.clear()
os.environ.update(preserved)
os.environ.update({
    'DJANGO_SETTINGS_MODULE': 'core.settings',
    'DEBUG': 'False', 'JWT_SECRET': 'local-audit-only-' + 'x' * 64,
    'ENCRYPTION_KEY': 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',
    'DATABASE_URL': 'sqlite:///:memory:', 'REDIS_URL': 'memory://',
    'ALLOWED_HOSTS': 'testserver,localhost,127.0.0.1',
    'FRONTEND_URL': 'https://frontend.audit.invalid',
    'CORS_ALLOWED_ORIGINS': 'https://frontend.audit.invalid',
    'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend',
    'PYTHON_DOTENV_DISABLED': '1',
})

import dotenv
dotenv.load_dotenv = lambda *args, **kwargs: False

# Cache Python's OS identification before denying subprocesses (Windows may
# otherwise invoke cmd /c ver while importing Celery).
platform.uname()

blocked_events = []

def safety_hook(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto',
                 'subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn'}:
        blocked_events.append(event)
        raise RuntimeError('Security audit blocked external I/O: ' + event)

sys.addaudithook(safety_hook)

from django.conf import settings
from django.core.management import call_command
from django.test.runner import DiscoverRunner
import django

with tempfile.TemporaryDirectory(prefix='saas-security-audit-') as scratch:
    settings.DATABASES = {'default': {
        'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:',
        'TEST': {'NAME': ':memory:'},
    }}
    settings.CACHES = {'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'isolated-security-audit',
    }}
    settings.MEDIA_ROOT = Path(scratch) / 'media'
    settings.STATIC_ROOT = Path(scratch) / 'static'
    settings.EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
    settings.CELERY_BROKER_URL = 'memory://'
    settings.CELERY_RESULT_BACKEND = 'cache+memory://'
    settings.CELERY_BEAT_SCHEDULE = {}
    # Queueing stays in memory; no worker is started and tasks are not eager.
    settings.CELERY_TASK_ALWAYS_EAGER = False
    django.setup()
    if '--deploy' in sys.argv:
        call_command('check', deploy=True)
        result = 0
    else:
        # Test client bypasses HTTPS only; all other production guards stay on.
        settings.SECURE_SSL_REDIRECT = False
        labels = sys.argv[1:] or ['audit_tests']
        result = DiscoverRunner(verbosity=2, interactive=False).run_tests(labels)
    print('Blocked external I/O attempts:', len(blocked_events))
    sys.exit(bool(result))
