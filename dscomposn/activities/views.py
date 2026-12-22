"""
Views และ JSON APIs สำหรับระบบกิจกรรม (เฉพาะนักเรียนปัจจุบัน)
"""
import json

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from composn.audit import log_action
from composn.context_processors import get_academic_year_choices
from composn.decorators import staff_perm_required
from composn.models import User
from composn.utils import safe_int as _safe_int

from .helpers import (
    current_student_required, get_current_students_qs, get_current_year,
    get_today_login_bounds, is_current_student, next_series_title, student_display_dict,
)
from .models import (
    ActivityGameApp,
    ActivityGroupSession,
    CustomGameSession,
    FruitBasketGame,
    GROUP_COLORS,
    MASTERLOGIC_ALL_KEYS,
    MASTERLOGIC_COLORS,
    MasterLogicGame,
    PositionXGame,
    PositionXTable,
    TrophyLineGame,
    invalidate_activity_badge_cache,
)
from .services_groups import (
    ActivityError,
    create_group_session,
    edit_group_session,
    randomize_session_groups,
    recolor_group,
    resize_session_groups,
    serialize_group_session_state,
    set_session_status,
    set_session_visibility,
    student_move_self,
    teacher_move_member,
)
from .services_masterlogic import (
    create_masterlogic_game,
    finish_masterlogic_game,
    generate_random_secret,
    serialize_masterlogic_state,
    set_masterlogic_scoreboard_visibility,
    skip_masterlogic_turn,
    start_masterlogic_game,
    submit_masterlogic_guess,
)
from .services_positionx import (
    choose_positionx_row,
    choose_positionx_row_on_table,
    create_positionx_game,
    finish_positionx_game,
    force_resolve_positionx_round,
    get_positionx_play_history,
    recommended_positionx_defaults,
    serialize_positionx_state,
    set_positionx_scoreboard_visibility,
    start_positionx_game,
    submit_positionx_card,
)
from .services_trophyline import (
    cancel_trophyline_countdown,
    close_trophyline_round,
    create_trophyline_game,
    enforce_trophyline_countdown,
    recommended_trophyline_defaults,
    reset_trophyline_round,
    reveal_and_score_trophyline,
    reveal_trophyline_round,
    serialize_trophyline_state,
    set_trophyline_scoreboard_visibility,
    start_trophyline_countdown,
    start_trophyline_round,
    submit_trophyline_number,
)
from .services_fruitbasket import (
    FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS,
    cancel_fruitbasket_countdown,
    clear_fruitbasket_chat,
    close_fruitbasket_round,
    create_fruitbasket_game,
    enforce_fruitbasket_countdown,
    reset_fruitbasket_round,
    send_fruitbasket_team_message,
    serialize_fruitbasket_state,
    set_fruitbasket_scoreboard_visibility,
    start_fruitbasket_countdown,
    start_fruitbasket_round,
    submit_fruitbasket_play,
)
from .builtin_sdk_templates import (
    BUILTIN_GAME_SEEDS,
    DSGAME_AI_PROMPT_TEMPLATE,
    STARTER_SDK_TEMPLATE,
)
from .services_customgame import (
    BUILTIN_ROUTES,
    add_custom_game_scores,
    cancel_custom_game_countdown,
    clear_custom_game_actions,
    clear_custom_game_chat,
    clear_custom_game_submissions,
    create_custom_game_session,
    delete_activity_game_app,
    enforce_custom_game_countdown,
    ensure_default_activity_games,
    get_custom_game_actions,
    get_custom_game_submissions,
    reset_custom_game_scores,
    sanitize_rules_html,
    save_activity_game_app,
    send_custom_game_action,
    send_custom_game_chat,
    serialize_custom_game_state,
    set_custom_game_player_states,
    start_custom_game_countdown,
    start_custom_game_session,
    submit_custom_game_answer,
    update_custom_game_state,
)


def _parse_payload(request):
    """รองรับทั้ง application/json และ form-urlencoded"""
    if request.content_type and 'application/json' in request.content_type:
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    return request.POST


def _is_teacher_user(user):
    if not user or not user.is_authenticated:
        return False
    return user.role == User.ROLE_ADMIN or (user.role == User.ROLE_STAFF and user.can_activities)


def _check_teacher_or_current_student_api(request, year=None):
    if not request.user.is_authenticated:
        return JsonResponse({'ok': False, 'error': 'กรุณาเข้าสู่ระบบ'}, status=401)
    if _is_teacher_user(request.user):
        return None
    # แคชผลตรวจสิทธิ์สั้นๆ เพื่อลด query ตอน poll สถานะทุก 2 วินาทีจากนักเรียนหลายคน
    ck = f'dscomposn:act_student_ok:{request.user.pk}:{year}'
    if cache.get(ck):
        return None
    if is_current_student(request.user, year=year):
        cache.set(ck, True, 15)
        return None
    return JsonResponse({'ok': False, 'error': 'ไม่มีสิทธิ์เข้าถึงข้อมูลกิจกรรมนี้'}, status=403)


MAX_DSGAME_IMPORT_BYTES = 1024 * 1024


def _is_builtin_enabled(builtin_key):
    """คืน True หากเกม Built-in ยังเปิดใช้งานอยู่ (หรือยังไม่ถูกลงทะเบียนใน ActivityGameApp)
    แคชผล 30 วินาที (ล้างอัตโนมัติเมื่อบันทึก/สลับเกมผ่าน invalidate_activity_menu_cache)"""
    cache_key = f'dscomposn:builtin_enabled:{builtin_key}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    app = ActivityGameApp.objects.filter(builtin_key=builtin_key).only('is_enabled', 'engine_mode').first()
    result = True if app is None else bool(app.is_enabled)
    cache.set(cache_key, result, 30)
    return result


def _require_builtin_student_enabled(builtin_key, is_api=False):
    if not _is_builtin_enabled(builtin_key):
        if is_api:
            return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
        raise PermissionDenied('เกมนี้ปิดให้บริการชั่วคราว')
    return None


def _resolve_staff_activity_year(request):
    """คืน (view_year, current_year, year_choices) โดยรองรับ ?year= สำหรับดูข้อมูลย้อนหลัง"""
    current_year = get_current_year()
    year_choices = get_academic_year_choices()
    raw_year = _safe_int(request.GET.get('year'))
    if raw_year and (raw_year in year_choices or raw_year == current_year):
        view_year = raw_year
    else:
        view_year = current_year
    return view_year, current_year, year_choices


def _get_staff_group_sessions_with_counts(year):
    """คืนรายการ ActivityGroupSession พร้อมจำนวนสมาชิก (annotated) สำหรับ dropdown"""
    return list(
        ActivityGroupSession.objects.filter(academic_year=year)
        .annotate(member_count=Count('memberships'))
    )


