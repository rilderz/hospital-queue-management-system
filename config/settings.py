
import os
from pathlib import Path


# ============================================================
# BASE CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent


# ============================================================
# SECURITY CONFIGURATION
# ============================================================

SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY')

if not SECRET_KEY:
    raise RuntimeError(
        'DJANGO_SECRET_KEY environment variable is not configured.'
    )

DEBUG = os.environ.get(
    'DJANGO_DEBUG',
    'True',
).lower() == 'true'

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get(
        'DJANGO_ALLOWED_HOSTS',
        '127.0.0.1,localhost',
    ).split(',')
    if host.strip()
]

# Debug pages reveal code and settings, so they stay on this computer.
if DEBUG and not set(ALLOWED_HOSTS) <= {'127.0.0.1', 'localhost', '[::1]'}:
    raise RuntimeError(
        'Set DJANGO_DEBUG=False before allowing other hosts.'
    )


# ============================================================
# APPLICATION DEFINITION
# ============================================================

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # Hospital applications
    'accounts',
    'patients',
    'queues',
    'clinical',
    'emergency',
    'laboratory',
    'pharmacy',
    'billing',
    'audit',
]


# ============================================================
# MIDDLEWARE
# ============================================================

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'accounts.middleware.PrivatePagesMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'accounts.middleware.RequestGuardMiddleware',
]


# ============================================================
# URL AND TEMPLATE CONFIGURATION
# ============================================================

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'


# ============================================================
# DATABASE CONFIGURATION
# ============================================================

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get(
            'DB_NAME',
            'hospital_queue',
        ),
        'USER': os.environ.get(
            'DB_USER',
            'hospital_app',
        ),
        'PASSWORD': os.environ.get('DB_PASSWORD'),
        'HOST': os.environ.get(
            'DB_HOST',
            '127.0.0.1',
        ),
        'PORT': os.environ.get(
            'DB_PORT',
            '5432',
        ),
        'CONN_MAX_AGE': 60,
        'CONN_HEALTH_CHECKS': True,
    }
}


if not DATABASES['default']['PASSWORD']:
    raise RuntimeError(
        'DB_PASSWORD environment variable is not configured.'
    )


# ============================================================
# PASSWORD VALIDATION
# ============================================================

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'UserAttributeSimilarityValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'MinimumLengthValidator'
        ),
        'OPTIONS': {'min_length': 10},
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'CommonPasswordValidator'
        ),
    },
    {
        'NAME': (
            'django.contrib.auth.password_validation.'
            'NumericPasswordValidator'
        ),
    },
]


# ============================================================
# INTERNATIONALIZATION
# ============================================================

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Africa/Nairobi'

# Printed at the top of payment receipts.
HOSPITAL_NAME = os.environ.get(
    'HOSPITAL_NAME', 'Hospital Queue Management System'
)

# Minutes before the queue pages mark a ticket as delayed: waiting to be
# called, and called without service starting. 0 turns a warning off.
QUEUE_WAITING_WARNING_MINUTES = int(
    os.environ.get('QUEUE_WAITING_WARNING_MINUTES', '120')
)
QUEUE_CALLED_WARNING_MINUTES = int(
    os.environ.get('QUEUE_CALLED_WARNING_MINUTES', '30')
)

USE_I18N = True

USE_TZ = True


# ============================================================
# STATIC AND MEDIA FILES
# ============================================================

STATIC_URL = 'static/'

STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = 'media/'

MEDIA_ROOT = BASE_DIR / 'media'


# ============================================================
# DEFAULT MODEL CONFIGURATION
# ============================================================

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ============================================================
# CUSTOM AUTHENTICATION MODEL
# ============================================================

AUTH_USER_MODEL = 'accounts.User'


# ============================================================
# AUTHENTICATION REDIRECTS
# ============================================================

LOGIN_URL = '/accounts/login/'

LOGIN_REDIRECT_URL = '/accounts/dashboard/'

LOGOUT_REDIRECT_URL = '/accounts/login/'


# ============================================================
# SIGN-IN PROTECTION
# ============================================================

# Failed sign-ins allowed for one username from one computer, and how long
# further attempts are refused. Counts are held in each server process.
LOGIN_FAILURE_LIMIT = int(os.environ.get('LOGIN_FAILURE_LIMIT', '5'))
LOGIN_LOCKOUT_MINUTES = int(os.environ.get('LOGIN_LOCKOUT_MINUTES', '15'))

# Staff share computers: sign out after this long without opening a page,
# or when the browser closes.
SESSION_COOKIE_AGE = 60 * int(os.environ.get('SESSION_IDLE_MINUTES', '60'))
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True


# ============================================================
# PRODUCTION SECURITY SETTINGS
# ============================================================

if not DEBUG:
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    X_FRAME_OPTIONS = 'DENY'

    # Browsers remember to use HTTPS for this long. Raise it, for example
    # to 31536000 (a year), once HTTPS is known to work.
    SECURE_HSTS_SECONDS = int(
        os.environ.get('DJANGO_HSTS_SECONDS', '3600')
    )

    # Only for a proxy that always sets this header itself. Otherwise
    # visitors could claim to be using HTTPS.
    if os.environ.get('DJANGO_BEHIND_PROXY', '').lower() == 'true':
        SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
