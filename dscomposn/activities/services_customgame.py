"""
Business logic สำหรับระบบตั้งค่ากิจกรรม / เกมกำหนดเอง (Activity Game Studio & Custom SDK)
- จัดการทะเบียนเกมทั้งหมด (ทั้งเกม Built-in และเกม Custom HTML/JS ที่รันผ่าน DSGame SDK)
- จัดการ CustomGameSession, การล็อกรายชื่อผู้เล่น Login ต้นเกม, คำตอบลับรายรอบ, Countdown และห้องแชทแยกกลุ่ม
"""
from datetime import timedelta
from html import escape as html_escape
from html.parser import HTMLParser
import json
import re

from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .builtin_sdk_templates import BUILTIN_GAME_SEEDS
from .helpers import (
    get_active_session_keys,
    get_current_students_qs,
    get_current_year,
    get_logged_in_today_students_qs,
    get_today_login_bounds,
    is_current_student,
    is_student_logged_in_today,
    next_series_title,
)
from .models import (
    ActivityGameApp,
    ActivityGroupMember,
    ActivityGroupSession,
    CustomGameAction,
    CustomGameMessage,
    CustomGameScore,
    CustomGameSession,
    CustomGameSubmission,
    invalidate_activity_badge_cache,
    invalidate_activity_menu_cache,
)
from .services_groups import ActivityError


MAX_CUSTOM_STATE_BYTES = 256 * 1024
MAX_CUSTOM_CODE_BYTES = 512 * 1024
MAX_CUSTOM_ACTION_BYTES = 16 * 1024
MAX_ACTIONS_PER_USER_ROUND = 100
MAX_CUSTOM_ENROLLED = 400
CURRENT_SDK_VERSION = 2


BUILTIN_ROUTES = {
    'masterlogic': ('activities:staff_masterlogic', 'activities:student_masterlogic'),
    'positionx': ('activities:staff_positionx', 'activities:student_positionx'),
    'trophyline': ('activities:staff_trophyline', 'activities:student_trophyline'),
    'fruitbasket': ('activities:staff_fruitbasket', 'activities:student_fruitbasket'),
}


def get_app_urls(app_obj):
    if app_obj.engine_mode == ActivityGameApp.ENGINE_BUILTIN and app_obj.builtin_key in BUILTIN_ROUTES:
        staff_name, stu_name = BUILTIN_ROUTES[app_obj.builtin_key]
        return reverse(staff_name), reverse(stu_name), staff_name.split(':', 1)[1], stu_name.split(':', 1)[1]
    return (
        reverse('activities:staff_custom_game', args=[app_obj.slug]),
        reverse('activities:student_custom_game', args=[app_obj.slug]),
        'staff_custom_game',
        'student_custom_game',
    )


def get_enabled_menu_games():
    cache_key = 'dscomposn:activity_menu_games'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    items = []
    for app in ActivityGameApp.objects.filter(is_enabled=True).order_by('sort_order', 'id'):
        staff_url, student_url, staff_url_name, student_url_name = get_app_urls(app)
        items.append({
            'id': app.pk,
            'slug': app.slug,
            'title': app.title,
            'icon': app.icon or 'bi-joystick',
            'color_class': app.color_class or 'text-primary',
            'engine_mode': app.engine_mode,
            'builtin_key': app.builtin_key,
            'staff_url': staff_url,
            'student_url': student_url,
            'staff_url_name': staff_url_name,
            'student_url_name': student_url_name,
        })
    cache.set(cache_key, items, 120)
    return items


def ensure_default_activity_games():
    """คืนค่าเกมเริ่มต้นทั้ง 4 เกมที่ถูกลบไปให้กลับมาอยู่ในทะเบียนตั้งค่า"""
    restored = 0
    for item in BUILTIN_GAME_SEEDS:
        _, created = ActivityGameApp.objects.get_or_create(
            slug=item['slug'],
            defaults={
                'title': item['title'],
                'icon': item['icon'],
                'color_class': item['color_class'],
                'description': item['description'],
                'rules_html': item['rules_html'],
                'builtin_key': item['builtin_key'],
                'engine_mode': ActivityGameApp.ENGINE_BUILTIN,
                'supports_groups': item['supports_groups'],
                'lock_latecomers': item['lock_latecomers'],
                'enable_chat': item['enable_chat'],
                'staff_code': item['staff_code'],
                'student_code': item['student_code'],
                'sort_order': item['sort_order'],
                'is_enabled': True,
            },
        )
        if created:
            restored += 1
    invalidate_activity_menu_cache()
    return restored


def _clean_slug(raw_slug, title):
    candidate = slugify((raw_slug or '').strip()) or slugify((title or '').strip())
    candidate = re.sub(r'[^a-z0-9-]+', '-', candidate).strip('-')
    if not candidate:
        candidate = f'game-{int(timezone.now().timestamp())}'
    return candidate[:60]


