from django.conf import settings
from django.core.cache import cache

from .models import (
    DEFAULT_ACADEMIC_YEARS, LevelChangeRequest, MAX_ACADEMIC_YEAR, MIN_ACADEMIC_YEAR,
    RightsRound, SchoolChangeRequest, SiteAnnouncement, SystemSetting, UseRecord, User,
)
from .roster import is_current_cohort_user


def member_event_menus_hidden(user, cur_year, used_map=None):
    """ซ่อนเมนู ที่นั่งสอบ/กิจกรรม/รายการอาหาร/ตารางอบรม/ข้อกำหนดค่าย 1/แสดงรายชื่อผู้ใช้สิทธิ์ ของนักเรียน เมื่อ
    - ปีการศึกษาที่อบรมหรือใช้สิทธิ์ของนักเรียนได้เปิดแสดงเกียรติบัตรแล้ว หรือ
    - ปีการศึกษานั้นผ่านไปแล้ว (น้อยกว่าปีการศึกษาปัจจุบัน)
    ปีที่ใช้พิจารณา = ปีปัจจุบัน หากนักเรียนอบรม/ใช้สิทธิ์ในปีนั้น มิฉะนั้นใช้ปีล่าสุดที่นักเรียนเกี่ยวข้อง
    """
    from food.models import CertificateYearStatus
    years = set()
    for y in (used_map or {}).keys():
        years.add(int(y))
    base_y = getattr(user, 'base_academic_year', None)
    if base_y:
        years.add(int(base_y))
    if not years:
        return False
    cur_year = int(cur_year)
    rel_year = cur_year if cur_year in years else max(years)
    if rel_year < cur_year:
        return True
    return CertificateYearStatus.is_year_published(rel_year)


def is_member_event_menus_hidden(request_or_user, cur_year=None, used_map=None):
    """ตรวจสอบว่าต้องปิดเมนู/หน้ากิจกรรม-อาหาร-ที่นั่งสอบ-ตารางอบรม-ข้อกำหนดค่าย 1-รายชื่อผู้ใช้สิทธิ์ ของนักเรียนหรือไม่
    รองรับการส่ง request เพื่อแคชผลลัพธ์ต่อ request ลด SQL query ซ้ำ
    """
    req = request_or_user if hasattr(request_or_user, 'META') else None
    user = req.user if req is not None else request_or_user
    if not user or not getattr(user, 'is_authenticated', False) or getattr(user, 'role', '') != User.ROLE_MEMBER:
        return False
    if req is not None and cur_year is None and used_map is None and hasattr(req, '_member_hide_event_menus'):
        return bool(req._member_hide_event_menus)
    if cur_year is None:
        setting = (getattr(req, '_site_setting', None) if req is not None else None) or SystemSetting.get()
        cur_year = int(setting.current_academic_year)
    if used_map is None:
        if req is not None and hasattr(req, '_site_used_map'):
            used_map = req._site_used_map
        else:
            used_map = {
                int(y): lvl
                for y, lvl in UseRecord.objects.filter(user=user, is_used=True).values_list('academic_year', 'camp_level')
            }
            if req is not None:
                req._site_used_map = used_map
    hidden = member_event_menus_hidden(user, cur_year, used_map)
    if req is not None:
        req._member_hide_event_menus = hidden
    return hidden


def _add_valid_years(target_set, values):
    for raw in values:
        if raw is None:
            continue
        try:
            y = int(raw)
        except (TypeError, ValueError):
            continue
        if MIN_ACADEMIC_YEAR <= y <= MAX_ACADEMIC_YEAR:
            target_set.add(y)


