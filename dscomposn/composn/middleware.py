"""
Middleware ความปลอดภัย
- AdminViewAsMiddleware: ให้ Admin ดูมุมมองเสมือนผู้ใช้คนอื่นเข้าสู่ระบบในหน้าต่างใหม่โดยไม่กระทบ Session หลัก
- SingleSessionMiddleware: 1 Account ใช้ได้เครื่องเดียว หาก Login ซ้ำให้เครื่องเก่าหลุด
- ForcePasswordChangeMiddleware: บังคับเปลี่ยนรหัสผ่านครั้งแรก
"""
import logging
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.contrib import messages
from django.contrib.auth import logout
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

VIEW_AS_PARAM = '_view_as'
VIEW_AS_HEADER = 'X-View-As'
VIEW_AS_SALT = 'dscomposn-admin-view-as'
VIEW_AS_MAX_AGE = 4 * 3600

logger = logging.getLogger(__name__)


def make_view_as_token(admin_user, session_key, target_user):
    signer = TimestampSigner(salt=VIEW_AS_SALT)
    return signer.sign_object({
        'aid': int(admin_user.pk),
        'sk': str(session_key or ''),
        'tid': int(target_user.pk),
    })


def verify_view_as_token(token, admin_user, session_key):
    if not token or not admin_user or not session_key:
        return None
    signer = TimestampSigner(salt=VIEW_AS_SALT)
    try:
        payload = signer.unsign_object(token, max_age=VIEW_AS_MAX_AGE)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get('aid') != admin_user.pk or payload.get('sk') != str(session_key):
        return None
    tid = payload.get('tid')
    if not tid:
        return None
    from .models import User
    return User.objects.filter(pk=tid).first()


def append_view_as_param(url, token):
    if not url or not token:
        return url
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != VIEW_AS_PARAM]
    params.append((VIEW_AS_PARAM, token))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


class AdminViewAsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.is_view_as = False
        request.impersonator = None
        request.view_as_token = ''

        token = (request.GET.get(VIEW_AS_PARAM) or request.headers.get(VIEW_AS_HEADER) or '').strip()
        if not token and request.method == 'POST' and request.content_type in (
            'application/x-www-form-urlencoded', 'multipart/form-data'
        ):
            token = (request.POST.get(VIEW_AS_PARAM) or '').strip()

        user = getattr(request, 'user', None)
        if token and user is not None and user.is_authenticated and getattr(user, 'role', '') == 'admin':
            target = verify_view_as_token(token, user, request.session.session_key)
            if target is None:
                if request.path.startswith('/api/') or request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'ok': False, 'error': 'view_as_invalid'}, status=403)
                return HttpResponse(
                    '<!DOCTYPE html><html lang="th"><head><meta charset="utf-8"><title>หมดอายุ</title></head>'
                    '<body style="font-family:sans-serif;padding:2rem;text-align:center;">'
                    '<h3>ลิงก์ดูมุมมองผู้ใช้หมดอายุหรือไม่ถูกต้อง</h3>'
                    '<p>กรุณาปิดหน้าต่างนี้และกดปุ่ม View ใหม่อีกครั้ง</p>'
                    '<button onclick="window.close()">ปิดหน้าต่างนี้</button>'
                    '</body></html>',
                    status=403,
                )
            request.impersonator = user
            request.view_as_token = token
            request.is_view_as = True
            request.user = target

            # บังคับโหมดดูอย่างเดียว (Read-only) เมื่ออยู่ในโหมด View As (ยกเว้น /logout/ และ /change-password/ ที่มีตัวจัดการเฉพาะ)
            if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                allowed_view_as_posts = {reverse('composn:logout'), reverse('composn:change_password')}
                if request.path not in allowed_view_as_posts:
                    msg = 'โหมดดูมุมมองผู้ใช้เป็นแบบดูอย่างเดียว ไม่สามารถบันทึกหรือแก้ไขข้อมูลได้'
                    if request.path.startswith('/api/') or request.headers.get('x-requested-with') == 'XMLHttpRequest':
                        return JsonResponse({'ok': False, 'error': msg}, status=403)
                    messages.warning(request, msg)
                    return redirect(append_view_as_param(request.path, token))

        response = self.get_response(request)
        if request.is_view_as:
            response['Cache-Control'] = 'no-store'
            if response.status_code in (301, 302, 303, 307, 308) and 'Location' in response:
                loc = response['Location']
                parts = urlsplit(loc)
                if not parts.scheme and not parts.netloc and not parts.path.startswith(
                    ('/login/', '/logout/', '/static/', '/media/')
                ):
                    response['Location'] = append_view_as_param(loc, request.view_as_token)
        return response


class SingleSessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'impersonator', None) or getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            is_api_or_xhr = (
                request.path.startswith('/api/')
                or request.headers.get('x-requested-with') == 'XMLHttpRequest'
            )
            if not user.is_active:
                old_key = user.current_session_key or ''
                if old_key:
                    from .models import User, purge_session_key
                    User.objects.filter(pk=user.pk, current_session_key=old_key).update(current_session_key='')
                    purge_session_key(old_key)
                logout(request)
                messages.warning(request, 'บัญชีนี้ถูกปิดการใช้งาน กรุณาติดต่อผู้ดูแลระบบ')
                if is_api_or_xhr:
                    return JsonResponse({'ok': False, 'error': 'account_inactive'}, status=401)
                return redirect('composn:login')
            key = request.session.session_key
            if user.current_session_key and key and user.current_session_key != key:
                from .audit import log_action
                log_action(user, 'session_kicked', target=user, request=request)
                logout(request)
                messages.warning(request, 'บัญชีนี้ถูกเข้าสู่ระบบจากอุปกรณ์อื่น ระบบจึงออกจากระบบเครื่องนี้')
                if is_api_or_xhr:
                    return JsonResponse({'ok': False, 'error': 'session_kicked'}, status=401)
                return redirect('composn:login')

            # บังคับใช้เวลาตัดการเชื่อมต่ออัตโนมัติ (auto_logout_minutes) จากการตั้งค่าระบบ
            try:
                from .models import SystemSetting
                setting = getattr(request, '_site_setting', None) or SystemSetting.get()
                mins = max(0, int(getattr(setting, 'auto_logout_minutes', 5)))
                is_ping = (request.path == reverse('composn:session_ping'))
                is_passive_poll = is_ping or (
                    request.headers.get('x-background-poll') == '1'
                    or (request.method == 'GET' and request.path.startswith('/api/activities/') and request.path.endswith('/state/'))
                )
                ping_active = (is_ping and request.GET.get('active') == '1')
                now_ts = time.time()
                if mins > 0:
                    timeout_sec = mins * 60
                    last_ts = request.session.get('_last_activity')
                    try:
                        last_ts_val = float(last_ts) if last_ts is not None else None
                    except (TypeError, ValueError):
                        last_ts_val = None
                    if last_ts_val is not None and (now_ts - last_ts_val) > timeout_sec:
                        if user.current_session_key == key:
                            from .models import User
                            User.objects.filter(pk=user.pk, current_session_key=key).update(current_session_key='')
                        logout(request)
                        if is_api_or_xhr:
                            return JsonResponse({'ok': False, 'error': 'session_timeout'}, status=401)
                        return redirect('/login/?timeout=1')
                    if (not is_passive_poll or ping_active) and (last_ts_val is None or (now_ts - last_ts_val) >= 25):
                        request.session['_last_activity'] = now_ts
                        request.session.set_expiry(max(timeout_sec + 60, 300))
                elif not is_passive_poll or ping_active:
                    last_ts = request.session.get('_last_activity')
                    try:
                        last_ts_val = float(last_ts) if last_ts is not None else None
                    except (TypeError, ValueError):
                        last_ts_val = None
                    if last_ts_val is None or (now_ts - last_ts_val) >= 60:
                        request.session['_last_activity'] = now_ts
                        request.session.set_expiry(86400)
            except Exception:
                logger.exception('Unexpected error enforcing auto-logout in SingleSessionMiddleware')
        return self.get_response(request)