VALID_STUDIO_ICONS = {
    'bi-joystick', 'bi-controller', 'bi-grid-3x2-gap-fill', 'bi-layers-fill',
    'bi-trophy-fill', 'bi-basket2-fill', 'bi-dice-5-fill', 'bi-cards-fill',
    'bi-lightning-charge-fill', 'bi-puzzle-fill', 'bi-award-fill', 'bi-stars',
}
VALID_STUDIO_COLORS = {
    'text-primary', 'text-success', 'text-warning', 'text-danger', 'text-info', 'text-dark',
}
_ALLOWED_RULES_TAGS = {
    'p', 'br', 'b', 'strong', 'i', 'em', 'u', 'ul', 'ol', 'li',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'span', 'div',
    'table', 'thead', 'tbody', 'tr', 'th', 'td', 'code', 'pre', 'hr', 'small', 'blockquote',
}
_VOID_RULES_TAGS = {'br', 'hr'}
_STRIP_BODY_TAGS = {'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math'}


class _RulesHtmlSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in _STRIP_BODY_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0 or t not in _ALLOWED_RULES_TAGS:
            return
        attr_str = ''
        for k, v in attrs:
            if k and k.lower() == 'class' and v:
                safe_cls = ' '.join(re.findall(r'[a-zA-Z0-9_-]+', str(v)))
                if safe_cls:
                    attr_str += f' class="{html_escape(safe_cls, quote=True)}"'
        self.parts.append(f'<{t}{attr_str}>')

    def handle_startendtag(self, tag, attrs):
        t = tag.lower()
        if t in _STRIP_BODY_TAGS or self._skip_depth > 0 or t not in _ALLOWED_RULES_TAGS:
            return
        self.parts.append(f'<{t}>')

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in _STRIP_BODY_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or t not in _ALLOWED_RULES_TAGS or t in _VOID_RULES_TAGS:
            return
        self.parts.append(f'</{t}>')

    def handle_data(self, data):
        if self._skip_depth == 0:
            self.parts.append(html_escape(data, quote=False))


def sanitize_rules_html(raw_html):
    """ล้างแท็กและ attribute ที่เป็นอันตราย (เช่น <script>, on*, style, iframe) ออกจาก rules_html"""
    if not raw_html:
        return ''
    parser = _RulesHtmlSanitizer()
    parser.feed(str(raw_html))
    parser.close()
    return ''.join(parser.parts)


def save_activity_game_app(app_obj, data, user=None):
    title = (data.get('title') or '').strip()
    if not title:
        raise ActivityError('กรุณาระบุชื่อเกม / กิจกรรม')

    slug = _clean_slug(data.get('slug'), title)
    dup_qs = ActivityGameApp.objects.filter(slug=slug)
    if app_obj and app_obj.pk:
        dup_qs = dup_qs.exclude(pk=app_obj.pk)
    if dup_qs.exists():
        raise ActivityError(f'Slug "{slug}" ถูกใช้งานแล้ว กรุณาใช้ชื่ออื่น')

    builtin_key = (data.get('builtin_key') or (app_obj.builtin_key if app_obj else '') or '').strip()
    engine_mode = (data.get('engine_mode') or ActivityGameApp.ENGINE_CUSTOM).strip()
    if engine_mode == ActivityGameApp.ENGINE_BUILTIN and builtin_key not in BUILTIN_ROUTES:
        engine_mode = ActivityGameApp.ENGINE_CUSTOM

    try:
        sort_order = max(1, min(999, int(data.get('sort_order') or 100)))
    except (TypeError, ValueError):
        sort_order = 100

    icon = (data.get('icon') or 'bi-joystick').strip()
    if icon not in VALID_STUDIO_ICONS:
        icon = 'bi-joystick'
    color_class = (data.get('color_class') or 'text-primary').strip()
    if color_class not in VALID_STUDIO_COLORS:
        color_class = 'text-primary'

    if app_obj is None:
        app_obj = ActivityGameApp(created_by=user)

    staff_code = data.get('staff_code') or ''
    student_code = data.get('student_code') or ''
    if len(staff_code) > MAX_CUSTOM_CODE_BYTES:
        raise ActivityError(f'โค้ดหน้าครูยาวเกินกำหนด (สูงสุด {MAX_CUSTOM_CODE_BYTES // 1024} KB)')
    if len(student_code) > MAX_CUSTOM_CODE_BYTES:
        raise ActivityError(f'โค้ดหน้านักเรียนยาวเกินกำหนด (สูงสุด {MAX_CUSTOM_CODE_BYTES // 1024} KB)')

    default_ver = app_obj.sdk_version if (app_obj and app_obj.pk) else CURRENT_SDK_VERSION
    raw_ver = data.get('sdk_version')
    try:
        sdk_version = int(raw_ver) if raw_ver not in (None, '') else default_ver
    except (TypeError, ValueError):
        sdk_version = default_ver
    if sdk_version not in (1, 2):
        sdk_version = CURRENT_SDK_VERSION

    app_obj.slug = slug
    app_obj.title = title[:120]
    app_obj.icon = icon
    app_obj.color_class = color_class
    app_obj.description = (data.get('description') or '').strip()[:300]
    app_obj.rules_html = sanitize_rules_html(data.get('rules_html') or '')
    app_obj.builtin_key = builtin_key
    app_obj.engine_mode = engine_mode
    app_obj.supports_groups = bool(data.get('supports_groups', True))
    app_obj.lock_latecomers = bool(data.get('lock_latecomers', True))
    app_obj.enable_chat = bool(data.get('enable_chat', True))
    app_obj.staff_code = staff_code
    app_obj.student_code = student_code
    app_obj.sdk_version = sdk_version
    app_obj.sort_order = sort_order
    app_obj.is_enabled = bool(data.get('is_enabled', True))
    app_obj.save()

    invalidate_activity_badge_cache(get_current_year())
    return app_obj


