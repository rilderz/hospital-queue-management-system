"""
Settings for the automated tests. They never use the hospital database.

By default the tests run in memory on SQLite, which skips the concurrency
tests. To run those, name a separate PostgreSQL server or role that may
create databases: TEST_DB_USER, TEST_DB_PASSWORD, TEST_DB_HOST and
TEST_DB_PORT. Do not use the hospital_app role.
"""

import os
import secrets

os.environ.setdefault('DJANGO_SECRET_KEY', secrets.token_urlsafe(50))
os.environ.setdefault('DB_PASSWORD', 'unused')

from .settings import *  # noqa: E402,F401,F403

PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

if os.environ.get('TEST_DB_USER'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': 'postgres',
            'USER': os.environ['TEST_DB_USER'],
            'PASSWORD': os.environ.get('TEST_DB_PASSWORD', ''),
            'HOST': os.environ.get('TEST_DB_HOST', '127.0.0.1'),
            'PORT': os.environ.get('TEST_DB_PORT', '5432'),
            'TEST': {
                'NAME': os.environ.get('TEST_DB_NAME', 'test_hospital'),
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
        }
    }