@current_student_required
def student_lobby(request):
    """ศูนย์รวมกิจกรรม/เกมสำหรับนักเรียนปัจจุบัน"""
    year = get_current_year()
    group_sessions = list(
        ActivityGroupSession.objects.filter(
            academic_year=year,
            status__in=(ActivityGroupSession.STATUS_OPEN, ActivityGroupSession.STATUS_FINALIZED),
        ).annotate(member_count=Count('memberships'))
    )
    open_group_count = sum(1 for gs in group_sessions if gs.status == ActivityGroupSession.STATUS_OPEN)

    ml_games = list(MasterLogicGame.objects.filter(academic_year=year))
    px_games = list(PositionXGame.objects.filter(academic_year=year))
    tl_games = list(TrophyLineGame.objects.filter(academic_year=year))
    fb_games = list(FruitBasketGame.objects.filter(academic_year=year))
    cg_sessions = list(CustomGameSession.objects.filter(academic_year=year, app__is_enabled=True).select_related('app'))

    builtin_stats = {
        'masterlogic': {
            'total': len(ml_games),
            'active': [g for g in ml_games if g.status in (MasterLogicGame.STATUS_WAITING, MasterLogicGame.STATUS_PLAYING)],
            'url': reverse('activities:student_masterlogic'),
        },
        'positionx': {
            'total': len(px_games),
            'active': [g for g in px_games if g.status in (PositionXGame.STATUS_WAITING, PositionXGame.STATUS_PLAYING)],
            'url': reverse('activities:student_positionx'),
        },
        'trophyline': {
            'total': len(tl_games),
            'active': [g for g in tl_games if g.status in (
                TrophyLineGame.STATUS_WAITING, TrophyLineGame.STATUS_ROUND_OPEN, TrophyLineGame.STATUS_ROUND_CLOSED,
            )],
            'url': reverse('activities:student_trophyline'),
        },
        'fruitbasket': {
            'total': len(fb_games),
            'active': [g for g in fb_games if g.status in (
                FruitBasketGame.STATUS_WAITING, FruitBasketGame.STATUS_ROUND_OPEN, FruitBasketGame.STATUS_ROUND_CLOSED,
            )],
            'url': reverse('activities:student_fruitbasket'),
        },
    }
    custom_by_app = {}
    for s in cg_sessions:
        custom_by_app.setdefault(s.app_id, []).append(s)

    if ActivityGameApp.objects.exists():
        app_rows = list(ActivityGameApp.objects.filter(is_enabled=True).order_by('sort_order', 'id'))
    else:
        app_rows = [
            ActivityGameApp(
                slug=seed['slug'],
                title=seed['title'],
                icon=seed['icon'],
                color_class=seed['color_class'],
                description=seed.get('description', ''),
                builtin_key=seed.get('builtin_key', ''),
                engine_mode=ActivityGameApp.ENGINE_BUILTIN,
                is_enabled=True,
            )
            for seed in BUILTIN_GAME_SEEDS
        ]

    game_cards = []
    for app in app_rows:
        if app.engine_mode == ActivityGameApp.ENGINE_BUILTIN and app.builtin_key in builtin_stats:
            st = builtin_stats[app.builtin_key]
            active_list = st['active']
            total_count = st['total']
            url = st['url']
        else:
            app_sessions = custom_by_app.get(app.pk, [])
            active_list = [
                s for s in app_sessions
                if s.status in (CustomGameSession.STATUS_WAITING, CustomGameSession.STATUS_PLAYING)
            ]
            total_count = len(app_sessions)
            url = reverse('activities:student_custom_game', args=[app.slug])

        active_count = len(active_list)
        if active_count > 0:
            has_playing = any(
                getattr(g, 'status', '') in ('playing', 'round_open', 'round_closed')
                for g in active_list
            )
            status_label = 'กำลังเล่น' if has_playing else 'เปิดให้เข้า'
            badge_class = 'bg-success' if has_playing else 'bg-primary'
        elif total_count > 0:
            status_label = 'จบเกมแล้ว (ดูผล)'
            badge_class = 'bg-secondary'
        else:
            status_label = 'ยังไม่มีรอบที่เปิด'
            badge_class = 'bg-light text-muted border'

        game_cards.append({
            'title': app.title,
            'slug': app.slug,
            'icon': app.icon or 'bi-joystick',
            'color_class': app.color_class or 'text-primary',
            'description': app.description or '',
            'url': url,
            'active_count': active_count,
            'total_count': total_count,
            'status_label': status_label,
            'badge_class': badge_class,
            'is_active': active_count > 0,
            'active_titles': [g.title for g in active_list[:3]],
        })

    return render(request, 'activities/student_lobby.html', {
        'academic_year': year,
        'group_sessions': group_sessions,
        'open_group_count': open_group_count,
        'game_cards': game_cards,
    })


# =============================================================================
# 1. จับกลุ่ม (Grouping)
# =============================================================================
@staff_perm_required('staff_can_activities')
def staff_groups(request):
    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                session = create_group_session(
                    title=request.POST.get('title'),
                    mode=request.POST.get('mode') or ActivityGroupSession.MODE_TEACHER,
                    group_count=request.POST.get('group_count') or 5,
                    distribute_school=bool(request.POST.get('distribute_school')),
                    distribute_level=bool(request.POST.get('distribute_level')),
                    distribute_gender=bool(request.POST.get('distribute_gender')),
                    show_all_members_to_students=bool(request.POST.get('show_all_members_to_students')),
                    only_logged_in_students=bool(request.POST.get('only_logged_in_students')),
                    has_custom_participants=bool(request.POST.get('has_custom_participants')),
                    selected_student_ids=request.POST.getlist('selected_student_ids'),
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_activity_group_session', target=session, request=request)
                messages.success(request, f'สร้างชุดจับกลุ่ม "{session.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_groups')}?session={session.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    sessions = list(ActivityGroupSession.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('session'))
    active_session = next((s for s in sessions if s.pk == selected_id), None) if selected_id else None
    if active_session is None and sessions:
        active_session = sessions[0]

    initial_state = serialize_group_session_state(active_session, is_teacher=True) if active_session else None
    bounds = get_today_login_bounds()
    create_students = [student_display_dict(u, bounds=bounds) for u in get_current_students_qs(current_year)]
    logged_in_today_count = sum(1 for s in create_students if s['is_logged_in_today'])

    return render(request, 'activities/staff_groups.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'sessions': sessions,
        'active_session': active_session,
        'default_title': next_series_title(ActivityGroupSession, 'จับกลุ่ม', current_year),
        'initial_state': initial_state,
        'group_colors': GROUP_COLORS,
        'total_current_students': len(create_students),
        'logged_in_today_count': logged_in_today_count,
        'create_students': create_students,
    })


@current_student_required
def student_groups(request):
    year = get_current_year()
    sessions = list(
        ActivityGroupSession.objects.filter(
            academic_year=year,
            status__in=(ActivityGroupSession.STATUS_OPEN, ActivityGroupSession.STATUS_FINALIZED),
        )
    )
    selected_id = _safe_int(request.GET.get('session'))
    active_session = next((s for s in sessions if s.pk == selected_id), None) if selected_id else None
    if active_session is None and sessions:
        # ให้ความสำคัญกับชุดที่กำลังเปิดให้ลากก่อน
        active_session = next(
            (s for s in sessions if s.status == ActivityGroupSession.STATUS_OPEN),
            sessions[0],
        )

    initial_state = (
        serialize_group_session_state(active_session, viewer_user=request.user, is_teacher=False)
        if active_session else None
    )
    return render(request, 'activities/student_groups.html', {
        'academic_year': year,
        'sessions': sessions,
        'active_session': active_session,
        'initial_state': initial_state,
    })


