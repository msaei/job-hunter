import os
from pathlib import Path
from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env', override=False)
# Local development only. Configure deployment settings before hosting publicly.
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'local-development-only-job-hunter')
DEBUG = True
ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']
INSTALLED_APPS = [
    'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
    'applications',
    'discovery',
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
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [], 'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
    ]},
}]
WSGI_APPLICATION = 'config.wsgi.application'
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / 'db.sqlite3'}}
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'America/New_York'
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
MEDIA_ROOT = BASE_DIR / 'media'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# API credentials belong in the environment, never in source control.
OPENAI_API_KEY = os.environ.get('OPENAI_API_KEY', '')
# Django's reloader inherits the parent process's previous dotenv values.
# Read the local model choice directly so a stale export cannot override it.
OPENAI_MODEL = (dotenv_values(BASE_DIR / '.env').get('OPENAI_MODEL')
                or os.environ.get('OPENAI_MODEL') or 'gpt-5.4-mini')
JSEARCH_API_KEY = os.environ.get('JSEARCH_API_KEY', '')
# Includes failed calls and resets at local midnight. Set to 0 to block all AI calls.
AI_DAILY_CALL_LIMIT = int(os.environ.get('AI_DAILY_CALL_LIMIT') or 50)

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {'plain': {'format': '{asctime} {levelname} {name}: {message}', 'style': '{'}},
    'handlers': {'discovery_console': {'class': 'logging.StreamHandler', 'formatter': 'plain'}},
    'loggers': {'discovery': {'handlers': ['discovery_console'], 'level': 'INFO'}},
}