def delete_activity_game_app(app_obj):
    yr = get_current_year()
    app_obj.delete()
    invalidate_activity_badge_cache(yr)


def _session_prefix_for_app(app_obj):
    letters = ''.join(ch for ch in (app_obj.slug or app_obj.title).upper() if ch.isalnum())
    return (letters[:3] or 'CG')


def create_custom_game_session(app_obj, title, mode, group_session=None, created_by=None, year=None):
    yr = int(year or get_current_year())
    if mode not in (CustomGameSession.MODE_SOLO, CustomGameSession.MODE_GROUP):
        mode = CustomGameSession.MODE_SOLO
    if mode == CustomGameSession.MODE_GROUP and not app_obj.supports_groups:
        raise ActivityError('เกมนี้ตั้งค่าไว้ไม่รองรับโหมดกลุ่ม')
    if mode == CustomGameSession.MODE_GROUP:
        if group_session is None:
            raise ActivityError('กรุณาเลือกชุดจับกลุ่มสำหรับโหมดกลุ่ม')
        if not ActivityGroupMember.objects.filter(session=group_session).exists():
            raise ActivityError('ชุดจับกลุ่มที่เลือกยังไม่มีสมาชิก')

    clean_title = (title or '').strip()
    if not clean_title:
        prefix = _session_prefix_for_app(app_obj)
        existing_cnt = CustomGameSession.objects.filter(app=app_obj, academic_year=yr).count()
        clean_title = f'{prefix} {existing_cnt + 1}'

    session = CustomGameSession.objects.create(
        app=app_obj,
        academic_year=yr,
        title=clean_title[:150],
        mode=mode,
        group_session=group_session if mode == CustomGameSession.MODE_GROUP else None,
        status=CustomGameSession.STATUS_WAITING,
        current_round=1,
        enrolled_players=[],
        public_state={},
        staff_private_state={},
        created_by=created_by,
    )
    invalidate_activity_badge_cache(yr)
    return session


def _player_dict(user, grp=None):
    return {
        'id': user.pk,
        'code': user.camp1_code,
        'full_name': user.get_full_name() or user.camp1_code,
        'nickname': user.nickname or '',
        'group_id': grp.pk if grp else None,
        'group_name': grp.name if grp else '',
    }


def _find_user_group(session, user):
    if session.mode != CustomGameSession.MODE_GROUP or not session.group_session_id:
        return None
    mem = ActivityGroupMember.objects.select_related('group').filter(
        session_id=session.group_session_id, user=user,
    ).first()
    return mem.group if mem else None


def start_custom_game_session(session):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().select_related('app', 'group_session').get(pk=session.pk)
        if s.status != CustomGameSession.STATUS_WAITING:
            raise ActivityError('รอบเกมนี้เริ่มเล่นไปแล้ว')

        app = s.app
        players = []
        bounds = get_today_login_bounds()
        active_keys = get_active_session_keys()
        if s.mode == CustomGameSession.MODE_SOLO:
            qs = get_logged_in_today_students_qs(s.academic_year) if app.lock_latecomers else get_current_students_qs(s.academic_year)
            for u in qs:
                players.append(_player_dict(u, None))
        else:
            if not s.group_session_id:
                raise ActivityError('ไม่พบชุดจับกลุ่มของเกมนี้')
            for grp in s.group_session.groups.order_by('number', 'id'):
                mems = ActivityGroupMember.objects.filter(session=s.group_session, group=grp).select_related('user').order_by('user__camp1_code')
                for m in mems:
                    if not is_current_student(m.user, s.academic_year):
                        continue
                    if app.lock_latecomers and not is_student_logged_in_today(m.user, bounds=bounds, active_keys=active_keys):
                        continue
                    players.append(_player_dict(m.user, grp))

        if not players:
            msg = 'ยังไม่มีนักเรียนที่เข้าสู่ระบบอยู่ในขณะนี้ กรุณาให้นักเรียน Login เข้ามาก่อนเริ่มเกม' if app.lock_latecomers else 'ไม่พบนักเรียนปัจจุบันในปีการศึกษานี้'
            raise ActivityError(msg)

        s.enrolled_players = players
        s.status = CustomGameSession.STATUS_PLAYING
        s.current_round = 1
        s.countdown_ends_at = None
        s.round_locked = False
        s.player_private_states = {}
        s.save(update_fields=[
            'enrolled_players', 'status', 'current_round',
            'countdown_ends_at', 'round_locked', 'player_private_states',
        ])
        s.bump_revision()
    session.refresh_from_db()
    return session