@require_GET
def api_groups_state(request, session_id):
    session = get_object_or_404(ActivityGroupSession, pk=session_id)
    denied = _check_teacher_or_current_student_api(request, year=session.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher and session.status == ActivityGroupSession.STATUS_DRAFT:
        return JsonResponse({'ok': False, 'error': 'ชุดจับกลุ่มนี้ยังไม่เปิดให้นักเรียนดู'}, status=403)
    client_rev = _safe_int(request.GET.get('rev'))
    if client_rev is not None and client_rev == session.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': session.revision})
    return JsonResponse(serialize_group_session_state(session, viewer_user=request.user, is_teacher=is_teacher))


@require_POST
@current_student_required
def api_groups_student_move(request, session_id):
    session = get_object_or_404(ActivityGroupSession, pk=session_id)
    data = _parse_payload(request)
    target_group_id = data.get('group_id')
    try:
        student_move_self(session, request.user, target_group_id=target_group_id)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    session.refresh_from_db()
    return JsonResponse(serialize_group_session_state(session, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_groups_teacher_action(request, session_id):
    session = get_object_or_404(ActivityGroupSession, pk=session_id)
    data = _parse_payload(request)
    action = data.get('action')
    try:
        if action == 'randomize':
            randomize_session_groups(
                session,
                distribute_school=data.get('distribute_school'),
                distribute_level=data.get('distribute_level'),
                distribute_gender=data.get('distribute_gender'),
                only_unassigned=False,
                actor=request.user,
            )
        elif action == 'fill_unassigned':
            randomize_session_groups(
                session,
                distribute_school=data.get('distribute_school'),
                distribute_level=data.get('distribute_level'),
                distribute_gender=data.get('distribute_gender'),
                only_unassigned=True,
                actor=request.user,
            )
        elif action == 'move_member':
            teacher_move_member(
                session,
                student_id=_safe_int(data.get('student_id')),
                target_group_id=data.get('group_id'),
                actor=request.user,
            )
        elif action == 'resize_groups':
            resize_session_groups(session, data.get('group_count'), actor=request.user)
        elif action == 'rename_group':
            if session.status == ActivityGroupSession.STATUS_FINALIZED:
                raise ActivityError('ชุดจับกลุ่มนี้สรุปแล้ว กรุณาปลดล็อกก่อนเปลี่ยนชื่อกลุ่ม')
            grp = session.groups.filter(pk=_safe_int(data.get('group_id'))).first()
            if not grp:
                raise ActivityError('ไม่พบกลุ่มที่ระบุ')
            new_name = (data.get('name') or '').strip()[:100]
            if not new_name:
                raise ActivityError('กรุณากรอกชื่อกลุ่ม')
            grp.name = new_name
            grp.save(update_fields=['name'])
            session.bump_revision()
        elif action == 'open':
            set_session_status(session, ActivityGroupSession.STATUS_OPEN)
        elif action == 'finalize':
            set_session_status(session, ActivityGroupSession.STATUS_FINALIZED)
        elif action == 'reopen':
            target_st = (
                ActivityGroupSession.STATUS_OPEN
                if session.mode == ActivityGroupSession.MODE_SELF
                else ActivityGroupSession.STATUS_DRAFT
            )
            set_session_status(session, target_st)
        elif action == 'toggle_visibility':
            set_session_visibility(session, bool(data.get('show_all_members_to_students')))
        elif action == 'recolor_group':
            recolor_group(session, _safe_int(data.get('group_id')), data.get('color'))
        elif action == 'edit_session':
            edit_group_session(
                session,
                title=data.get('title'),
                mode=data.get('mode'),
                group_count=data.get('group_count'),
                distribute_school=data.get('distribute_school'),
                distribute_level=data.get('distribute_level'),
                distribute_gender=data.get('distribute_gender'),
                show_all_members_to_students=data.get('show_all_members_to_students'),
                only_logged_in_students=data.get('only_logged_in_students'),
                has_custom_participants=data.get('has_custom_participants'),
                selected_student_ids=data.get('selected_student_ids'),
            )
        elif action == 'update_participants':
            edit_group_session(
                session,
                only_logged_in_students=data.get('only_logged_in_students'),
                has_custom_participants=data.get('has_custom_participants'),
                selected_student_ids=data.get('selected_student_ids'),
            )
        elif action == 'delete':
            yr = session.academic_year
            title = session.title
            session.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_activity_group_session', old_value={'title': title}, request=request)
            return JsonResponse({'ok': True, 'deleted': True, 'redirect': reverse('activities:staff_groups')})
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    session.refresh_from_db()
    return JsonResponse(serialize_group_session_state(session, viewer_user=request.user, is_teacher=True))


# =============================================================================
# 2. เกม MasterLogic
# =============================================================================
@staff_perm_required('staff_can_activities')
def staff_masterlogic(request):
    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                slots = _safe_int(request.POST.get('slots'), 4)
                avail_colors = request.POST.getlist('available_colors') or list(MASTERLOGIC_ALL_KEYS)
                allow_dup = bool(request.POST.get('allow_duplicates'))
                secret_raw = request.POST.get('secret_code_json') or ''
                secret_code = None
                if secret_raw.strip():
                    try:
                        parsed = json.loads(secret_raw)
                        if isinstance(parsed, list) and len(parsed) == slots and all(parsed):
                            secret_code = parsed
                    except ValueError:
                        secret_code = None
                if not secret_code:
                    secret_code = generate_random_secret(slots, avail_colors, allow_duplicates=allow_dup)

                gs_id = _safe_int(request.POST.get('group_session_id'))
                gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=current_year).first() if gs_id else None

                game = create_masterlogic_game(
                    title=request.POST.get('title'),
                    mode=request.POST.get('mode') or MasterLogicGame.MODE_SOLO,
                    slots=slots,
                    available_colors=avail_colors,
                    allow_duplicates=allow_dup,
                    secret_code=secret_code,
                    max_attempts=request.POST.get('max_attempts') or 12,
                    show_scoreboard_to_students=bool(request.POST.get('show_scoreboard_to_students')),
                    group_session=gs,
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_masterlogic_game', target=game, request=request)
                messages.success(request, f'สร้างโจทย์ MasterLogic "{game.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_masterlogic')}?game={game.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    games = list(MasterLogicGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = games[0]

    group_sessions = _get_staff_group_sessions_with_counts(year)
    preselected_gs_id = _safe_int(request.GET.get('group_session'))
    initial_state = serialize_masterlogic_state(active_game, is_teacher=True) if active_game else None

    return render(request, 'activities/staff_masterlogic.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'games': games,
        'active_game': active_game,
        'default_title': next_series_title(MasterLogicGame, 'MG', current_year),
        'group_sessions': group_sessions,
        'preselected_group_session_id': preselected_gs_id,
        'palette_all': MASTERLOGIC_COLORS,
        'initial_state': initial_state,
    })


@current_student_required
def student_masterlogic(request):
    _require_builtin_student_enabled('masterlogic')
    year = get_current_year()
    games = list(MasterLogicGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = next(
            (g for g in games if g.status == MasterLogicGame.STATUS_PLAYING),
            games[0],
        )

    initial_state = (
        serialize_masterlogic_state(active_game, viewer_user=request.user, is_teacher=False)
        if active_game else None
    )
    return render(request, 'activities/student_masterlogic.html', {
        'academic_year': year,
        'games': games,
        'active_game': active_game,
        'palette_all': MASTERLOGIC_COLORS,
        'initial_state': initial_state,
    })


@require_GET
def api_masterlogic_state(request, game_id):
    game = get_object_or_404(MasterLogicGame, pk=game_id)
    denied = _check_teacher_or_current_student_api(request, year=game.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher:
        blk = _require_builtin_student_enabled('masterlogic', is_api=True)
        if blk:
            return blk
    client_rev = _safe_int(request.GET.get('rev'))
    if client_rev is not None and client_rev == game.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': game.revision})
    return JsonResponse(serialize_masterlogic_state(game, viewer_user=request.user, is_teacher=is_teacher))


@require_POST
@current_student_required
def api_masterlogic_guess(request, game_id):
    blk = _require_builtin_student_enabled('masterlogic', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(MasterLogicGame, pk=game_id)
    data = _parse_payload(request)
    colors = data.get('colors')
    if isinstance(colors, str):
        try:
            colors = json.loads(colors)
        except ValueError:
            colors = []
    try:
        submit_masterlogic_guess(game, request.user, colors)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_masterlogic_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_masterlogic_teacher_action(request, game_id):
    game = get_object_or_404(MasterLogicGame, pk=game_id)
    data = _parse_payload(request)
    action = data.get('action')
    try:
        if action == 'start':
            start_masterlogic_game(game)
        elif action == 'finish':
            finish_masterlogic_game(game)
        elif action == 'skip_turn':
            skip_masterlogic_turn(game, _safe_int(data.get('board_id')))
        elif action == 'toggle_scoreboard':
            set_masterlogic_scoreboard_visibility(game, bool(data.get('show_scoreboard_to_students')))
        elif action == 'delete':
            yr = game.academic_year
            title = game.title
            game.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_masterlogic_game', old_value={'title': title}, request=request)
            return JsonResponse({'ok': True, 'deleted': True, 'redirect': reverse('activities:staff_masterlogic')})
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    game.refresh_from_db()
    return JsonResponse(serialize_masterlogic_state(game, is_teacher=True))


# =============================================================================
# 3. เกม Position X (ดัดแปลงจาก 6 nimmt!)
# =============================================================================
@staff_perm_required('staff_can_activities')
def staff_positionx(request):
    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                mode = request.POST.get('mode') or PositionXGame.MODE_GROUP
                gs_id = _safe_int(request.POST.get('group_session_id'))
                gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=current_year).first() if gs_id else None
                game = create_positionx_game(
                    title=request.POST.get('title'),
                    mode=mode,
                    total_cards=request.POST.get('total_cards') or 104,
                    position_x=request.POST.get('position_x') or 6,
                    num_rows=request.POST.get('num_rows') or 4,
                    hand_size=request.POST.get('hand_size') or 10,
                    auto_pick_min_row=bool(request.POST.get('auto_pick_min_row')),
                    show_scoreboard_to_students=bool(request.POST.get('show_scoreboard_to_students')),
                    group_session=gs,
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_positionx_game', target=game, request=request)
                messages.success(request, f'สร้างรอบ Position X "{game.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_positionx')}?game={game.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    games = list(PositionXGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = games[0]

    group_sessions = _get_staff_group_sessions_with_counts(year)
    preselected_gs_id = _safe_int(request.GET.get('group_session'))
    default_gs = next((g for g in group_sessions if g.pk == preselected_gs_id), None) if preselected_gs_id else (group_sessions[0] if group_sessions else None)
    defaults_group = recommended_positionx_defaults(PositionXGame.MODE_GROUP, group_session=default_gs, year=year)
    defaults_solo = recommended_positionx_defaults(PositionXGame.MODE_SOLO, year=year)
    initial_state = serialize_positionx_state(active_game, is_teacher=True) if active_game else None
    play_history = get_positionx_play_history(year, is_teacher=True)

    return render(request, 'activities/staff_positionx.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'games': games,
        'active_game': active_game,
        'default_title': next_series_title(PositionXGame, 'PX', current_year),
        'group_sessions': group_sessions,
        'preselected_group_session_id': preselected_gs_id,
        'defaults_group': defaults_group,
        'defaults_solo': defaults_solo,
        'play_history': play_history,
        'initial_state': initial_state,
    })


@current_student_required
def student_positionx(request):
    _require_builtin_student_enabled('positionx')
    year = get_current_year()
    games = list(PositionXGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = next(
            (g for g in games if g.status == PositionXGame.STATUS_PLAYING),
            games[0],
        )

    initial_state = (
        serialize_positionx_state(active_game, viewer_user=request.user, is_teacher=False)
        if active_game else None
    )
    play_history = get_positionx_play_history(year, viewer_user=request.user, is_teacher=False)
    return render(request, 'activities/student_positionx.html', {
        'academic_year': year,
        'games': games,
        'active_game': active_game,
        'play_history': play_history,
        'initial_state': initial_state,
    })


@require_GET
@staff_perm_required('staff_can_activities')
def api_positionx_defaults(request):
    mode = request.GET.get('mode') or PositionXGame.MODE_GROUP
    gs_id = _safe_int(request.GET.get('group_session_id'))
    yr = get_current_year()
    gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=yr).first() if gs_id else None
    data = recommended_positionx_defaults(mode, group_session=gs, year=yr)
    data['ok'] = True
    return JsonResponse(data)


@require_GET
def api_positionx_state(request, game_id):
    game = get_object_or_404(PositionXGame, pk=game_id)
    denied = _check_teacher_or_current_student_api(request, year=game.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher:
        blk = _require_builtin_student_enabled('positionx', is_api=True)
        if blk:
            return blk
    client_rev = _safe_int(request.GET.get('rev'))
    table_id = _safe_int(request.GET.get('table_id'))
    if client_rev is not None and client_rev == game.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': game.revision})
    return JsonResponse(
        serialize_positionx_state(game, viewer_user=request.user, is_teacher=is_teacher, table_id=table_id)
    )


@require_POST
@current_student_required
def api_positionx_select_card(request, game_id):
    blk = _require_builtin_student_enabled('positionx', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(PositionXGame, pk=game_id)
    data = _parse_payload(request)
    try:
        submit_positionx_card(game, request.user, data.get('card'))
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_positionx_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@current_student_required
def api_positionx_choose_row(request, game_id):
    blk = _require_builtin_student_enabled('positionx', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(PositionXGame, pk=game_id)
    data = _parse_payload(request)
    try:
        choose_positionx_row(game, request.user, data.get('row_index'), is_teacher_override=False)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_positionx_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_positionx_teacher_action(request, game_id):
    game = get_object_or_404(PositionXGame, pk=game_id)
    data = _parse_payload(request)
    action = data.get('action')
    table_id = _safe_int(data.get('table_id'))
    try:
        if action == 'start':
            start_positionx_game(game)
        elif action == 'finish':
            finish_positionx_game(game)
        elif action == 'force_round':
            if not table_id:
                t = game.tables.exclude(phase=PositionXTable.PHASE_FINISHED).first()
                table_id = t.pk if t else None
            if not table_id:
                raise ActivityError('ไม่มีโต๊ะที่กำลังเล่นอยู่')
            force_resolve_positionx_round(game, table_id)
        elif action == 'auto_choose_row':
            if table_id:
                tbl = game.tables.filter(pk=table_id, phase=PositionXTable.PHASE_CHOOSING_ROW).first()
            else:
                tbl = game.tables.filter(phase=PositionXTable.PHASE_CHOOSING_ROW).first()
            if not tbl:
                raise ActivityError('ไม่มีโต๊ะที่กำลังรอเลือกแถว')
            rows_state = tbl.rows_state or []
            min_idx = min(range(len(rows_state)), key=lambda i: (len(rows_state[i]), i))
            choose_positionx_row_on_table(game, tbl.pk, None, min_idx, is_teacher_override=True)
        elif action == 'toggle_scoreboard':
            set_positionx_scoreboard_visibility(game, bool(data.get('show_scoreboard_to_students')))
        elif action == 'delete':
            yr = game.academic_year
            title = game.title
            game.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_positionx_game', old_value={'title': title}, request=request)
            return JsonResponse({'ok': True, 'deleted': True, 'redirect': reverse('activities:staff_positionx')})
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    game.refresh_from_db()
    return JsonResponse(serialize_positionx_state(game, is_teacher=True, table_id=table_id))


# =============================================================================
# 4. เกม Trophy Line
# =============================================================================
@staff_perm_required('staff_can_activities')
def staff_trophyline(request):
    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                mode = request.POST.get('mode') or TrophyLineGame.MODE_SOLO
                gs_id = _safe_int(request.POST.get('group_session_id'))
                gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=current_year).first() if gs_id else None
                game = create_trophyline_game(
                    title=request.POST.get('title'),
                    mode=mode,
                    min_number=request.POST.get('min_number') or 1,
                    max_number=request.POST.get('max_number') or 80,
                    show_scoreboard_to_students=bool(request.POST.get('show_scoreboard_to_students')),
                    group_session=gs,
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_trophyline_game', target=game, request=request)
                messages.success(request, f'สร้างเกม Trophy Line "{game.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_trophyline')}?game={game.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    games = list(TrophyLineGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = games[0]

    group_sessions = _get_staff_group_sessions_with_counts(year)
    preselected_gs_id = _safe_int(request.GET.get('group_session'))
    defaults_solo = recommended_trophyline_defaults(TrophyLineGame.MODE_SOLO, year=year)
    if active_game:
        active_game = enforce_trophyline_countdown(active_game)
    initial_state = serialize_trophyline_state(active_game, is_teacher=True) if active_game else None

    return render(request, 'activities/staff_trophyline.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'games': games,
        'active_game': active_game,
        'default_title': next_series_title(TrophyLineGame, 'TL', current_year),
        'group_sessions': group_sessions,
        'preselected_group_session_id': preselected_gs_id,
        'defaults_solo': defaults_solo,
        'initial_state': initial_state,
    })


@current_student_required
def student_trophyline(request):
    _require_builtin_student_enabled('trophyline')
    year = get_current_year()
    games = list(TrophyLineGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = next(
            (g for g in games if g.status in (TrophyLineGame.STATUS_ROUND_OPEN, TrophyLineGame.STATUS_ROUND_CLOSED)),
            games[0],
        )

    if active_game:
        active_game = enforce_trophyline_countdown(active_game)
    initial_state = (
        serialize_trophyline_state(active_game, viewer_user=request.user, is_teacher=False)
        if active_game else None
    )
    return render(request, 'activities/student_trophyline.html', {
        'academic_year': year,
        'games': games,
        'active_game': active_game,
        'initial_state': initial_state,
    })


@require_GET
@staff_perm_required('staff_can_activities')
def api_trophyline_defaults(request):
    mode = request.GET.get('mode') or TrophyLineGame.MODE_SOLO
    gs_id = _safe_int(request.GET.get('group_session_id'))
    yr = get_current_year()
    gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=yr).first() if gs_id else None
    min_num = _safe_int(request.GET.get('min_number'))
    max_num = _safe_int(request.GET.get('max_number'))
    data = recommended_trophyline_defaults(
        mode, group_session=gs, year=yr, min_number=min_num, max_number=max_num,
    )
    data['ok'] = True
    return JsonResponse(data)


@require_GET
def api_trophyline_state(request, game_id):
    game = get_object_or_404(TrophyLineGame, pk=game_id)
    denied = _check_teacher_or_current_student_api(request, year=game.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher:
        blk = _require_builtin_student_enabled('trophyline', is_api=True)
        if blk:
            return blk
    game = enforce_trophyline_countdown(game)
    client_rev = _safe_int(request.GET.get('rev'))
    table_id = _safe_int(request.GET.get('table_id'))
    if client_rev is not None and client_rev == game.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': game.revision})
    return JsonResponse(
        serialize_trophyline_state(game, viewer_user=request.user, is_teacher=is_teacher, table_id=table_id)
    )


@require_POST
@current_student_required
def api_trophyline_submit(request, game_id):
    blk = _require_builtin_student_enabled('trophyline', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(TrophyLineGame, pk=game_id)
    data = _parse_payload(request)
    try:
        num1 = data.get('number1') if 'number1' in data else data.get('number')
        num2 = data.get('number2')
        submit_trophyline_number(game, request.user, num1, num2)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_trophyline_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_trophyline_teacher_action(request, game_id):
    game = get_object_or_404(TrophyLineGame, pk=game_id)
    data = _parse_payload(request)
    action = data.get('action')
    table_id = _safe_int(data.get('table_id'))
    try:
        if action == 'start_round':
            start_trophyline_round(game)
        elif action == 'start_countdown':
            start_trophyline_countdown(game)
        elif action == 'cancel_countdown':
            cancel_trophyline_countdown(game)
        elif action == 'close_round':
            close_trophyline_round(game)
        elif action == 'reset_round':
            reset_trophyline_round(game)
        elif action == 'reveal_round':
            reveal_trophyline_round(game, _safe_int(data.get('round_number')))
        elif action == 'reveal':
            reveal_and_score_trophyline(game)
        elif action == 'toggle_scoreboard':
            set_trophyline_scoreboard_visibility(game, bool(data.get('show_scoreboard_to_students')))
        elif action == 'delete':
            yr = game.academic_year
            title = game.title
            game.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_trophyline_game', old_value={'title': title}, request=request)
            return JsonResponse({'ok': True, 'deleted': True, 'redirect': reverse('activities:staff_trophyline')})
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    game.refresh_from_db()
    return JsonResponse(serialize_trophyline_state(game, is_teacher=True, table_id=table_id))


# =============================================================================
# 5. Fruit Basket (ตะกร้าผลไม้)
# =============================================================================
@staff_perm_required('staff_can_activities')
def staff_fruitbasket(request):
    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                mode = request.POST.get('mode') or FruitBasketGame.MODE_SOLO
                gs_id = _safe_int(request.POST.get('group_session_id'))
                gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=current_year).first() if gs_id else None
                cd_sec = _safe_int(request.POST.get('countdown_seconds'), FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS)
                game = create_fruitbasket_game(
                    title=request.POST.get('title'),
                    mode=mode,
                    group_session=gs,
                    countdown_seconds=cd_sec,
                    show_scoreboard_to_students=bool(request.POST.get('show_scoreboard_to_students')),
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_fruitbasket_game', target=game, request=request)
                messages.success(request, f'สร้างเกม Fruit Basket "{game.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_fruitbasket')}?game={game.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    games = list(FruitBasketGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = games[0]

    group_sessions = _get_staff_group_sessions_with_counts(year)
    preselected_gs_id = _safe_int(request.GET.get('group_session'))
    if active_game:
        active_game = enforce_fruitbasket_countdown(active_game)
    initial_state = serialize_fruitbasket_state(active_game, is_teacher=True) if active_game else None

    return render(request, 'activities/staff_fruitbasket.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'games': games,
        'active_game': active_game,
        'default_title': next_series_title(FruitBasketGame, 'FB', current_year),
        'default_countdown_seconds': FRUITBASKET_DEFAULT_COUNTDOWN_SECONDS,
        'group_sessions': group_sessions,
        'preselected_group_session_id': preselected_gs_id,
        'initial_state': initial_state,
    })


@current_student_required
def student_fruitbasket(request):
    _require_builtin_student_enabled('fruitbasket')
    year = get_current_year()
    games = list(FruitBasketGame.objects.filter(academic_year=year))
    selected_id = _safe_int(request.GET.get('game'))
    active_game = next((g for g in games if g.pk == selected_id), None) if selected_id else None
    if active_game is None and games:
        active_game = next(
            (g for g in games if g.status in (FruitBasketGame.STATUS_ROUND_OPEN, FruitBasketGame.STATUS_ROUND_CLOSED)),
            games[0],
        )

    if active_game:
        active_game = enforce_fruitbasket_countdown(active_game)
    initial_state = (
        serialize_fruitbasket_state(active_game, viewer_user=request.user, is_teacher=False)
        if active_game else None
    )
    return render(request, 'activities/student_fruitbasket.html', {
        'academic_year': year,
        'games': games,
        'active_game': active_game,
        'initial_state': initial_state,
    })


@require_GET
def api_fruitbasket_state(request, game_id):
    game = get_object_or_404(FruitBasketGame, pk=game_id)
    denied = _check_teacher_or_current_student_api(request, year=game.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher:
        blk = _require_builtin_student_enabled('fruitbasket', is_api=True)
        if blk:
            return blk
    game = enforce_fruitbasket_countdown(game)
    client_rev = _safe_int(request.GET.get('rev'))
    table_id = _safe_int(request.GET.get('table_id'))
    if client_rev is not None and client_rev == game.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': game.revision})
    return JsonResponse(
        serialize_fruitbasket_state(game, viewer_user=request.user, is_teacher=is_teacher, table_id=table_id)
    )


@require_POST
@current_student_required
def api_fruitbasket_play(request, game_id):
    blk = _require_builtin_student_enabled('fruitbasket', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(FruitBasketGame, pk=game_id)
    data = _parse_payload(request)
    try:
        cards = data.get('cards')
        if cards is None and data.get('fruit') is not None:
            cards = [data.get('fruit')]
        submit_fruitbasket_play(game, request.user, cards)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_fruitbasket_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@current_student_required
def api_fruitbasket_team_chat(request, game_id):
    blk = _require_builtin_student_enabled('fruitbasket', is_api=True)
    if blk:
        return blk
    game = get_object_or_404(FruitBasketGame, pk=game_id)
    data = _parse_payload(request)
    try:
        send_fruitbasket_team_message(
            game, request.user, data.get('message'), is_signal=bool(data.get('is_signal')),
        )
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    game.refresh_from_db()
    return JsonResponse(serialize_fruitbasket_state(game, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_fruitbasket_teacher_action(request, game_id):
    game = get_object_or_404(FruitBasketGame, pk=game_id)
    data = _parse_payload(request)
    action = data.get('action')
    table_id = _safe_int(data.get('table_id'))
    try:
        if action == 'start_round':
            start_fruitbasket_round(game)
        elif action == 'start_countdown':
            start_fruitbasket_countdown(game)
        elif action == 'cancel_countdown':
            cancel_fruitbasket_countdown(game)
        elif action == 'close_round':
            close_fruitbasket_round(game)
        elif action == 'reset_round':
            reset_fruitbasket_round(game)
        elif action == 'toggle_scoreboard':
            set_fruitbasket_scoreboard_visibility(game, bool(data.get('show_scoreboard_to_students')))
        elif action == 'clear_chat':
            clear_fruitbasket_chat(game, table_id=table_id)
        elif action == 'delete':
            yr = game.academic_year
            title = game.title
            game.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_fruitbasket_game', old_value={'title': title}, request=request)
            return JsonResponse({'ok': True, 'deleted': True, 'redirect': reverse('activities:staff_fruitbasket')})
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    game.refresh_from_db()
    return JsonResponse(serialize_fruitbasket_state(game, is_teacher=True, table_id=table_id))


# =============================================================================
# 6. ตั้งค่ากิจกรรม / เกมกำหนดเอง (Activity Game Studio & Custom SDK)
# =============================================================================
STUDIO_ICON_CHOICES = [
    ('bi-joystick', 'Gamepad (Joystick)'),
    ('bi-controller', 'Controller'),
    ('bi-grid-3x2-gap-fill', 'MasterLogic Grid'),
    ('bi-layers-fill', 'Position X Layers'),
    ('bi-trophy-fill', 'Trophy Line'),
    ('bi-basket2-fill', 'Fruit Basket'),
    ('bi-dice-5-fill', 'Dice / สุ่ม'),
    ('bi-cards-fill', 'Cards / ไพ่'),
    ('bi-lightning-charge-fill', 'Speed / Quiz'),
    ('bi-puzzle-fill', 'Puzzle / ปริศนา'),
    ('bi-award-fill', 'Award / รางวัล'),
    ('bi-stars', 'Stars / พิเศษ'),
]

STUDIO_COLOR_CHOICES = [
    ('text-primary', 'น้ำเงิน (Primary)'),
    ('text-success', 'เขียว (Success)'),
    ('text-warning', 'เหลือง (Warning)'),
    ('text-danger', 'แดง (Danger)'),
    ('text-info', 'ฟ้า (Info)'),
    ('text-dark', 'เข้ม (Dark)'),
]


@staff_perm_required('staff_can_activities')
def staff_game_settings(request):
    is_admin = request.user.is_admin_role
    if request.method == 'POST':
        action = request.POST.get('action') or ''
        app_id = _safe_int(request.POST.get('app_id'))
        if action in ('duplicate', 'delete', 'restore_builtins', 'import_json') and not is_admin:
            raise PermissionDenied('เฉพาะผู้ดูแลระบบเท่านั้นที่สามารถเพิ่ม/นำเข้า/ทำสำเนา/ลบเกมได้')
        try:
            if action == 'toggle' and app_id:
                app_obj = get_object_or_404(ActivityGameApp, pk=app_id)
                app_obj.is_enabled = not app_obj.is_enabled
                app_obj.save(update_fields=['is_enabled', 'updated_at'])
                invalidate_activity_badge_cache(get_current_year())
                log_action(request.user, 'save_activity_game_app', target=app_obj, request=request)
                messages.success(
                    request,
                    f'{"เปิดใช้งาน" if app_obj.is_enabled else "ปิดซ่อนจากเมนู"}เกม "{app_obj.title}" เรียบร้อยแล้ว',
                )
            elif action in ('move_up', 'move_down') and app_id:
                apps = list(ActivityGameApp.objects.order_by('sort_order', 'id'))
                idx = next((i for i, a in enumerate(apps) if a.pk == app_id), None)
                if idx is not None:
                    swap_idx = idx - 1 if action == 'move_up' else idx + 1
                    if 0 <= swap_idx < len(apps):
                        apps[idx], apps[swap_idx] = apps[swap_idx], apps[idx]
                    for pos, a in enumerate(apps, start=1):
                        a.sort_order = pos * 10
                    ActivityGameApp.objects.bulk_update(apps, ['sort_order'])
                    invalidate_activity_badge_cache(get_current_year())
            elif action == 'duplicate' and app_id:
                src = get_object_or_404(ActivityGameApp, pk=app_id)
                base_slug = f'{src.slug}-copy'[:50]
                slug = base_slug
                suffix = 2
                while ActivityGameApp.objects.filter(slug=slug).exists():
                    slug = f'{base_slug[:45]}-{suffix}'
                    suffix += 1
                copy_app = save_activity_game_app(None, {
                    'title': f'{src.title} (สำเนา)',
                    'slug': slug,
                    'icon': src.icon,
                    'color_class': src.color_class,
                    'description': src.description,
                    'rules_html': src.rules_html,
                    'builtin_key': '',
                    'engine_mode': ActivityGameApp.ENGINE_CUSTOM,
                    'supports_groups': src.supports_groups,
                    'lock_latecomers': src.lock_latecomers,
                    'enable_chat': src.enable_chat,
                    'staff_code': src.staff_code,
                    'student_code': src.student_code,
                    'sdk_version': src.sdk_version,
                    'sort_order': src.sort_order + 5,
                    'is_enabled': True,
                }, user=request.user)
                log_action(request.user, 'save_activity_game_app', target=copy_app, request=request)
                messages.success(request, f'ทำสำเนา "{copy_app.title}" (โหมด Custom SDK) เรียบร้อยแล้ว')
                return redirect('activities:staff_game_settings_edit', app_id=copy_app.pk)
            elif action == 'delete' and app_id:
                app_obj = get_object_or_404(ActivityGameApp, pk=app_id)
                title = app_obj.title
                delete_activity_game_app(app_obj)
                log_action(request.user, 'delete_activity_game_app', old_value={'title': title}, request=request)
                messages.success(request, f'ลบเกม "{title}" ออกจากระบบตั้งค่าแล้ว')
            elif action == 'restore_builtins':
                restored = ensure_default_activity_games()
                invalidate_activity_badge_cache(get_current_year())
                if restored:
                    messages.success(request, f'คืนค่าเกมเริ่มต้นเรียบร้อย {restored} เกม')
                else:
                    messages.info(request, f'เกมเริ่มต้นทั้ง {len(BUILTIN_GAME_SEEDS)} เกมมีอยู่ครบแล้ว')
            elif action == 'import_json':
                raw = (request.POST.get('json_text') or '').strip()
                if not raw and request.FILES.get('json_file'):
                    up = request.FILES['json_file']
                    if up.size > MAX_DSGAME_IMPORT_BYTES:
                        raise ActivityError('ไฟล์ใหญ่เกินกำหนด (สูงสุด 1 MB)')
                    try:
                        raw = up.read().decode('utf-8-sig')
                    except UnicodeDecodeError:
                        raise ActivityError('ไฟล์ต้องเข้ารหัสเป็น UTF-8')
                if len(raw) > MAX_DSGAME_IMPORT_BYTES:
                    raise ActivityError('ข้อมูล JSON ใหญ่เกินกำหนด (สูงสุด 1 MB)')
                if not raw:
                    raise ActivityError('กรุณาวาง JSON หรือเลือกไฟล์ .dsgame.json ก่อนนำเข้า')
                try:
                    payload = json.loads(raw)
                except ValueError:
                    raise ActivityError('รูปแบบไฟล์ JSON ไม่ถูกต้อง')
                if not isinstance(payload, dict):
                    raise ActivityError('ข้อมูล JSON ต้องเป็น Object')
                payload.setdefault('engine_mode', ActivityGameApp.ENGINE_CUSTOM)
                if payload.get('builtin_key') not in BUILTIN_ROUTES:
                    payload['builtin_key'] = ''
                    payload['engine_mode'] = ActivityGameApp.ENGINE_CUSTOM
                imported = save_activity_game_app(None, payload, user=request.user)
                log_action(request.user, 'save_activity_game_app', target=imported, request=request)
                messages.success(request, f'นำเข้าเกม "{imported.title}" เรียบร้อยแล้ว')
        except ActivityError as e:
            messages.error(request, str(e))
        return redirect('activities:staff_game_settings')

    apps = list(ActivityGameApp.objects.order_by('sort_order', 'id'))
    missing_builtins = len([
        item for item in BUILTIN_GAME_SEEDS
        if not any(a.slug == item['slug'] for a in apps)
    ])
    return render(request, 'activities/staff_game_settings.html', {
        'apps': apps,
        'missing_builtins': missing_builtins,
        'ai_prompt_text': DSGAME_AI_PROMPT_TEMPLATE,
        'builtin_routes': BUILTIN_ROUTES,
        'is_admin_viewer': is_admin,
    })


@staff_perm_required('staff_can_activities')
def staff_game_settings_edit(request, app_id=None):
    if not request.user.is_admin_role:
        raise PermissionDenied('เฉพาะผู้ดูแลระบบเท่านั้นที่สามารถแก้ไขโค้ดเกมได้')
    app_obj = get_object_or_404(ActivityGameApp, pk=app_id) if app_id else None

    if request.method == 'POST':
        if request.POST.get('reset_builtin_code') == '1' and app_obj and app_obj.builtin_key:
            seed = next((s for s in BUILTIN_GAME_SEEDS if s['builtin_key'] == app_obj.builtin_key), None)
            if seed:
                app_obj.staff_code = seed['staff_code']
                app_obj.student_code = seed['student_code']
                app_obj.rules_html = sanitize_rules_html(seed['rules_html'])
                app_obj.save(update_fields=['staff_code', 'student_code', 'rules_html', 'updated_at'])
                invalidate_activity_badge_cache(get_current_year())
                messages.success(request, f'รีเซ็ตโค้ดต้นฉบับของ "{app_obj.title}" เรียบร้อยแล้ว')
                return redirect('activities:staff_game_settings_edit', app_id=app_obj.pk)

        try:
            data = {
                'title': request.POST.get('title'),
                'slug': request.POST.get('slug'),
                'icon': request.POST.get('icon'),
                'color_class': request.POST.get('color_class'),
                'description': request.POST.get('description'),
                'rules_html': request.POST.get('rules_html'),
                'builtin_key': request.POST.get('builtin_key') or (app_obj.builtin_key if app_obj else ''),
                'engine_mode': request.POST.get('engine_mode') or ActivityGameApp.ENGINE_CUSTOM,
                'supports_groups': bool(request.POST.get('supports_groups')),
                'lock_latecomers': bool(request.POST.get('lock_latecomers')),
                'enable_chat': bool(request.POST.get('enable_chat')),
                'staff_code': request.POST.get('staff_code'),
                'student_code': request.POST.get('student_code'),
                'sort_order': request.POST.get('sort_order') or 100,
                'is_enabled': bool(request.POST.get('is_enabled')),
            }
            saved = save_activity_game_app(app_obj, data, user=request.user)
            log_action(request.user, 'save_activity_game_app', target=saved, request=request)
            messages.success(request, f'บันทึกเกม "{saved.title}" เรียบร้อยแล้ว')
            if request.POST.get('stay_here') == '1':
                return redirect('activities:staff_game_settings_edit', app_id=saved.pk)
            return redirect('activities:staff_game_settings')
        except ActivityError as e:
            messages.error(request, str(e))

    return render(request, 'activities/staff_game_settings_edit.html', {
        'app_obj': app_obj,
        'icon_choices': STUDIO_ICON_CHOICES,
        'color_choices': STUDIO_COLOR_CHOICES,
        'starter_template': STARTER_SDK_TEMPLATE,
        'ai_prompt_text': DSGAME_AI_PROMPT_TEMPLATE,
        'has_builtin': bool(app_obj and app_obj.builtin_key in BUILTIN_ROUTES),
    })


@staff_perm_required('staff_can_activities')
def staff_game_settings_export(request, app_id):
    if not request.user.is_admin_role:
        raise PermissionDenied('เฉพาะผู้ดูแลระบบเท่านั้นที่สามารถ Export โค้ดเกมได้')
    app_obj = get_object_or_404(ActivityGameApp, pk=app_id)
    payload = {
        'title': app_obj.title,
        'slug': app_obj.slug,
        'icon': app_obj.icon,
        'color_class': app_obj.color_class,
        'description': app_obj.description,
        'rules_html': app_obj.rules_html,
        'supports_groups': app_obj.supports_groups,
        'lock_latecomers': app_obj.lock_latecomers,
        'enable_chat': app_obj.enable_chat,
        'staff_code': app_obj.staff_code,
        'student_code': app_obj.student_code,
        'sdk_version': app_obj.sdk_version,
        'sort_order': app_obj.sort_order,
        'is_enabled': app_obj.is_enabled,
    }
    resp = JsonResponse(payload, json_dumps_params={'ensure_ascii': False, 'indent': 2})
    resp['Content-Disposition'] = f'attachment; filename="{app_obj.slug}.dsgame.json"'
    return resp


@staff_perm_required('staff_can_activities')
def staff_custom_game(request, slug):
    app_obj = get_object_or_404(ActivityGameApp, slug=slug)
    if app_obj.engine_mode == ActivityGameApp.ENGINE_BUILTIN and app_obj.builtin_key in BUILTIN_ROUTES:
        return redirect(BUILTIN_ROUTES[app_obj.builtin_key][0])

    year, current_year, academic_year_choices = _resolve_staff_activity_year(request)
    if request.method == 'POST':
        action = request.POST.get('action') or 'create'
        if action == 'create':
            try:
                mode = request.POST.get('mode') or CustomGameSession.MODE_SOLO
                gs_id = _safe_int(request.POST.get('group_session_id'))
                gs = ActivityGroupSession.objects.filter(pk=gs_id, academic_year=current_year).first() if gs_id else None
                sess = create_custom_game_session(
                    app_obj,
                    title=request.POST.get('title'),
                    mode=mode,
                    group_session=gs,
                    created_by=request.user,
                    year=current_year,
                )
                log_action(request.user, 'create_custom_game_session', target=sess, request=request)
                messages.success(request, f'สร้างรอบเกม "{sess.title}" เรียบร้อยแล้ว')
                return redirect(f"{reverse('activities:staff_custom_game', args=[app_obj.slug])}?session={sess.pk}")
            except ActivityError as e:
                messages.error(request, str(e))

    sessions = list(CustomGameSession.objects.filter(app=app_obj, academic_year=year))
    selected_id = _safe_int(request.GET.get('session'))
    active_session = next((s for s in sessions if s.pk == selected_id), None) if selected_id else None
    if active_session is None and sessions:
        active_session = sessions[0]

    group_sessions = _get_staff_group_sessions_with_counts(year)
    preselected_gs_id = _safe_int(request.GET.get('group_session'))
    if active_session:
        active_session = enforce_custom_game_countdown(active_session)
    initial_state = serialize_custom_game_state(active_session, is_teacher=True) if active_session else None

    return render(request, 'activities/staff_custom_game.html', {
        'academic_year': year,
        'current_academic_year': current_year,
        'academic_year_choices': academic_year_choices,
        'is_browsing_past_year': year != current_year,
        'app_obj': app_obj,
        'rules_html_safe': sanitize_rules_html(app_obj.rules_html),
        'sessions': sessions,
        'active_session': active_session,
        'group_sessions': group_sessions,
        'preselected_group_session_id': preselected_gs_id,
        'initial_state': initial_state,
        'staff_code': app_obj.staff_code or '',
    })


@current_student_required
def student_custom_game(request, slug):
    app_obj = get_object_or_404(ActivityGameApp, slug=slug, is_enabled=True)
    if app_obj.engine_mode == ActivityGameApp.ENGINE_BUILTIN and app_obj.builtin_key in BUILTIN_ROUTES:
        return redirect(BUILTIN_ROUTES[app_obj.builtin_key][1])

    year = get_current_year()
    sessions = list(CustomGameSession.objects.filter(app=app_obj, academic_year=year))
    selected_id = _safe_int(request.GET.get('session'))
    active_session = next((s for s in sessions if s.pk == selected_id), None) if selected_id else None
    if active_session is None and sessions:
        active_session = next(
            (s for s in sessions if s.status == CustomGameSession.STATUS_PLAYING),
            sessions[0],
        )

    if active_session:
        active_session = enforce_custom_game_countdown(active_session)
    initial_state = (
        serialize_custom_game_state(active_session, viewer_user=request.user, is_teacher=False)
        if active_session else None
    )
    return render(request, 'activities/student_custom_game.html', {
        'academic_year': year,
        'app_obj': app_obj,
        'rules_html_safe': sanitize_rules_html(app_obj.rules_html),
        'sessions': sessions,
        'active_session': active_session,
        'initial_state': initial_state,
        'student_code': app_obj.student_code or '',
    })


@require_GET
def api_custom_game_state(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    denied = _check_teacher_or_current_student_api(request, year=session.academic_year)
    if denied:
        return denied
    is_teacher = _is_teacher_user(request.user)
    if not is_teacher and not session.app.is_enabled:
        return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
    session = enforce_custom_game_countdown(session)
    client_rev = _safe_int(request.GET.get('rev'))
    if client_rev is not None and client_rev == session.revision:
        return JsonResponse({'ok': True, 'unchanged': True, 'revision': session.revision})
    return JsonResponse(serialize_custom_game_state(session, viewer_user=request.user, is_teacher=is_teacher))


@require_POST
@current_student_required
def api_custom_game_submit(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    if not session.app.is_enabled:
        return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
    data = _parse_payload(request)
    try:
        payload = data.get('payload') if 'payload' in data else data
        rnd = _safe_int(data.get('round'))
        submit_custom_game_answer(session, request.user, payload, round_number=rnd)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    session.refresh_from_db()
    return JsonResponse(serialize_custom_game_state(session, viewer_user=request.user, is_teacher=False))


@require_POST
@current_student_required
def api_custom_game_action(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    if not session.app.is_enabled:
        return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
    data = _parse_payload(request)
    try:
        action_type = data.get('actionType') if 'actionType' in data else data.get('action_type')
        payload = data.get('payload') if 'payload' in data else {}
        rnd = _safe_int(data.get('round'))
        send_custom_game_action(session, request.user, action_type=action_type or 'action', payload=payload, round_number=rnd)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    session.refresh_from_db()
    return JsonResponse(serialize_custom_game_state(session, viewer_user=request.user, is_teacher=False))


@require_POST
@current_student_required
def api_custom_game_chat(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    if not session.app.is_enabled:
        return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
    data = _parse_payload(request)
    try:
        send_custom_game_chat(session, request.user, data.get('message'))
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    session.refresh_from_db()
    return JsonResponse(serialize_custom_game_state(session, viewer_user=request.user, is_teacher=False))


@require_POST
@current_student_required
def api_custom_game_action(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    if not session.app.is_enabled:
        return JsonResponse({'ok': False, 'error': 'เกมนี้ปิดให้บริการชั่วคราว'}, status=403)
    data = _parse_payload(request)
    try:
        action_type = data.get('actionType') if 'actionType' in data else data.get('action_type')
        payload = data.get('payload') if 'payload' in data else {}
        rnd = _safe_int(data.get('round'))
        send_custom_game_action(session, request.user, action_type=action_type or 'action', payload=payload, round_number=rnd)
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)
    session.refresh_from_db()
    return JsonResponse(serialize_custom_game_state(session, viewer_user=request.user, is_teacher=False))


@require_POST
@staff_perm_required('staff_can_activities')
def api_custom_game_staff_action(request, session_id):
    session = get_object_or_404(CustomGameSession.objects.select_related('app'), pk=session_id)
    data = _parse_payload(request)
    action = data.get('action')
    try:
        if action == 'start_session':
            start_custom_game_session(session)
        elif action == 'set_state':
            rl = data.get('roundLocked') if 'roundLocked' in data else data.get('round_locked')
            update_custom_game_state(
                session,
                public_state=data.get('publicState') if 'publicState' in data else data.get('public_state'),
                secret_state=data.get('secretState') if 'secretState' in data else data.get('staff_private_state'),
                current_round=data.get('currentRound') if 'currentRound' in data else data.get('current_round'),
                status=data.get('status'),
                round_locked=rl,
            )
        elif action == 'set_player_state':
            uid = data.get('userId') if 'userId' in data else data.get('user_id')
            pstate = data.get('privateState') if 'privateState' in data else data.get('state')
            set_custom_game_player_states(session, {uid: pstate})
        elif action == 'set_players_state':
            states_map = data.get('states') if 'states' in data else {}
            set_custom_game_player_states(session, states_map, replace=bool(data.get('replace')))
        elif action == 'get_submissions':
            subs = get_custom_game_submissions(session, _safe_int(data.get('round')))
            return JsonResponse({'ok': True, 'submissions': subs, 'revision': session.revision})
        elif action == 'clear_submissions':
            clear_custom_game_submissions(session, _safe_int(data.get('round')))
        elif action == 'get_actions':
            since_raw = data.get('sinceId') if 'sinceId' in data else data.get('since_id')
            acts = get_custom_game_actions(session, _safe_int(data.get('round')), since_id=_safe_int(since_raw))
            return JsonResponse({'ok': True, 'actions': acts, 'revision': session.revision})
        elif action == 'clear_actions':
            clear_custom_game_actions(session, _safe_int(data.get('round')))
        elif action == 'add_scores':
            updates = data.get('updates') if 'updates' in data else (data.get('scores') if 'scores' in data else data.get('deltas'))
            add_custom_game_scores(session, updates or {})
        elif action == 'reset_scores':
            reset_custom_game_scores(session)
        elif action == 'start_countdown':
            start_custom_game_countdown(session, _safe_int(data.get('seconds'), 30))
        elif action == 'cancel_countdown':
            cancel_custom_game_countdown(session)
        elif action == 'clear_chat':
            clear_custom_game_chat(session, _safe_int(data.get('group_id')))
        elif action == 'finish_session':
            update_custom_game_state(session, status=CustomGameSession.STATUS_FINISHED)
        elif action == 'delete_session':
            yr = session.academic_year
            slug = session.app.slug
            title = session.title
            session.delete()
            invalidate_activity_badge_cache(yr)
            log_action(request.user, 'delete_custom_game_session', old_value={'title': title}, request=request)
            return JsonResponse({
                'ok': True,
                'deleted': True,
                'redirect': reverse('activities:staff_custom_game', args=[slug]),
            })
        else:
            raise ActivityError('คำสั่งไม่ถูกต้อง')
    except ActivityError as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=400)

    session.refresh_from_db()
    return JsonResponse(serialize_custom_game_state(session, is_teacher=True))