class ForcePasswordChangeMiddleware:
    ALLOWED_PREFIXES = ('/static/', '/media/', '/certificate/verify/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(request, 'is_view_as', False):
            return self.get_response(request)
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated and user.is_first_login:
            allowed = {reverse('composn:change_password'), reverse('composn:logout'),
                       reverse('composn:login'), reverse('composn:session_ping')}
            if request.path not in allowed and not request.path.startswith(self.ALLOWED_PREFIXES):
                return redirect('composn:change_password')
        return self.get_response(request)


class RememberPageStateMiddleware:
    """
    จดจำตัวเลือก/ตัวกรองล่าสุดของแต่ละหน้า (query string เช่น ปีการศึกษา หัวข้อคะแนน ครั้งที่สอบ คำค้น หน้า)
    เมื่อออกไปหน้าอื่นแล้วกลับมาที่หน้าเดิม (เปิดจากเมนูโดยไม่มี query) ระบบจะพากลับไปที่ตัวเลือกเดิมให้อัตโนมัติ
    - จดจำเฉพาะหน้า HTML ที่แสดงผลสำเร็จ (200) ไม่จดจำการ Export/ดาวน์โหลดไฟล์
    - กดปุ่ม "ล้าง" (ลิงก์ที่มี ?reset=1) จะลืมค่าที่จดจำและเริ่มต้นใหม่
    - ค่าที่จดจำมีอายุภายในวันเดียวกัน (ป้องกันการเปิดค้างวันที่เก่า เช่น หน้าเช็คชื่อ)
    """
    SESSION_KEY = '_page_state'
    SKIP_PREFIXES = ('/static/', '/media/', '/login/', '/logout/', '/session-ping/', '/change-password/',
                     '/display/', '/api/', '/django-admin/', '/certificate/verify/')
    VOLATILE_PARAMS = {'export', 'timeout', 'reset', 'next', 'download', 'print', 'format'}
    STRIP_PARAMS = {'show_preview'}
    MAX_PAGES = 80

    def __init__(self, get_response):
        self.get_response = get_response

    def _eligible(self, request):
        if getattr(request, 'is_view_as', False):
            return False
        user = getattr(request, 'user', None)
        is_sync = request.headers.get('x-sync-page-state') == '1'
        return (request.method == 'GET' and user is not None and user.is_authenticated
                and (is_sync or request.headers.get('x-requested-with') != 'XMLHttpRequest')
                and not request.path.startswith(self.SKIP_PREFIXES))

    def _save_state(self, request, states, path, query):
        if states.get(path) != query:
            states.pop(path, None)
            states[path] = query
            keys = [k for k in states if k != '_date']
            for old in keys[:-self.MAX_PAGES]:
                states.pop(old, None)
            request.session[self.SESSION_KEY] = states

    def __call__(self, request):
        if not self._eligible(request):
            return self.get_response(request)

        from django.http import HttpResponse
        from django.utils import timezone

        today = timezone.localdate().isoformat()
        states = request.session.get(self.SESSION_KEY) or {}
        if states.get('_date') != today:
            states = {'_date': today}
        path = request.path

        # ซิงก์สถานะจากฝั่งเบราว์เซอร์ (เช่น การสลับ Bootstrap Tab ที่ไม่รีโหลดหน้า)
        if request.headers.get('x-sync-page-state') == '1':
            if request.GET and not any(k in request.GET for k in self.VOLATILE_PARAMS):
                clean = request.GET.copy()
                for k in self.STRIP_PARAMS:
                    clean.pop(k, None)
                q_str = clean.urlencode()
                if q_str:
                    self._save_state(request, states, path, q_str)
            return HttpResponse(status=204)

        if 'reset' in request.GET:
            if states.pop(path, None) is not None:
                request.session[self.SESSION_KEY] = states
            return self.get_response(request)

        if any(k in request.GET for k in self.VOLATILE_PARAMS):
            return self.get_response(request)

        if not request.GET:
            saved = states.get(path)
            if saved:
                return redirect(f'{path}?{saved}')
            return self.get_response(request)

        response = self.get_response(request)
        clean = request.GET.copy()
        for k in self.STRIP_PARAMS:
            clean.pop(k, None)
        query = clean.urlencode()
        is_html = 'text/html' in response.get('Content-Type', '')
        if query and response.status_code == 200 and is_html and not response.has_header('Content-Disposition'):
            self._save_state(request, states, path, query)
        elif states.get(path) == query:
            # ค่าที่จดจำไว้ใช้ไม่ได้แล้ว (เช่น ข้อมูลถูกลบ) -> ลืมค่า เพื่อป้องกันการวนซ้ำ
            states.pop(path, None)
            request.session[self.SESSION_KEY] = states
        return response


class SecurityHeadersMiddleware:
    """เพิ่ม Security Headers (Referrer-Policy, Permissions-Policy) และป้องกัน Browser Cache สำหรับข้อมูลที่ต้อง Login"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not response.has_header('Referrer-Policy'):
            response['Referrer-Policy'] = 'same-origin'
        if not response.has_header('Permissions-Policy'):
            response['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        if not response.has_header('Content-Security-Policy'):
            response['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "font-src 'self' data:; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "frame-ancestors 'self'"
            )

        user = getattr(request, 'user', None)
        is_public_static = request.path.startswith(('/static/', '/media/system/'))
        cc = response.get('Cache-Control', '')
        if user is not None and user.is_authenticated and not is_public_static and not cc.startswith('public'):
            response['Cache-Control'] = 'no-store, no-cache, must-revalidate, private'
            response['Pragma'] = 'no-cache'
            response['Expires'] = '0'
        return response
