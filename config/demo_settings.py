"""
Settings for demonstrations.

Everything is kept in demo.sqlite3, a separate file, so nothing done here
can reach the hospital_queue database. Environment variables are optional.
"""

import os
import secrets

os.environ.setdefault('DJANGO_SECRET_KEY', secrets.token_urlsafe(50))
os.environ.setdefault('DB_PASSWORD', 'unused')

from .settings import *  # noqa: E402,F401,F403
from .settings import BASE_DIR  # noqa: E402

IS_DEMO = True
HOSPITAL_NAME = 'Demonstration Hospital'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'demo.sqlite3',
        # Writers queue for the file instead of failing.
        'OPTIONS': {'transaction_mode': 'IMMEDIATE', 'timeout': 20},
    }
}