def _json_size(value):
    try:
        return len(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        raise ActivityError('รูปแบบข้อมูล State ไม่ถูกต้อง (ต้องเป็น JSON)')


def _throttle(kind, session_id, user_id, seconds):
    """จำกัดความถี่การส่งต่อผู้ใช้ (cache.add สำเร็จ = ผ่าน) ป้องกันการยิงซ้ำจนทุกเครื่องต้องดึง State ใหม่รัวๆ"""
    if not cache.add(f'dscomposn:cg_throttle:{kind}:{session_id}:{user_id}', 1, seconds):
        raise ActivityError('ส่งถี่เกินไป กรุณารอสักครู่')


def enforce_custom_game_countdown(session):
    """ปิดรับคำตอบ/การกระทำอัตโนมัติบนเซิร์ฟเวอร์เมื่อเวลา countdown หมด (ป้องกันเกมค้างหากครูหลุด)"""
    if (
        not session
        or session.status != CustomGameSession.STATUS_PLAYING
        or session.countdown_ends_at is None
        or timezone.now() < session.countdown_ends_at
    ):
        return session
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        if (
            s.status == CustomGameSession.STATUS_PLAYING
            and s.countdown_ends_at is not None
            and timezone.now() >= s.countdown_ends_at
        ):
            s.countdown_ends_at = None
            s.round_locked = True
            s.save(update_fields=['countdown_ends_at', 'round_locked'])
            s.bump_revision()
    session.refresh_from_db()
    return session


def update_custom_game_state(session, public_state=None, secret_state=None, current_round=None, status=None, round_locked=None):
    for label, value in (('public_state', public_state), ('secret_state', secret_state)):
        if value is not None and _json_size(value) > MAX_CUSTOM_STATE_BYTES:
            raise ActivityError(f'ขนาด {label} เกินกำหนด (สูงสุด {MAX_CUSTOM_STATE_BYTES // 1024} KB)')
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        fields = []
        if public_state is not None:
            s.public_state = public_state if isinstance(public_state, dict) else {'value': public_state}
            fields.append('public_state')
        if secret_state is not None:
            s.staff_private_state = secret_state if isinstance(secret_state, dict) else {'value': secret_state}
            fields.append('staff_private_state')
        round_changed = False
        if current_round is not None:
            try:
                rn = max(1, int(current_round))
            except (TypeError, ValueError):
                raise ActivityError('หมายเลขรอบไม่ถูกต้อง')
            if rn != s.current_round:
                round_changed = True
            s.current_round = rn
            fields.append('current_round')
        if round_locked is not None:
            s.round_locked = bool(round_locked)
            fields.append('round_locked')
        elif round_changed:
            s.round_locked = False
            fields.append('round_locked')
        if status in (CustomGameSession.STATUS_WAITING, CustomGameSession.STATUS_PLAYING, CustomGameSession.STATUS_FINISHED):
            s.status = status
            fields.append('status')
            if status == CustomGameSession.STATUS_FINISHED:
                s.countdown_ends_at = None
                s.round_locked = True
                fields.extend(['countdown_ends_at', 'round_locked'])
        if fields:
            s.save(update_fields=list(dict.fromkeys(fields)))
            s.bump_revision()
    session.refresh_from_db()
    return session


def start_custom_game_countdown(session, seconds=30):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        if s.status != CustomGameSession.STATUS_PLAYING:
            raise ActivityError('เริ่มนับถอยหลังได้เฉพาะช่วงกำลังเล่น')
        secs = max(5, min(300, int(seconds or 30)))
        s.countdown_ends_at = timezone.now() + timedelta(seconds=secs)
        s.round_locked = False
        s.save(update_fields=['countdown_ends_at', 'round_locked'])
        s.bump_revision()
    session.refresh_from_db()
    return session


def cancel_custom_game_countdown(session):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        if s.countdown_ends_at is not None:
            s.countdown_ends_at = None
            s.save(update_fields=['countdown_ends_at'])
            s.bump_revision()
    session.refresh_from_db()
    return session


def get_custom_game_submissions(session, round_number=None):
    rn = int(round_number or session.current_round or 1)
    enrolled_map = {int(p['id']): p for p in (session.enrolled_players or [])}
    rows = []
    for sub in CustomGameSubmission.objects.filter(session=session, round_number=rn).select_related('user').order_by('submitted_at', 'id'):
        p_info = enrolled_map.get(sub.user_id)
        rows.append({
            'user_id': sub.user_id,
            'code': sub.user.camp1_code,
            'full_name': sub.user.get_full_name() or sub.user.camp1_code,
            'group_id': p_info['group_id'] if p_info else None,
            'group_name': p_info['group_name'] if p_info else '',
            'round_number': sub.round_number,
            'payload': sub.payload,
            'submitted_at': timezone.localtime(sub.submitted_at).strftime('%H:%M:%S'),
        })
    return rows


def clear_custom_game_submissions(session, round_number=None):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        rn = int(round_number or s.current_round or 1)
        CustomGameSubmission.objects.filter(session=s, round_number=rn).delete()
        s.bump_revision()
    session.refresh_from_db()
    return session


def submit_custom_game_answer(session, user, payload, round_number=None):
    if not is_current_student(user, session.academic_year):
        raise ActivityError('อนุญาตเฉพาะนักเรียนปัจจุบันเท่านั้น')
    _throttle('submit', session.pk, user.pk, 1)

    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().select_related('app').get(pk=session.pk)
        if s.status != CustomGameSession.STATUS_PLAYING:
            raise ActivityError('ขณะนี้ไม่ได้อยู่ในสถานะกำลังเล่น')
        if s.countdown_ends_at and timezone.now() >= s.countdown_ends_at:
            s.countdown_ends_at = None
            s.round_locked = True
            s.save(update_fields=['countdown_ends_at', 'round_locked'])
            s.bump_revision()
            raise ActivityError('หมดเวลาส่งคำตอบในรอบนี้แล้ว')
        if s.round_locked:
            raise ActivityError('รอบนี้ปิดรับคำตอบแล้ว')

        enrolled_ids = {int(p['id']) for p in (s.enrolled_players or [])}
        if s.app.lock_latecomers and user.pk not in enrolled_ids:
            raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')

        if not s.app.lock_latecomers and user.pk not in enrolled_ids:
            if len(enrolled_ids) >= MAX_CUSTOM_ENROLLED:
                raise ActivityError('จำนวนผู้เล่นในรอบนี้เต็มแล้ว')
            if s.mode == CustomGameSession.MODE_GROUP:
                grp = _find_user_group(s, user)
                if not grp:
                    raise ActivityError('คุณยังไม่ได้อยู่ในชุดจับกลุ่มของเกมนี้')
                players = list(s.enrolled_players or [])
                players.append(_player_dict(user, grp))
                s.enrolled_players = players
                s.save(update_fields=['enrolled_players'])
            else:
                players = list(s.enrolled_players or [])
                players.append(_player_dict(user, None))
                s.enrolled_players = players
                s.save(update_fields=['enrolled_players'])

        if round_number is not None and int(round_number) != int(s.current_round):
            raise ActivityError('ไม่สามารถส่งคำตอบข้ามรอบได้')
        rn = int(s.current_round or 1)
        clean_payload = payload if isinstance(payload, dict) else {'value': payload}
        try:
            serialized_len = len(json.dumps(clean_payload, ensure_ascii=False))
        except (TypeError, ValueError):
            raise ActivityError('รูปแบบข้อมูลคำตอบไม่ถูกต้อง')
        if serialized_len > 65536:
            raise ActivityError('ขนาดข้อมูลคำตอบเกินกำหนด (สูงสุด 64 KB)')
        CustomGameSubmission.objects.update_or_create(
            session=s,
            round_number=rn,
            user=user,
            defaults={'payload': clean_payload},
        )
        s.bump_revision()
    session.refresh_from_db()
    return session


def send_custom_game_chat(session, user, message):
    if not session.app.enable_chat:
        raise ActivityError('เกมนี้ปิดการใช้งานห้องแชทไว้')
    if not is_current_student(user, session.academic_year):
        raise ActivityError('อนุญาตเฉพาะนักเรียนปัจจุบันเท่านั้น')
    text = (message or '').strip()
    if not text:
        raise ActivityError('กรุณาพิมพ์ข้อความ')
    _throttle('chat', session.pk, user.pk, 1)
    if len(text) > 100:
        text = text[:100]

    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().select_related('app').get(pk=session.pk)
        if s.status != CustomGameSession.STATUS_PLAYING:
            raise ActivityError('สามารถแชทได้ระหว่างกำลังเล่นเกมเท่านั้น')
        enrolled_map = {int(p['id']): p for p in (s.enrolled_players or [])}
        if s.app.lock_latecomers and user.pk not in enrolled_map:
            raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป')

        scope_gid = None
        if s.mode == CustomGameSession.MODE_GROUP:
            p_info = enrolled_map.get(user.pk)
            scope_gid = p_info['group_id'] if p_info else None
            if scope_gid is None:
                grp = _find_user_group(s, user)
                scope_gid = grp.pk if grp else None
            if scope_gid is None:
                raise ActivityError('ไม่พบข้อมูลกลุ่มของคุณ')

        CustomGameMessage.objects.create(
            session=s,
            group_id_scope=scope_gid,
            user=user,
            message=text,
        )
        s.bump_revision()
    session.refresh_from_db()
    return session


def clear_custom_game_chat(session, group_id_scope=None):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        qs = CustomGameMessage.objects.filter(session=s)
        if group_id_scope is not None:
            qs = qs.filter(group_id_scope=int(group_id_scope))
        qs.delete()
        s.bump_revision()
    session.refresh_from_db()
    return session


def set_custom_game_player_states(session, states_map, replace=False):
    """บันทึกข้อมูลลับรายบุคคล (เช่น ไพ่ในมือ/บทบาท) โดยนักเรียนแต่ละคนเห็นเฉพาะของตนเอง"""
    if not isinstance(states_map, dict):
        raise ActivityError('ข้อมูล player_private_states ต้องเป็น Object ({user_id: state})')
    cleaned = {}
    for raw_uid, val in states_map.items():
        try:
            uid_key = str(int(raw_uid))
        except (TypeError, ValueError):
            raise ActivityError(f'รหัสผู้เล่นไม่ถูกต้อง: {raw_uid}')
        if val is not None:
            cleaned[uid_key] = val if isinstance(val, dict) else {'value': val}

    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        merged = {} if replace else dict(s.player_private_states or {})
        if not replace:
            for raw_uid, val in states_map.items():
                uid_key = str(int(raw_uid))
                if val is None:
                    merged.pop(uid_key, None)
                else:
                    merged[uid_key] = cleaned[uid_key]
        else:
            merged = cleaned
        if _json_size(merged) > MAX_CUSTOM_STATE_BYTES:
            raise ActivityError(f'ขนาดข้อมูลลับผู้เล่นรวมเกินกำหนด (สูงสุด {MAX_CUSTOM_STATE_BYTES // 1024} KB)')
        s.player_private_states = merged
        s.save(update_fields=['player_private_states'])
        s.bump_revision()
    session.refresh_from_db()
    return session


def _enroll_latecomer_if_allowed(s, user):
    """ตรวจสอบสิทธิ์ผู้เล่นระหว่างเกม และเพิ่มเข้า enrolled_players หากไม่ล็อกผู้มาทีหลัง"""
    enrolled_ids = {int(p['id']) for p in (s.enrolled_players or [])}
    if user.pk in enrolled_ids:
        return
    if s.app.lock_latecomers:
        raise ActivityError('เกมนี้เริ่มไปแล้ว กรุณารอเกมรอบถัดไป (เฉพาะผู้ที่เข้าสู่ระบบตั้งแต่ต้นเกมเท่านั้น)')
    if len(enrolled_ids) >= MAX_CUSTOM_ENROLLED:
        raise ActivityError('จำนวนผู้เล่นในรอบนี้เต็มแล้ว')
    if s.mode == CustomGameSession.MODE_GROUP:
        grp = _find_user_group(s, user)
        if not grp:
            raise ActivityError('คุณยังไม่ได้อยู่ในชุดจับกลุ่มของเกมนี้')
    else:
        grp = None
    players = list(s.enrolled_players or [])
    players.append(_player_dict(user, grp))
    s.enrolled_players = players
    s.save(update_fields=['enrolled_players'])


def _serialize_action_row(act, enrolled_map):
    p_info = enrolled_map.get(act.user_id)
    return {
        'id': act.pk,
        'user_id': act.user_id,
        'code': act.user.camp1_code,
        'full_name': act.user.get_full_name() or act.user.camp1_code,
        'group_id': p_info['group_id'] if p_info else None,
        'group_name': p_info['group_name'] if p_info else '',
        'round_number': act.round_number,
        'action_type': act.action_type,
        'payload': act.payload,
        'created_at': timezone.localtime(act.created_at).strftime('%H:%M:%S'),
    }


def send_custom_game_action(session, user, action_type='action', payload=None, round_number=None):
    """บันทึกการกระทำแบบหลายครั้งต่อรอบ (append-only) สำหรับเกมผลัดตา/เล่นไพ่หลายจังหวะ"""
    if not is_current_student(user, session.academic_year):
        raise ActivityError('อนุญาตเฉพาะนักเรียนปัจจุบันเท่านั้น')

    burst_key = f'dscomposn:cg_act_burst:{session.pk}:{user.pk}'
    cnt = cache.get(burst_key)
    if cnt is not None and int(cnt) >= 5:
        raise ActivityError('ส่งคำสั่งถี่เกินไป กรุณารอสักครู่')
    cache.set(burst_key, int(cnt or 0) + 1, 3)

    act_type = (str(action_type or 'action').strip() or 'action')[:40]
    clean_payload = payload if isinstance(payload, dict) else ({} if payload is None else {'value': payload})
    if _json_size(clean_payload) > MAX_CUSTOM_ACTION_BYTES:
        raise ActivityError(f'ขนาดข้อมูลการกระทำเกินกำหนด (สูงสุด {MAX_CUSTOM_ACTION_BYTES // 1024} KB)')

    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().select_related('app').get(pk=session.pk)
        if s.status != CustomGameSession.STATUS_PLAYING:
            raise ActivityError('ขณะนี้ไม่ได้อยู่ในสถานะกำลังเล่น')
        if s.countdown_ends_at and timezone.now() >= s.countdown_ends_at:
            s.countdown_ends_at = None
            s.round_locked = True
            s.save(update_fields=['countdown_ends_at', 'round_locked'])
            s.bump_revision()
            raise ActivityError('หมดเวลาส่งคำสั่งในรอบนี้แล้ว')
        if s.round_locked:
            raise ActivityError('รอบนี้ปิดรับคำสั่งแล้ว')

        _enroll_latecomer_if_allowed(s, user)
        if round_number is not None and int(round_number) != int(s.current_round):
            raise ActivityError('ไม่สามารถส่งคำสั่งข้ามรอบได้')

        rn = int(s.current_round or 1)
        cur_count = CustomGameAction.objects.filter(session=s, round_number=rn, user=user).count()
        if cur_count >= MAX_ACTIONS_PER_USER_ROUND:
            raise ActivityError(f'ส่งคำสั่งในรอบนี้ครบจำนวนสูงสุดแล้ว ({MAX_ACTIONS_PER_USER_ROUND} ครั้ง)')

        CustomGameAction.objects.create(
            session=s,
            round_number=rn,
            user=user,
            action_type=act_type,
            payload=clean_payload,
        )
        s.bump_revision()
    session.refresh_from_db()
    return session


def get_custom_game_actions(session, round_number=None, since_id=None, limit=200):
    rn = int(round_number or session.current_round or 1)
    enrolled_map = {int(p['id']): p for p in (session.enrolled_players or [])}
    qs = CustomGameAction.objects.filter(session=session, round_number=rn).select_related('user').order_by('id')
    if since_id is not None:
        qs = qs.filter(id__gt=int(since_id))
    return [_serialize_action_row(a, enrolled_map) for a in qs[:limit]]


def clear_custom_game_actions(session, round_number=None):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        rn = int(round_number or s.current_round or 1)
        CustomGameAction.objects.filter(session=s, round_number=rn).delete()
        s.bump_revision()
    session.refresh_from_db()
    return session


def add_custom_game_scores(session, updates):
    """อัปเดต/สะสมคะแนนถาวรในรอบเกม: รับ dict {user_id: delta} หรือ list [{user_id, delta, set_score, meta}]"""
    from composn.models import User

    if isinstance(updates, dict):
        items = [{'user_id': k, 'delta': v} for k, v in updates.items()]
    elif isinstance(updates, list):
        items = updates
    else:
        raise ActivityError('รูปแบบข้อมูลคะแนนไม่ถูกต้อง')

    normalized = []
    target_uids = set()
    for item in items:
        if not isinstance(item, dict) or 'user_id' not in item:
            raise ActivityError('รายการคะแนนต้องมี user_id')
        try:
            uid = int(item['user_id'])
        except (TypeError, ValueError):
            raise ActivityError(f'user_id ไม่ถูกต้อง: {item.get("user_id")}')
        has_set = 'set_score' in item and item['set_score'] is not None
        try:
            val = float(item['set_score'] if has_set else item.get('delta', 0))
        except (TypeError, ValueError):
            raise ActivityError('ค่าคะแนนต้องเป็นตัวเลข')
        meta = item.get('meta') if isinstance(item.get('meta'), dict) else None
        normalized.append((uid, has_set, val, meta))
        target_uids.add(uid)

    if not normalized:
        return session

    valid_uids = set(User.objects.filter(pk__in=target_uids).values_list('pk', flat=True))
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        existing = {
            sc.user_id: sc
            for sc in CustomGameScore.objects.filter(session=s, user_id__in=valid_uids)
        }
        for uid, has_set, val, meta in normalized:
            if uid not in valid_uids:
                continue
            sc_obj = existing.get(uid)
            if sc_obj is None:
                sc_obj = CustomGameScore(
                    session=s,
                    user_id=uid,
                    score=round(val, 4),
                    meta=meta or {},
                )
                sc_obj.save()
                existing[uid] = sc_obj
            else:
                sc_obj.score = round(val if has_set else (float(sc_obj.score) + val), 4)
                update_cols = ['score', 'updated_at']
                if meta is not None:
                    sc_obj.meta = meta
                    update_cols.append('meta')
                sc_obj.save(update_fields=update_cols)
        s.bump_revision()
    session.refresh_from_db()
    return session


def reset_custom_game_scores(session):
    with transaction.atomic():
        s = CustomGameSession.objects.select_for_update().get(pk=session.pk)
        CustomGameScore.objects.filter(session=s).delete()
        s.bump_revision()
    session.refresh_from_db()
    return session


def build_custom_game_leaderboard(session, viewer_user=None):
    enrolled_map = {int(p['id']): p for p in (session.enrolled_players or [])}
    viewer_pk = viewer_user.pk if (viewer_user and getattr(viewer_user, 'is_authenticated', False)) else None
    rows = []
    for sc in CustomGameScore.objects.filter(session=session).select_related('user').order_by('-score', 'user__camp1_code'):
        p_info = enrolled_map.get(sc.user_id)
        rows.append({
            'user_id': sc.user_id,
            'code': sc.user.camp1_code,
            'name': sc.user.get_full_name() or sc.user.camp1_code,
            'group_id': p_info['group_id'] if p_info else None,
            'group_name': p_info['group_name'] if p_info else '',
            'score': sc.score,
            'meta': sc.meta or {},
            'is_me': viewer_pk is not None and sc.user_id == viewer_pk,
        })
    return rows


def serialize_custom_game_state(session, viewer_user=None, is_teacher=False):
    app = session.app
    players = list(session.enrolled_players or [])
    enrolled_map = {int(p['id']): p for p in players}
    waiting_next_game = False
    me_data = None
    viewer_gid = None

    if not is_teacher and viewer_user and getattr(viewer_user, 'is_authenticated', False):
        if session.status == CustomGameSession.STATUS_WAITING:
            grp = _find_user_group(session, viewer_user)
            me_data = {**_player_dict(viewer_user, grp), 'is_enrolled': False, 'waiting_next_game': False}
        else:
            p_info = enrolled_map.get(viewer_user.pk)
            if p_info:
                me_data = {**p_info, 'is_enrolled': True, 'waiting_next_game': False}
                viewer_gid = p_info.get('group_id')
            elif app.lock_latecomers:
                waiting_next_game = True
                me_data = {**_player_dict(viewer_user, None), 'is_enrolled': False, 'waiting_next_game': True}
            else:
                grp = _find_user_group(session, viewer_user)
                me_data = {**_player_dict(viewer_user, grp), 'is_enrolled': True, 'waiting_next_game': False}
                viewer_gid = grp.pk if grp else None

    if is_teacher:
        submissions = get_custom_game_submissions(session, session.current_round)
        my_submission = None
        submitted_count = len(submissions)
        actions = get_custom_game_actions(session, session.current_round)
        my_actions = []
        action_count = len(actions)
    else:
        submitted_count = CustomGameSubmission.objects.filter(session=session, round_number=session.current_round).count()
        action_count = CustomGameAction.objects.filter(session=session, round_number=session.current_round).count()
        if waiting_next_game or not viewer_user:
            submissions = []
            my_submission = None
            actions = []
            my_actions = []
        else:
            own = CustomGameSubmission.objects.filter(
                session=session, round_number=session.current_round, user=viewer_user,
            ).first()
            my_submission = (
                {
                    'round_number': own.round_number,
                    'payload': own.payload,
                    'submitted_at': timezone.localtime(own.submitted_at).strftime('%H:%M:%S'),
                }
                if own else None
            )
            submissions = [{
                'user_id': viewer_user.pk,
                'code': viewer_user.camp1_code,
                'full_name': viewer_user.get_full_name() or viewer_user.camp1_code,
                **my_submission,
            }] if my_submission else []
            own_acts = (
                CustomGameAction.objects.filter(
                    session=session, round_number=session.current_round, user=viewer_user,
                ).select_related('user').order_by('id')[:MAX_ACTIONS_PER_USER_ROUND]
            )
            my_actions = [_serialize_action_row(a, enrolled_map) for a in own_acts]
            actions = my_actions

    my_private = None
    player_states = None
    if is_teacher:
        player_states = dict(session.player_private_states or {})
    elif not waiting_next_game and viewer_user and getattr(viewer_user, 'is_authenticated', False):
        my_private = dict((session.player_private_states or {}).get(str(viewer_user.pk)) or {})

    leaderboard = (
        [] if waiting_next_game
        else build_custom_game_leaderboard(session, viewer_user=None if is_teacher else viewer_user)
    )

    chat_payload = {'enabled': bool(app.enable_chat), 'title': 'ห้องแชท', 'messages': []}
    if app.enable_chat and not waiting_next_game:
        msg_qs = CustomGameMessage.objects.filter(session=session).select_related('user')
        if session.mode == CustomGameSession.MODE_GROUP:
            if not is_teacher:
                msg_qs = msg_qs.filter(group_id_scope=viewer_gid) if viewer_gid is not None else msg_qs.none()
            chat_payload['title'] = 'ห้องแชทเฉพาะกลุ่ม'
        else:
            msg_qs = msg_qs.filter(group_id_scope__isnull=True)
            chat_payload['title'] = 'ห้องแชทปั่น / พูดคุยทั้งห้อง'
        recent = list(msg_qs.order_by('-id')[:35])
        recent.reverse()
        chat_payload['messages'] = [
            {
                'id': m.pk,
                'user_id': m.user_id,
                'code': m.user.camp1_code,
                'nickname': m.user.nickname or '',
                'message': m.message,
                'group_id': m.group_id_scope,
                'time': timezone.localtime(m.created_at).strftime('%H:%M:%S'),
            }
            for m in recent
        ]

    now = timezone.now()
    countdown_active = bool(session.status == CustomGameSession.STATUS_PLAYING and session.countdown_ends_at is not None)
    countdown_remaining_ms = (
        max(0, int((session.countdown_ends_at - now).total_seconds() * 1000))
        if countdown_active else None
    )
    logged_in_ready_count = (
        (get_logged_in_today_students_qs(session.academic_year).count()
         if app.lock_latecomers else get_current_students_qs(session.academic_year).count())
        if session.status == CustomGameSession.STATUS_WAITING else None
    )

    return {
        'ok': True,
        'sdk_version': CURRENT_SDK_VERSION,
        'revision': session.revision,
        'role': 'staff' if is_teacher else 'student',
        'waiting_next_game': waiting_next_game,
        'app': {
            'id': app.pk,
            'slug': app.slug,
            'title': app.title,
            'sdk_version': app.sdk_version,
            'supports_groups': app.supports_groups,
            'lock_latecomers': app.lock_latecomers,
            'enable_chat': app.enable_chat,
        },
        'session': {
            'id': session.pk,
            'title': session.title,
            'mode': session.mode,
            'status': session.status,
            'current_round': session.current_round,
            'round_locked': bool(session.round_locked),
            'countdown_active': countdown_active,
            'countdown_remaining_ms': countdown_remaining_ms,
            'logged_in_ready_count': logged_in_ready_count,
        },
        'me': me_data,
        'myPrivate': my_private,
        'playerStates': player_states,
        'players': [] if waiting_next_game else players,
        'state': {} if waiting_next_game else (session.public_state or {}),
        'secret': dict(session.staff_private_state or {}) if is_teacher else None,
        'submissions': submissions,
        'mySubmission': my_submission,
        'submittedCount': submitted_count,
        'actions': actions,
        'myActions': my_actions,
        'actionCount': action_count,
        'leaderboard': leaderboard,
        'chat': chat_payload,
    }
