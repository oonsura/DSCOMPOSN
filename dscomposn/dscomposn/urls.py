import posixpath
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import include, path, re_path, reverse
from django.views.static import serve as media_serve

admin.site.site_header = 'DS-COMPOSN (Django Admin)'
admin.site.site_title = 'DS-COMPOSN'


def _locked_django_admin_login(request, extra_context=None):
    """บังคับให้ Django Admin ผ่านระบบ Login หลัก (Brute-force Lockout + Single Session + AuditLog)"""
    if not request.user.is_authenticated:
        return redirect(f"{reverse('composn:login')}?{urlencode({'next': request.get_full_path()})}")
    if not (request.user.is_superuser or getattr(request.user, 'role', '') == 'admin'):
        raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึง Django Admin')
    return redirect('admin:index')


admin.site.login = _locked_django_admin_login

urlpatterns = [
    path('', include('food.urls')),
    path('', include('activities.urls')),
    path('', include('composn.urls')),
]
if getattr(settings, 'ENABLE_DJANGO_ADMIN', False):
    urlpatterns.insert(0, path('django-admin/', admin.site.urls))

_PUBLIC_MEDIA_PREFIXES = ('system/', 'logos/', 'favicons/', 'site/', 'branding/')
_AUTH_MEDIA_PREFIXES = ('food_menus/', 'food_orders/', 'announcements/')


def _cached_media_serve(request, path):
    if not path or '\\' in path or path.startswith('/'):
        raise PermissionDenied('เส้นทางไฟล์ไม่ถูกต้อง')
    clean_path = posixpath.normpath(path)
    segments = [s for s in clean_path.split('/') if s]
    if not segments or any(s in ('.', '..') or s.startswith('.') for s in segments):
        raise PermissionDenied('ไม่อนุญาตให้เข้าถึงไฟล์นี้')

    is_public = clean_path.startswith(_PUBLIC_MEDIA_PREFIXES)
    if not is_public:
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            raise PermissionDenied('กรุณาเข้าสู่ระบบเพื่อเข้าถึงไฟล์นี้')
        if clean_path.startswith('profiles/'):
            own_photo = getattr(getattr(user, 'profile_photo', None), 'name', '') or ''
            allowed = (
                user.is_admin_role
                or user.is_camp2_staff_role
                or (user.is_staff_role and getattr(user, 'staff_can_view_users', False))
                or (own_photo and own_photo == clean_path)
            )
            if not allowed:
                raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงรูปภาพประจำตัวนี้')
        elif clean_path.startswith(_AUTH_MEDIA_PREFIXES):
            if clean_path.startswith('announcements/') and getattr(user, 'role', '') == 'member' and getattr(user, 'camp2_code', None):
                raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงไฟล์ประกาศค่าย 1 นี้')
        else:
            if not user.is_admin_role:
                raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงไฟล์นี้')

    resp = media_serve(request, clean_path, document_root=settings.MEDIA_ROOT)
    if resp.status_code in (200, 304):
        if is_public:
            if not resp.has_header('Cache-Control'):
                resp['Cache-Control'] = 'public, max-age=86400'
        else:
            resp['Cache-Control'] = 'private, no-store, no-cache, must-revalidate'
            resp['Pragma'] = 'no-cache'
    return resp


if settings.DEBUG or getattr(settings, 'SERVE_MEDIA', False):
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', _cached_media_serve),
    ]

handler403 = 'composn.views_errors.permission_denied'
