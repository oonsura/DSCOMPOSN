"""
Django settings for dscomposn
รวมระบบ COMPOSN (สิทธิ์ค่าย) + Food (เวลาเรียน / คะแนน / สั่งอาหาร)
"""
import importlib.util
import os
import secrets
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
TESTING = 'test' in sys.argv

# โหลดค่าจาก .env (ถ้ามี) — รองรับทั้ง dscomposn/.env และ .env ที่รากโปรเจกต์
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / '.env')
    load_dotenv(BASE_DIR.parent / '.env')
except ImportError:  # pragma: no cover
    pass


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).lower() in ('1', 'true', 'yes', 'on')


_raw_data_dir = os.environ.get('DJANGO_DATA_DIR', '').strip()
DATA_DIR = Path(_raw_data_dir).expanduser() if _raw_data_dir else BASE_DIR
if _raw_data_dir and not TESTING:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load_or_create_secret_key(data_dir):
    env_key = os.environ.get('DJANGO_SECRET_KEY', '').strip()
    if env_key:
        return env_key
    if TESTING:
        return 'django-test-only-ephemeral-key-' + secrets.token_hex(16)
    key_file = data_dir / '.secret_key'
    try:
        if key_file.exists():
            stored = key_file.read_text(encoding='utf-8').strip()
            if len(stored) >= 32:
                return stored
        key_file.parent.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_urlsafe(50)
        key_file.write_text(generated, encoding='utf-8')
        return generated
    except OSError:
        return secrets.token_urlsafe(50)


SECRET_KEY = _load_or_create_secret_key(DATA_DIR)
DEBUG = env_bool('DJANGO_DEBUG', ('runserver' in sys.argv) or TESTING)
ENABLE_DJANGO_ADMIN = env_bool('DJANGO_ENABLE_ADMIN', DEBUG)
_raw_hosts = os.environ.get('DJANGO_ALLOWED_HOSTS', '').strip()
if _raw_hosts:
    ALLOWED_HOSTS = [h.strip() for h in _raw_hosts.split(',') if h.strip()]
elif env_bool('DJANGO_ALLOW_ALL_HOSTS', False):
    ALLOWED_HOSTS = ['*']
else:
    ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]', 'testserver']
CSRF_TRUSTED_ORIGINS = [h.strip() for h in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',') if h.strip()]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'composn.apps.ComposnConfig',
    'food.apps.FoodConfig',
    'activities.apps.ActivitiesConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    *(
        ['whitenoise.middleware.WhiteNoiseMiddleware']
        if importlib.util.find_spec('whitenoise') is not None else []
    ),
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # ระบบความปลอดภัยของ dscomposn
    'composn.middleware.AdminViewAsMiddleware',
    'composn.middleware.SingleSessionMiddleware',
    'composn.middleware.ForcePasswordChangeMiddleware',
    # จดจำตัวเลือก/ตัวกรองล่าสุดของแต่ละหน้า เมื่อกลับมาจะอยู่ที่เดิม
    'composn.middleware.RememberPageStateMiddleware',
    'composn.middleware.SecurityHeadersMiddleware',
]

ROOT_URLCONF = 'dscomposn.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'composn.context_processors.site_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'dscomposn.wsgi.application'

# ฐานข้อมูล: SQLite WAL (พัฒนา/ขนาดกลาง) / PostgreSQL (Production ตั้งค่า DATABASE_ENGINE=postgresql)
if os.environ.get('DATABASE_ENGINE', 'sqlite').lower().startswith('postgres'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('DATABASE_NAME', 'dscomposn'),
            'USER': os.environ.get('DATABASE_USER', 'postgres'),
            'PASSWORD': os.environ.get('DATABASE_PASSWORD', ''),
            'HOST': os.environ.get('DATABASE_HOST', 'localhost'),
            'PORT': os.environ.get('DATABASE_PORT', '5432'),
            'CONN_MAX_AGE': 60,
        }
    }
else:
    _raw_sqlite_path = os.environ.get('SQLITE_PATH', '').strip()
    _sqlite_path = Path(_raw_sqlite_path).expanduser() if _raw_sqlite_path else (DATA_DIR / 'db.sqlite3')
    if not TESTING:
        _sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': _sqlite_path,
            'OPTIONS': {'timeout': 30},
        }
    }

# แคชในหน่วยความจำเพื่อลดการ Query ซ้ำเมื่อมีผู้ใช้พร้อมกันจำนวนมาก (ระหว่างรัน Test ใช้ DummyCache)
if TESTING:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.dummy.DummyCache',
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'dscomposn-cache',
            'TIMEOUT': 300,
            'OPTIONS': {'MAX_ENTRIES': 5000},
        }
    }