def get_academic_year_choices(cur_year=2569, setting=None):
    """รวบรวมปีการศึกษาที่เปิดใช้งานในระบบ (เริ่ม 2566) และปีที่มีข้อมูลจริงในระบบ พร้อมปีปัจจุบัน"""
    cache_key = 'dscomposn:academic_year_choices'
    cached = cache.get(cache_key)
    if cached is not None:
        years = set(cached)
        _add_valid_years(years, [cur_year])
        if setting is not None:
            try:
                _add_valid_years(years, setting.get_academic_years())
            except Exception:
                pass
        return sorted(years, reverse=True)

    years = set(DEFAULT_ACADEMIC_YEARS)
    try:
        setting_obj = setting if setting is not None else SystemSetting.get()
        if setting_obj is not None:
            _add_valid_years(years, setting_obj.get_academic_years())
    except Exception:
        pass
    _add_valid_years(years, [cur_year])
    try:
        from .models import ArchiveRecord
        from activities.models import (
            ActivityGroupSession,
            CustomGameSession,
            FruitBasketGame,
            MasterLogicGame,
            PositionXGame,
            TrophyLineGame,
        )
        from food.models import CampSurvey, CertificateRecipient, ExamSeatingPlan, FoodOrder, ScoreCategory, TrainingDate
        for model_cls in (
            User, UseRecord, RightsRound, ArchiveRecord,
            TrainingDate, ScoreCategory, CampSurvey, FoodOrder, CertificateRecipient, ExamSeatingPlan,
            ActivityGroupSession, MasterLogicGame, PositionXGame, TrophyLineGame, FruitBasketGame, CustomGameSession,
        ):
            _add_valid_years(
                years,
                model_cls.objects.exclude(academic_year__isnull=True).values_list('academic_year', flat=True).distinct(),
            )
    except Exception:
        pass
    result = sorted(years, reverse=True)
    cache.set(cache_key, result, 120)
    return list(result)


