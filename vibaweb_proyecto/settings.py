"""
Django settings for vibaweb_proyecto project.
"""

from pathlib import Path
import os
import dj_database_url
from decouple import config, Csv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = config('SECRET_KEY', default='django-insecure-+m#(j1y6f$v=)7q0w$e4c^z!s@l^&j*8g5r_2&x=!k9#b3p+t')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = config('DEBUG', default=True, cast=bool)

ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='127.0.0.1,localhost', cast=Csv())

BNC_API_KEY = config('BNC_API_KEY', default='')


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',

    # Terceros
    'pwa',
    'import_export',
    'anymail',  # Integración con Resend

    # Local
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',

    # MIDDLEWARES PERSONALIZADOS DE VIBA-WEB
    'core.middleware.SesionUnicaMiddleware',
    'core.middleware.SessionTimeoutMiddleware',
    'core.middleware.NoCacheMiddleware',
    'core.middleware.LimpiarMensajesMiddleware',
    'core.middleware.DynamicTemplateMiddleware',
]

AUTO_LOGOUT_DELAY = 120  # 15 minutos * 60 segundos
ROOT_URLCONF = 'vibaweb_proyecto.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [
            BASE_DIR / 'templates' / 'marino_guerrero',
            BASE_DIR / 'templates' / 'expresos_merida',
            BASE_DIR / 'templates',
        ],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.personalizacion',
                'core.context_processors.tasa_bcv',
                'core.context_processors.timeout_inactividad',
            ],
        },
    },
]

WSGI_APPLICATION = 'vibaweb_proyecto.wsgi.application'

# Database
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases

raw_db_url = (os.environ.get('DATABASE_URL') or os.environ.get('MYSQL_URL') or '').strip()
IS_RAILWAY = bool(os.environ.get('RAILWAY_ENVIRONMENT') or raw_db_url or os.environ.get('MYSQLHOST'))

if raw_db_url.startswith(('mysql://', 'mysql2://', 'postgres://', 'postgresql://')):
    DATABASES = {
        'default': dj_database_url.parse(
            raw_db_url,
            conn_max_age=600,
            conn_health_checks=True,
        )
    }
elif os.environ.get('MYSQLHOST'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': os.environ.get('MYSQLDATABASE', 'railway'),
            'USER': os.environ.get('MYSQLUSER', 'root'),
            'PASSWORD': os.environ.get('MYSQLPASSWORD', ''),
            'HOST': os.environ.get('MYSQLHOST'),
            'PORT': os.environ.get('MYSQLPORT', '3306'),
            'CONN_MAX_AGE': 600,
            'CONN_HEALTH_CHECKS': True,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': config('DB_NAME', default='vibaweb_db'),
            'USER': config('DB_USER', default='root'),
            'PASSWORD': config('DB_PASSWORD', default=''),
            'HOST': config('DB_HOST', default='127.0.0.1'),
            'PORT': config('DB_PORT', default='3307'),
        }
    }

# Password validation
# https://docs.djangoproject.com/en/5.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/5.0/topics/i18n/

LANGUAGE_CODE = 'es-ve'

TIME_ZONE = 'America/Caracas'

USE_I18N = True

USE_TZ = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.0/howto/static-files/

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ============================================================
# SEGURIDAD: CONFIGURACIÓN DE SESIONES (Estilo Bancario)
# ============================================================

SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True

if not DEBUG:
    SESSION_COOKIE_SECURE = True

SESSION_COOKIE_AGE = 7200

# ============================================================
# CONFIGURACIÓN CSRF (Para formularios y AJAX)
# ============================================================
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='http://127.0.0.1:8000,http://localhost:8000',
    cast=Csv()
)

if IS_RAILWAY:
    ALLOWED_HOSTS += [
        'boletoexpreso.com',
        'www.boletoexpreso.com',
        'expresosmerida.net',
        'www.expresosmerida.net',
        'aeroviasdevenezuela.com',
        'www.aeroviasdevenezuela.com',
        'globalenlinea.net',
        'www.globalenlinea.net',
        'web-production-9925b9be.up.railway.app',
        '.up.railway.app',
    ]
    CSRF_TRUSTED_ORIGINS += [
        'https://boletoexpreso.com',
        'https://www.boletoexpreso.com',
        'https://expresosmerida.net',
        'https://www.expresosmerida.net',
        'https://aeroviasdevenezuela.com',
        'https://www.aeroviasdevenezuela.com',
        'https://globalenlinea.net',
        'https://www.globalenlinea.net',
        'https://web-production-9925b9be.up.railway.app',
        'https://web-production-d0d92.up.railway.app',
    ]
    CSRF_COOKIE_SECURE = True
    CSRF_COOKIE_SAMESITE = 'None'

# ============================================================
# CONFIGURACIÓN PWA (django-pwa)
# ============================================================
PWA_APP_NAME = 'Viba-Web'
PWA_APP_DESCRIPTION = 'Venta de boletos de autobús en línea'
PWA_APP_THEME_COLOR = '#003366'
PWA_APP_BACKGROUND_COLOR = '#ffffff'
PWA_APP_DISPLAY = 'standalone'
PWA_APP_SCOPE = '/'
PWA_APP_ORIENTATION = 'portrait'
PWA_APP_START_URL = '/'
PWA_APP_STATUS_BAR_COLOR = 'default'
PWA_APP_ICONS = [
    {
        'src': '/static/img/pwa/icon-192x192.png',
        'sizes': '192x192'
    },
    {
        'src': '/static/img/pwa/icon-512x512.png',
        'sizes': '512x512'
    }
]
PWA_APP_ICONS_APPLE = [
    {
        'src': '/static/img/pwa/icon-192x192.png',
        'sizes': '192x192'
    }
]
PWA_APP_SPLASH_SCREEN = [
    {
        'src': '/static/img/pwa/icon-512x512.png',
        'media': '(device-width: 320px) and (device-height: 568px) and (-webkit-device-pixel-ratio: 2)'
    }
]
PWA_APP_DIR = 'ltr'
PWA_APP_LANG = 'es-VE'
PWA_SERVICE_WORKER_PATH = os.path.join(BASE_DIR, 'static/js', 'serviceworker.js')

# ============================================================
# LOGGING (Para depuración en producción)
# ============================================================
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
}

# ============================================================
# CONFIGURACIÓN DE CORREO (Anymail + Resend)
# ============================================================
EMAIL_BACKEND = "anymail.backends.resend.EmailBackend"

ANYMAIL = {
    "RESEND_API_KEY": config('RESEND_API_KEY', default=''),
}

RESEND_VERIFIED_EMAIL = config('RESEND_VERIFIED_EMAIL', default='info@boletoexpreso.com').strip()
DEFAULT_FROM_EMAIL = f'Viba-Web <{RESEND_VERIFIED_EMAIL}>'

# ============================================================
# REDIRECCIÓN DE LOGIN
# ============================================================
LOGIN_URL = '/login/'