# Custom User Model: camp1_code เป็น USERNAME_FIELD
AUTH_USER_MODEL = 'composn.User'
AUTHENTICATION_BACKENDS = ['composn.backends.CampCodeAuthBackend']

# ไม่บังคับความซับซ้อนของรหัสผ่าน (รหัสเริ่มต้นคือ 1234 / รหัสค่าย) แต่ต้องยาวอย่างน้อย 4
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 4}},
]

LOGIN_URL = 'composn:login'
LOGIN_REDIRECT_URL = 'composn:home'
LOGOUT_REDIRECT_URL = 'composn:login'

# Session: Auto Logout หลังไม่มีการทำงาน (รองรับ cached_db และไม่เขียน DB ทุก GET)
AUTO_LOGOUT_SECONDS = int(os.environ.get('AUTO_LOGOUT_SECONDS', 900))
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
SESSION_COOKIE_AGE = AUTO_LOGOUT_SECONDS
SESSION_SAVE_EVERY_REQUEST = False
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'SAMEORIGIN'
SESSION_COOKIE_SECURE = env_bool('DJANGO_SECURE_COOKIES', False)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
if SESSION_COOKIE_SECURE:
    SECURE_HSTS_SECONDS = int(os.environ.get('DJANGO_HSTS_SECONDS', 31536000))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_SSL_REDIRECT = env_bool('DJANGO_SSL_REDIRECT', False)

# การป้องกันการเดารหัสผ่านซ้ำ (Brute-force Lockout) — IP limit รองรับเครือข่ายโรงเรียน (NAT)
LOGIN_MAX_FAILURES_PER_USER = int(os.environ.get('LOGIN_MAX_FAILURES_PER_USER', 5))
LOGIN_MAX_FAILURES_PER_IP = int(os.environ.get('LOGIN_MAX_FAILURES_PER_IP', 200))
LOGIN_LOCKOUT_WINDOW_MINUTES = int(os.environ.get('LOGIN_LOCKOUT_WINDOW_MINUTES', 15))
LOGIN_LOCKOUT_MINUTES = int(os.environ.get('LOGIN_LOCKOUT_MINUTES', 15))
TRUSTED_PROXY_IPS = [ip.strip() for ip in os.environ.get('DJANGO_TRUSTED_PROXY_IPS', '').split(',') if ip.strip()]
if TRUSTED_PROXY_IPS and SESSION_COOKIE_SECURE:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SERVE_MEDIA = env_bool('DJANGO_SERVE_MEDIA', True)

LANGUAGE_CODE = 'th'
TIME_ZONE = 'Asia/Bangkok'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
MEDIA_URL = '/media/'
_raw_media_root = os.environ.get('DJANGO_MEDIA_ROOT', '').strip()
MEDIA_ROOT = Path(_raw_media_root).expanduser() if _raw_media_root else (DATA_DIR / 'media')

if TESTING:
    BACKUP_DIR = Path(tempfile.gettempdir()) / 'dscomposn_test_backups'
    AUDIT_LOG_DIR = Path(tempfile.gettempdir()) / 'dscomposn_test_audit_logs'
else:
    _raw_backup_dir = os.environ.get('DJANGO_BACKUP_DIR', '').strip()
    _raw_audit_dir = os.environ.get('DJANGO_AUDIT_LOG_DIR', '').strip()
    BACKUP_DIR = Path(_raw_backup_dir).expanduser() if _raw_backup_dir else (DATA_DIR / 'backups')
    AUDIT_LOG_DIR = Path(_raw_audit_dir).expanduser() if _raw_audit_dir else (DATA_DIR / 'audit_logs')

# Google Drive (อัปโหลดไฟล์สำรองรายปี): path ของไฟล์ Service Account key (.json) หรือเนื้อหา JSON ทั้งก้อน
GOOGLE_SERVICE_ACCOUNT_JSON = os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON', '').strip()

DATA_UPLOAD_MAX_NUMBER_FIELDS = 20000
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ค่าเริ่มต้นบัญชีผู้ดูแลระบบครั้งแรก (ตั้งค่าผ่าน Environment Variables ก่อน migrate ครั้งแรกใน Production)
DEFAULT_ADMIN_USERNAME = os.environ.get('DEFAULT_ADMIN_USERNAME', 'admin').strip() or 'admin'
DEFAULT_ADMIN_PASSWORD = os.environ.get('DEFAULT_ADMIN_PASSWORD', '1234') or '1234'