def site_context(request):
    from django.utils import timezone
    ctx = {
        'AUTO_LOGOUT_SECONDS': settings.AUTO_LOGOUT_SECONDS,
        'AUTO_LOGOUT_MINUTES': max(0, int(settings.AUTO_LOGOUT_SECONDS // 60)),
        'is_view_as': bool(getattr(request, 'is_view_as', False)),
        'view_as_token': getattr(request, 'view_as_token', ''),
        'view_as_impersonator': getattr(request, 'impersonator', None),
        'pending_food_orders': [],
        'pending_food_orders_count': 0,
        'pending_surveys': [],
        'pending_surveys_count': 0,
        'member_training_years': [],
        'member_open_exam_seats_count': 0,
        'is_current_activity_member': False,
        'active_activities_count': 0,
        'activity_menu_games': [],
        'academic_year_choices': [],
        'show_camp2_confirm_menu': False,
        'camp2_confirm_candidate': None,
        'camp2_confirm_needs_action': False,
        'member_has_camp2': False,
        'member_hide_event_menus': False,
        'hide_nav_for_first_login': False,
        'camp1_rules_popup': None,
    }
    user = getattr(request, 'user', None)
    setting = None
    try:
        setting = SystemSetting.get()
        request._site_setting = setting
        ctx['site_setting'] = setting
        mins = max(0, int(getattr(setting, 'auto_logout_minutes', 15)))
        ctx['AUTO_LOGOUT_MINUTES'] = mins
        ctx['AUTO_LOGOUT_SECONDS'] = mins * 60
        if user is not None and user.is_authenticated and user.role in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF):
            ctx['academic_year_choices'] = get_academic_year_choices(setting.current_academic_year, setting=setting)
    except Exception:  # ตารางยังไม่ถูกสร้าง (ก่อน migrate)
        ctx['site_setting'] = None
        if user is not None and user.is_authenticated and user.role in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF):
            ctx['academic_year_choices'] = sorted(DEFAULT_ACADEMIC_YEARS, reverse=True)
    if user is not None and user.is_authenticated:
        if user.role in (User.ROLE_ADMIN, User.ROLE_STAFF):
            try:
                from activities.services_customgame import get_enabled_menu_games
                ctx['activity_menu_games'] = get_enabled_menu_games()
            except Exception:
                ctx['activity_menu_games'] = []
        if user.is_admin_role:
            try:
                ctx['pending_school_requests'] = (
                    SchoolChangeRequest.objects.filter(status=SchoolChangeRequest.STATUS_PENDING).count()
                    + LevelChangeRequest.objects.filter(status=LevelChangeRequest.STATUS_PENDING).count()
                )
            except Exception:
                ctx['pending_school_requests'] = 0
        elif user.role == User.ROLE_MEMBER:
            ctx['hide_nav_for_first_login'] = bool(
                not getattr(request, 'is_view_as', False)
                and (user.is_first_login or not user.has_usable_password())
            )
            used_map = {}
            if setting:
                base_y = user.base_academic_year
                ctx['is_current_member'] = bool(base_y and int(base_y) >= int(setting.current_academic_year))
            try:
                cohort_y = user.base_academic_year
                used_map = {
                    int(r.academic_year): r.camp_level
                    for r in UseRecord.objects.filter(user=user, is_used=True).only('academic_year', 'camp_level')
                }
                request._site_used_map = used_map
                yr_set = set(used_map.keys())
                if cohort_y:
                    yr_set.add(int(cohort_y))
                ctx['member_training_years'] = [
                    {
                        'year': y,
                        'is_training_year': bool(cohort_y and int(y) == int(cohort_y)),
                        'camp_level': 1 if (cohort_y and int(y) == int(cohort_y)) else used_map.get(y, 1),
                    }
                    for y in sorted(yr_set, reverse=True)
                ]
            except Exception:
                ctx['member_training_years'] = []
            try:
                from food.views_camp2 import get_active_camp2_candidate_for_user
                c2_cand, _c2_wf = get_active_camp2_candidate_for_user(user)
                if c2_cand is not None:
                    ctx['show_camp2_confirm_menu'] = True
                    ctx['camp2_confirm_candidate'] = c2_cand
                    ctx['camp2_confirm_needs_action'] = (c2_cand.status == 'pending')
            except Exception:
                pass
            member_has_camp2 = bool(user.camp2_code)
            ctx['member_has_camp2'] = member_has_camp2
            cur_year = int(setting.current_academic_year) if setting else None
            is_rights_cur = bool(cur_year is not None and cur_year in used_map)
            request._site_is_rights_cur = (cur_year, is_rights_cur)
            hide_menus = False
            if cur_year is not None:
                try:
                    hide_menus = member_event_menus_hidden(user, cur_year, used_map)
                except Exception:
                    hide_menus = False
            request._member_hide_event_menus = hide_menus
            ctx['member_hide_event_menus'] = hide_menus
            if cur_year is not None and user.is_active and not is_rights_cur and not member_has_camp2 and not hide_menus:
                is_cur_stu = is_current_cohort_user(
                    user, cur_year, require_active=True, exclude_rights=True, is_rights_user=is_rights_cur,
                )
                ctx['is_current_activity_member'] = is_cur_stu
                if is_cur_stu:
                    try:
                        from activities.services_customgame import get_enabled_menu_games
                        ctx['activity_menu_games'] = get_enabled_menu_games()
                    except Exception:
                        ctx['activity_menu_games'] = []
                    try:
                        act_cnt = cache.get(f'dscomposn:active_activities_count:{cur_year}')
                        if act_cnt is None:
                            from activities.models import (
                                ActivityGameApp, ActivityGroupSession, CustomGameSession, FruitBasketGame,
                                MasterLogicGame, PositionXGame, TrophyLineGame,
                            )
                            disabled_builtins = set(
                                ActivityGameApp.objects.filter(
                                    engine_mode=ActivityGameApp.ENGINE_BUILTIN, is_enabled=False,
                                ).values_list('builtin_key', flat=True)
                            )
                            act_cnt = (
                                ActivityGroupSession.objects.filter(
                                    academic_year=cur_year, status=ActivityGroupSession.STATUS_OPEN,
                                ).count()
                                + (0 if 'masterlogic' in disabled_builtins else MasterLogicGame.objects.filter(
                                    academic_year=cur_year,
                                    status__in=(MasterLogicGame.STATUS_WAITING, MasterLogicGame.STATUS_PLAYING),
                                ).count())
                                + (0 if 'positionx' in disabled_builtins else PositionXGame.objects.filter(
                                    academic_year=cur_year,
                                    status__in=(PositionXGame.STATUS_WAITING, PositionXGame.STATUS_PLAYING),
                                ).count())
                                + (0 if 'trophyline' in disabled_builtins else TrophyLineGame.objects.filter(
                                    academic_year=cur_year,
                                    status__in=(
                                        TrophyLineGame.STATUS_WAITING,
                                        TrophyLineGame.STATUS_ROUND_OPEN,
                                        TrophyLineGame.STATUS_ROUND_CLOSED,
                                    ),
                                ).count())
                                + (0 if 'fruitbasket' in disabled_builtins else FruitBasketGame.objects.filter(
                                    academic_year=cur_year,
                                    status__in=(
                                        FruitBasketGame.STATUS_WAITING,
                                        FruitBasketGame.STATUS_ROUND_OPEN,
                                        FruitBasketGame.STATUS_ROUND_CLOSED,
                                    ),
                                ).count())
                                + CustomGameSession.objects.filter(
                                    academic_year=cur_year,
                                    app__is_enabled=True,
                                    status__in=(CustomGameSession.STATUS_WAITING, CustomGameSession.STATUS_PLAYING),
                                ).count()
                            )
                            cache.set(f'dscomposn:active_activities_count:{cur_year}', act_cnt, 10)
                        ctx['active_activities_count'] = act_cnt
                    except Exception:
                        ctx['active_activities_count'] = 0
            if setting and setting.food_system_open and not member_has_camp2 and not hide_menus:
                try:
                    from food.models import FoodOrder, FoodSelection
                    today = timezone.localdate()
                    today_iso = today.isoformat()
                    cached_fo = cache.get('dscomposn:open_food_orders')
                    if cached_fo is not None and cached_fo[0] == cur_year and cached_fo[1] == today_iso:
                        open_orders = cached_fo[2]
                    else:
                        open_orders = list(
                            FoodOrder.objects.filter(
                                academic_year=cur_year,
                                edit_toggle_open=True,
                                food_date__gte=today,
                            ).order_by('food_date', 'id')
                        )
                        cache.set('dscomposn:open_food_orders', (cur_year, today_iso, open_orders), 30)
                    if open_orders:
                        visible = [o for o in open_orders if o.is_visible_to(user, year=cur_year, is_rights_user=is_rights_cur)]
                        if visible:
                            chosen_ids = set(
                                FoodSelection.objects.filter(user=user, food_order__in=visible)
                                .values_list('food_order_id', flat=True)
                            )
                            pending = [o for o in visible if o.pk not in chosen_ids]
                            ctx['pending_food_orders'] = pending
                            ctx['pending_food_orders_count'] = len(pending)
                except Exception:
                    pass
            if setting:
                try:
                    from food.models import CampSurvey, CampSurveyAnswer
                    cached_sv = cache.get('dscomposn:open_surveys')
                    if cached_sv is not None and cached_sv[0] == cur_year:
                        open_surveys = cached_sv[1]
                    else:
                        open_surveys = list(CampSurvey.objects.filter(academic_year=cur_year, is_open=True))
                        cache.set('dscomposn:open_surveys', (cur_year, open_surveys), 30)
                    if open_surveys:
                        visible_surveys = [
                            s for s in open_surveys
                            if s.is_visible_to(user, year=cur_year, is_rights_user=is_rights_cur)
                        ]
                        if visible_surveys:
                            answered_ids = set(
                                CampSurveyAnswer.objects.filter(user=user, survey__in=visible_surveys)
                                .values_list('survey_id', flat=True)
                            )
                            pending_sv = [s for s in visible_surveys if s.pk not in answered_ids]
                            ctx['pending_surveys'] = pending_sv
                            ctx['pending_surveys_count'] = len(pending_sv)
                except Exception:
                    pass
            if not member_has_camp2 and not hide_menus:
                try:
                    from food.models import ExamSeatAssignment, ExamSeatingPlan
                    has_open_plans = cache.get('dscomposn:has_open_exam_plans')
                    if has_open_plans is None:
                        has_open_plans = ExamSeatingPlan.objects.filter(
                            is_open=True, plan_rooms__is_open=True, plan_rooms__room__is_active=True,
                        ).exists()
                        cache.set('dscomposn:has_open_exam_plans', has_open_plans, 30)
                    if has_open_plans:
                        ctx['member_open_exam_seats_count'] = ExamSeatAssignment.objects.filter(
                            user=user,
                            status=ExamSeatAssignment.STATUS_ASSIGNED,
                            plan__is_open=True,
                            plan_room__is_open=True,
                            plan_room__room__is_active=True,
                            seat__is_active=True,
                        ).count()
                    else:
                        ctx['member_open_exam_seats_count'] = 0
                except Exception:
                    ctx['member_open_exam_seats_count'] = 0
            try:
                sess = getattr(request, 'session', None)
                rm = getattr(request, 'resolver_match', None)
                if (
                    not member_has_camp2
                    and not hide_menus
                    and sess is not None
                    and sess.get('show_camp1_rules_popup')
                    and (not rm or rm.url_name != 'change_password')
                ):
                    ann = SiteAnnouncement.get_by_key(SiteAnnouncement.KEY_CAMP1_RULES)
                    if ann.is_active and ann.content_html.strip():
                        ctx['camp1_rules_popup'] = ann
            except Exception:
                ctx['camp1_rules_popup'] = None
    return ctx
