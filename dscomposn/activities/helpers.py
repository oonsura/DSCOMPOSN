"""
Helpers and access decorators for the activities app (current students only).
"""
from functools import wraps
import re

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone

from composn.models import SystemSetting, UseRecord, User
from composn.roster import current_students_qs, is_current_cohort_user


def get_current_year():
    return int(SystemSetting.get().current_academic_year)


def is_current_student(user, year=None):
    """ตรวจสอบว่า user เป็นนักเรียนปัจจุบันของปีการศึกษานั้น (ไม่ใช่ผู้ใช้สิทธิ์และไม่มีรหัสค่าย 2 และยังมีสถานะใช้งาน)"""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'camp2_code', None):
        return False
    return is_current_cohort_user(user, int(year or get_current_year()), require_active=True, exclude_rights=True)


def get_current_students_qs(year=None):
    """คืน QuerySet ของนักเรียนปัจจุบันทั้งหมดในปีการศึกษานั้น เรียงตามรหัสค่าย 1"""
    return current_students_qs(int(year or get_current_year()), require_active=True, exclude_rights=True)


def current_student_required(view_func):
    """อนุญาตเฉพาะนักเรียนปัจจุบันเท่านั้น"""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        is_api = request.path.startswith('/api/') or request.headers.get('x-requested-with') == 'XMLHttpRequest'
        if not request.user.is_authenticated:
            if is_api:
                return JsonResponse({'ok': False, 'error': 'กรุณาเข้าสู่ระบบ'}, status=401)
            return redirect_to_login(request.get_full_path())
        if not is_current_student(request.user):
            if is_api:
                return JsonResponse({'ok': False, 'error': 'เมนูนี้สำหรับนักเรียนปัจจุบันเท่านั้น'}, status=403)
            raise PermissionDenied('เมนูนี้สำหรับนักเรียนปัจจุบันเท่านั้น')
        from composn.context_processors import is_member_event_menus_hidden
        if is_member_event_menus_hidden(request):
            msg = 'เมนูกิจกรรมถูกปิดแล้ว (ผ่านปีการศึกษาหรือเปิดแสดงเกียรติบัตรแล้ว)'
            if is_api:
                return JsonResponse({'ok': False, 'error': msg}, status=403)
            raise PermissionDenied(msg)
        return view_func(request, *args, **kwargs)

    return _wrapped


_MALE_PREFIXES = ('เด็กชาย', 'ด.ช.', 'ด.ช ', 'นาย', 'mr.', 'mr ')
_FEMALE_PREFIXES = ('เด็กหญิง', 'ด.ญ.', 'ด.ญ ', 'นางสาว', 'น.ส.', 'น.ส ', 'นาง', 'mrs.', 'ms.', 'miss ')


def infer_gender(user):
    """พิจารณาเพศจากคำนำหน้าชื่อ (first_name): 'M' ชาย, 'F' หญิง, 'U' ไม่ระบุ"""
    fn = (getattr(user, 'first_name', '') or '').strip()
    fn_lower = fn.lower()
    # ตรวจคำที่ยาวกว่าก่อน (เช่น นางสาว ก่อน นาง)
    for p in _FEMALE_PREFIXES:
        if fn_lower.startswith(p):
            return 'F'
    for p in _MALE_PREFIXES:
        if fn_lower.startswith(p):
            return 'M'
    return 'U'


def gender_label(code):
    return {'M': 'ชาย', 'F': 'หญิง'}.get(code, 'ไม่ระบุ')


def get_today_login_bounds():
    """คืนช่วงเวลา (start_of_day, end_of_day) ของวันนี้ตาม local timezone"""
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(
        timezone.datetime.combine(today, timezone.datetime.min.time()),
        tz,
    )
    end = start + timezone.timedelta(days=1)
    return start, end


def is_student_logged_in_today(user, bounds=None, active_keys=None):
    """ตรวจว่านักเรียนมีการ Login เข้ามาอบรมวันนี้หรือไม่ (last_login วันนี้ หรือมี session ที่ยังไม่หมดอายุ)
    ส่ง active_keys (set ของ session_key ที่ยังไม่หมดอายุ) เพื่อเลี่ยง query ซ้ำเมื่อตรวจหลายคน"""
    if not user:
        return False
    last_login = getattr(user, 'last_login', None)
    start, end = bounds or get_today_login_bounds()
    if last_login and start <= last_login < end:
        return True
    sk = (getattr(user, 'current_session_key', '') or '').strip()
    if not sk:
        return False
    if last_login is None:
        return True
    if active_keys is not None:
        return sk in active_keys
    from django.contrib.sessions.models import Session
    return Session.objects.filter(session_key=sk, expire_date__gt=timezone.now()).exists()


def get_active_session_keys():
    """set ของ session_key ที่ยังไม่หมดอายุ (query เดียว) ใช้คู่กับ is_student_logged_in_today"""
    from django.contrib.sessions.models import Session
    return set(Session.objects.filter(expire_date__gt=timezone.now()).values_list('session_key', flat=True))


def get_logged_in_today_students_qs(year=None):
    """คืน QuerySet ของนักเรียนปัจจุบันที่มีการ Login วันนี้ (หรือมี session ที่ยังไม่หมดอายุ)"""
    from django.contrib.sessions.models import Session
    start, end = get_today_login_bounds()
    active_keys_sq = Session.objects.filter(expire_date__gt=timezone.now()).values('session_key')
    q_cond = (
        Q(last_login__gte=start, last_login__lt=end)
        | (Q(last_login__isnull=True) & ~Q(current_session_key=''))
        | Q(current_session_key__in=active_keys_sq)
    )
    return get_current_students_qs(year).filter(q_cond).distinct()


def student_display_dict(user, bounds=None, active_keys=None):
    g = infer_gender(user)
    photo_url = ''
    try:
        if user.profile_photo:
            photo_url = user.profile_photo.url
    except Exception:
        photo_url = ''
    bounds = bounds or get_today_login_bounds()
    logged_in_today = is_student_logged_in_today(user, bounds=bounds, active_keys=active_keys)
    last_login = getattr(user, 'last_login', None)
    last_login_time = ''
    if last_login:
        try:
            local_dt = timezone.localtime(last_login)
            if logged_in_today:
                last_login_time = local_dt.strftime('%H:%M')
        except Exception:
            last_login_time = ''
    return {
        'id': user.pk,
        'code': user.camp1_code,
        'full_name': user.get_full_name() or user.camp1_code,
        'nickname': user.nickname or '',
        'school_name': user.school_name or 'ไม่ระบุโรงเรียน',
        'current_level': user.active_level or user.current_level or 'ไม่ระบุชั้น',
        'gender': g,
        'gender_label': gender_label(g),
        'photo_url': photo_url,
        'is_logged_in_today': logged_in_today,
        'last_login_time': last_login_time,
    }


def next_series_title(model_cls, prefix, academic_year):
    """สร้างชื่อรอบถัดไปแบบ Series อัตโนมัติ เช่น จับกลุ่ม 1, MG 1, PX 1, TL 1"""
    pat = re.compile(rf'^{re.escape(prefix)}\s*(\d+)$', re.IGNORECASE)
    max_num = 0
    for t in model_cls.objects.filter(academic_year=int(academic_year)).values_list('title', flat=True):
        m = pat.match((t or '').strip())
        if m:
            try:
                max_num = max(max_num, int(m.group(1)))
            except ValueError:
                pass
    return f'{prefix} {max_num + 1}'
