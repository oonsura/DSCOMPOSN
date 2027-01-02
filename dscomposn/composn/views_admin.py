"""
Views ฝั่ง Admin: จัดการผู้ใช้ / Import / คำนวณระดับชั้น / รอบใช้สิทธิ์ / คำขอโรงเรียน /
ตั้งค่าระบบ / Backup / Export / Audit Log / ถังขยะ (Soft Delete)
"""
import datetime as dt
import os
import re
import uuid

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import levels, rights, year_archive
from .audit import ACTION_LABELS, diff_snapshot, log_action, model_snapshot
from .context_processors import get_academic_year_choices
from .decorators import admin_required, camp2_manager_required, staff_perm_required
from .middleware import append_view_as_param, make_view_as_token
from .excel import (STUDENT_COLUMNS, STUDENT_COLUMNS_TH, USE_RECORD_HEADERS,
                    _make_placeholder_camp1_code, annual_summary_workbook, backup_use_records, build_workbook,
                    history_workbook, import_students, import_students_from_preview, list_backups,
                    parse_rights_pasted_text, preview_students, read_rights_codes, read_rights_codes_with_meta,
                    rights_template_workbook, safe_backup_path, students_template_workbook, students_workbook,
                    template_workbook, use_record_rows, use_records_queryset, workbook_response)
from .face_photo import FacePhotoError, process_and_validate_profile_photo
from .forms import (STAFF_PERM_FIELDS, USER_FIELDS, AdminSetPasswordForm, AdminUserCreateForm, ExcelUploadForm,
                    OpenRoundForm, SystemSettingForm, UserForm)
from .html_sanitize import sanitize_announcement_html
from .logo_utils import convert_existing_setting_logos_to_transparent, process_logo_upload
from .models import (ArchiveRecord, AuditLog, CAMP_CODE_REGEX, DASHBOARD_PRESETS,
                     DASHBOARD_SUMMARY_CHOICES, DASHBOARD_WIDGET_CHOICES, DASHBOARD_WIDGET_GROUPS,
                     DEFAULT_DASHBOARD_WIDGETS, LevelChangeRequest, MAX_ACADEMIC_YEAR, MIN_ACADEMIC_YEAR,
                     PROFILE_EDITABLE_CHOICES, RightsRound,
                     SchoolChangeRequest, SiteAnnouncement, SystemSetting, UseRecord, User,
                     purge_session_key)
from .roster import current_cohort_q, rights_user_ids_for_year
from .security import check_login_lockout, unlock_login
from .system_backup import (SystemBackupError, create_full_backup, get_system_health_stats,
                            is_sqlite_backup_supported, list_full_backups, prune_auto_backups,
                            repair_sqlite_and_clean_sessions, restore_full_backup, safe_full_backup_path)
from .utils import parse_dt_local as _parse_dt_local


def _is_camp2_only(request):
    return bool(getattr(request.user, 'is_camp2_staff_role', False))


def _lock_helpers():
    from food.models import (
        ScoreApproval, approved_years_set, camp2_code_year, user_approved_years, year_locked_message,
    )
    return ScoreApproval, approved_years_set, camp2_code_year, user_approved_years, year_locked_message


def _unlock_user_if_locked(user, by=None, request=None):
    """ปลดล็อกบัญชีอัตโนมัติหากกำลังถูกระงับชั่วคราว (429) จากการกรอกรหัสผิดเกินกำหนด"""
    code = (user.camp1_code or user.camp2_code or user.exam_code or '').strip()
    if code and check_login_lockout(code)['locked']:
        unlock_login('username', code, by=by, request=request)


def _paginate(request, qs, per_page=50):
    return Paginator(qs, per_page).get_page(request.GET.get('page'))


_SAFE_NEXT_NAMES = {
    'composn:admin_rounds', 'composn:admin_users', 'composn:admin_admins',
    'composn:admin_use_records', 'composn:admin_dashboard',
}


def _safe_redirect_next(request, fallback, **kwargs):
    nxt = (request.POST.get('next') or '').strip()
    if nxt:
        if nxt in _SAFE_NEXT_NAMES:
            return redirect(nxt)
        if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            return redirect(nxt)
    return redirect(fallback, **kwargs)


# =============================================================================
# Dashboard
# =============================================================================
def _handle_dashboard_post(request, setting, year_int, dash_url):
    """จัดการคำสั่ง POST ทั้งการปรับแต่งและปุ่มเปิด/ปิดระบบบนแดชบอร์ด"""
    from food.exam_seating_service import check_plan_ready_to_open
    from food.models import (
        CampSurvey, CertificateYearStatus, ExamSeatingPlan, FoodOrder,
        ScoreApproval, ScoreCategory, approve_year_scores, unapprove_year_scores,
    )
    _, _, _, _, year_locked_message = _lock_helpers()
    post_action = request.POST.get('action', '')

    if post_action == 'save_dashboard_config':
        widgets = request.POST.getlist('dashboard_widgets')
        selected_dash = request.POST.getlist('dashboard_summary_fields')
        setting.set_dashboard_widgets(widgets)
        setting.set_dashboard_summary_fields(selected_dash)
        setting.save(update_fields=['dashboard_widgets', 'dashboard_summary_fields', 'updated_at'])
        log_action(request.user, 'update_settings', target=setting, new_value={
            'dashboard_widgets': setting.get_dashboard_widgets(),
            'dashboard_summary_fields': setting.get_dashboard_summary_fields(),
        }, request=request)
        messages.success(request, 'บันทึกการปรับแต่งแดชบอร์ดเรียบร้อยแล้ว')
        return redirect(dash_url)

    if post_action == 'reset_dashboard_config':
        default_summary = ['is_muslim', 'food_allergy', 'chronic_disease', 'student_phone', 'parent_phone', 'email']
        setting.set_dashboard_widgets(DEFAULT_DASHBOARD_WIDGETS)
        setting.set_dashboard_summary_fields(default_summary)
        setting.save(update_fields=['dashboard_widgets', 'dashboard_summary_fields', 'updated_at'])
        log_action(request.user, 'update_settings', target=setting, new_value={'reset_dashboard': True}, request=request)
        messages.success(request, 'คืนค่าเริ่มต้นการแสดงผลแดชบอร์ดแล้ว')
        return redirect(dash_url)

    if post_action == 'dash_toggle_cert_publish':
        cert_status, _ = CertificateYearStatus.objects.get_or_create(academic_year=year_int)
        old_pub = cert_status.is_published
        cert_status.is_published = not old_pub
        cert_status.updated_by = request.user
        cert_status.save(update_fields=['is_published', 'updated_by', 'updated_at'])
        log_action(
            request.user, 'toggle_cert_publish', target=cert_status,
            old_value={'academic_year': year_int, 'is_published': old_pub},
            new_value={'academic_year': year_int, 'is_published': cert_status.is_published, 'from_dashboard': True},
            request=request,
        )
        if cert_status.is_published:
            messages.success(request, f'เปิดแสดงเกียรติบัตรให้นักเรียนประจำปีการศึกษา {year_int} เรียบร้อยแล้ว')
        else:
            messages.info(request, f'ปิดการแสดงเกียรติบัตรให้นักเรียนประจำปีการศึกษา {year_int} เรียบร้อยแล้ว')
        return redirect(dash_url)

    if post_action == 'dash_approve_scores':
        if ScoreApproval.is_year_approved(year_int):
            messages.info(request, f'ปีการศึกษา {year_int} อนุมัติประกาศผลแล้ว')
        else:
            appr, ranked = approve_year_scores(year_int, request.user)
            passed_n = sum(1 for r in ranked if r['passed'])
            log_action(
                request.user, 'update_settings', target=appr,
                new_value={'approve_scores': year_int, 'total': len(ranked), 'passed': passed_n, 'from_dashboard': True},
                request=request,
            )
            messages.success(
                request,
                f'อนุมัติประกาศผลคะแนนปีการศึกษา {year_int} แล้ว '
                f'(ทั้งหมด {len(ranked)} คน ผ่านการคัดเลือกเข้าค่าย 2 จำนวน {passed_n} คน)',
            )
        return redirect(dash_url)

    if post_action == 'dash_unapprove_scores':
        from food.services import FoodError
        if not ScoreApproval.is_year_approved(year_int):
            messages.info(request, f'ปีการศึกษา {year_int} ยังไม่ได้อนุมัติประกาศผล')
        else:
            confirm_password = request.POST.get('confirm_password') or ''
            if not confirm_password:
                messages.error(request, 'กรุณากรอกรหัสผ่านปัจจุบันของผู้ดูแลระบบเพื่อยืนยันการยกเลิกประกาศผล')
            elif not request.user.check_password(confirm_password):
                log_action(
                    request.user, 'update_settings', target_model='ScoreApproval',
                    new_value={'unapprove_scores_failed': year_int, 'reason': 'invalid_password', 'from_dashboard': True},
                    request=request,
                )
                messages.error(request, 'รหัสผ่านปัจจุบันของผู้ดูแลระบบไม่ถูกต้อง ไม่สามารถยกเลิกประกาศผลได้')
            else:
                try:
                    unapprove_year_scores(year_int)
                except FoodError as e:
                    messages.error(request, str(e))
                else:
                    log_action(
                        request.user, 'update_settings', target_model='ScoreApproval',
                        new_value={'unapprove_scores': year_int, 'password_verified': True, 'from_dashboard': True},
                        request=request,
                    )
                    messages.success(request, f'ยกเลิกการอนุมัติประกาศผลคะแนนปีการศึกษา {year_int} แล้ว (ปลดล็อกระบบเรียบร้อย)')
        return redirect(dash_url)

    if post_action == 'dash_toggle_exam_plan':
        plan = get_object_or_404(ExamSeatingPlan, pk=request.POST.get('plan_id'))
        if not plan.is_open:
            readiness = check_plan_ready_to_open(plan)
            if not readiness['is_ready']:
                messages.error(
                    request,
                    f'ไม่สามารถเปิดให้ผู้เข้าสอบดูที่นั่งสอบในวันนี้ได้ เนื่องจากยังจัดห้องไม่เรียบร้อย: {readiness["reason_text"]}',
                )
                return redirect(dash_url)
        plan.is_open = not plan.is_open
        plan.save(update_fields=['is_open', 'updated_at'])
        log_action(
            request.user, 'exam_plan_toggle', target=plan,
            new_value={'is_open': plan.is_open, 'from_dashboard': True}, request=request,
        )
        state_lbl = 'เปิดให้ผู้เข้าสอบดูที่นั่งสอบในวันดังกล่าวแล้ว' if plan.is_open else 'ปิดการแสดงที่นั่งสอบในวันดังกล่าวแล้ว'
        messages.success(request, state_lbl)
        return redirect(dash_url)

    if post_action == 'dash_toggle_food_system':
        setting.food_system_open = not setting.food_system_open
        setting.save(update_fields=['food_system_open', 'updated_at'])
        log_action(
            request.user, 'update_settings', target=setting,
            new_value={'food_system_open': setting.food_system_open, 'from_dashboard': True}, request=request,
        )
        messages.success(request, f'{"เปิด" if setting.food_system_open else "ปิด"}ระบบเลือกอาหารสำหรับสมาชิกแล้ว')
        return redirect(dash_url)

    if post_action == 'dash_toggle_food_order':
        order = get_object_or_404(FoodOrder, pk=request.POST.get('order_id'))
        order.edit_toggle_open = not order.edit_toggle_open
        order.save(update_fields=['edit_toggle_open', 'updated_at'])
        log_action(
            request.user, 'food_order', target=order,
            new_value={'action': 'toggle', 'open': order.edit_toggle_open, 'from_dashboard': True}, request=request,
        )
        messages.success(request, f'{"เปิด" if order.edit_toggle_open else "ปิด"}ให้เลือกรายการอาหาร "{order.restaurant_name}" แล้ว')
        return redirect(dash_url)

    if post_action == 'dash_toggle_survey':
        survey = get_object_or_404(CampSurvey, pk=request.POST.get('survey_id'))
        survey.is_open = not survey.is_open
        survey.save(update_fields=['is_open', 'updated_at'])
        log_action(
            request.user, 'update_settings', target=survey,
            new_value={'survey_id': survey.pk, 'is_open': survey.is_open, 'from_dashboard': True}, request=request,
        )
        messages.success(request, f'{"เปิด" if survey.is_open else "ปิด"}แบบสอบถาม "{survey.title}" แล้ว')
        return redirect(dash_url)

    if post_action == 'dash_toggle_rights_round':
        round_id = request.POST.get('round_id')
        camp_level = request.POST.get('camp_level')
        try:
            if round_id:
                rr = get_object_or_404(RightsRound, pk=round_id)
                if rr.is_open:
                    waived, _ = rights.close_round(rr, request.user, mark_waived=True, request=request)
                    messages.success(request, f'ปิดรอบใช้สิทธิ์ค่าย {rr.camp_level} ปี {rr.academic_year} แล้ว (สละสิทธิ์ {waived} คน)')
                else:
                    rights.reopen_round(rr, request.user, request=request)
                    messages.success(request, f'เปิดรอบใช้สิทธิ์ค่าย {rr.camp_level} ปี {rr.academic_year} ใหม่อีกครั้งแล้ว')
            elif camp_level in ('1', '2'):
                rr = rights.open_round(year_int, int(camp_level), request.user, title='', request=request)
                messages.success(request, f'เปิดรอบใช้สิทธิ์ค่าย {rr.camp_level} ปีการศึกษา {rr.academic_year} แล้ว')
        except rights.RightsError as e:
            messages.error(request, str(e))
        return redirect(dash_url)

    if post_action == 'dash_toggle_score_category':
        cat = get_object_or_404(ScoreCategory, pk=request.POST.get('cat_id'))
        field = (request.POST.get('field') or '').strip()
        if field in ('is_open', 'is_visible'):
            if ScoreApproval.is_year_approved(cat.academic_year):
                messages.error(request, year_locked_message(cat.academic_year))
            else:
                setattr(cat, field, not getattr(cat, field))
                cat.save(update_fields=[field])
                log_action(
                    request.user, 'update_settings', target=cat,
                    new_value={'category': cat.name, field: getattr(cat, field), 'from_dashboard': True},
                    request=request,
                )
                lbl = 'เปิดให้กรอกคะแนน' if field == 'is_open' else 'แสดงผลคะแนน'
                st = 'เปิด' if getattr(cat, field) else 'ปิด'
                messages.success(request, f'{st}{lbl}หมวด "{cat.name}" แล้ว')
        return redirect(dash_url)

    if post_action == 'dash_toggle_profile_edit_all':
        current_fields = setting.get_editable_fields()
        if current_fields:
            setting.set_editable_fields([])
            msg = 'ปิดการแก้ไขข้อมูลส่วนตัวสมาชิกทั้งหมดแล้ว'
        else:
            setting.set_editable_fields(['student_phone', 'parent_phone', 'email', 'chronic_disease', 'food_allergy', 'is_muslim'])
            msg = 'เปิดให้สมาชิกแก้ไขข้อมูลส่วนตัวพื้นฐานแล้ว'
        setting.save(update_fields=['editable_profile_fields', 'updated_at'])
        log_action(
            request.user, 'update_settings', target=setting,
            new_value={'editable_profile_fields': setting.get_editable_fields(), 'from_dashboard': True},
            request=request,
        )
        messages.success(request, msg)
        return redirect(dash_url)

    if post_action == 'dash_toggle_exam_login':
        setting.exam_login_open = not setting.exam_login_open
        setting.save(update_fields=['exam_login_open', 'updated_at'])
        log_action(
            request.user, 'update_settings', target=setting,
            new_value={'exam_login_open': setting.exam_login_open, 'from_dashboard': True},
            request=request,
        )
        messages.success(
            request,
            f'{"เปิด" if setting.exam_login_open else "ปิด"}แท็บเข้าสู่ระบบนักเรียนใหม่ (รหัสสอบ) แล้ว',
        )
        return redirect(dash_url)

    if post_action == 'dash_toggle_widget':
        w_key = (request.POST.get('widget_key') or '').strip()
        valid_labels = dict(DASHBOARD_WIDGET_CHOICES)
        if w_key in valid_labels:
            current = list(setting.get_dashboard_widgets())
            if w_key in current:
                current.remove(w_key)
                verb = 'ปิดซ่อนส่วน'
            else:
                current.append(w_key)
                verb = 'เปิดแสดงส่วน'
            setting.set_dashboard_widgets(current)
            setting.save(update_fields=['dashboard_widgets', 'updated_at'])
            log_action(
                request.user, 'update_settings', target=setting,
                new_value={'dashboard_toggle_widget': w_key, 'dashboard_widgets': setting.get_dashboard_widgets()},
                request=request,
            )
            messages.success(request, f'{verb} "{valid_labels[w_key]}" แล้ว')
        return redirect(dash_url)

    if post_action == 'dash_apply_preset':
        preset_key = (request.POST.get('preset') or '').strip()
        preset_map = {k: (lbl, wlist) for k, lbl, _, wlist in DASHBOARD_PRESETS}
        if preset_key in preset_map:
            p_label, p_widgets = preset_map[preset_key]
            setting.set_dashboard_widgets(p_widgets)
            setting.save(update_fields=['dashboard_widgets', 'updated_at'])
            log_action(
                request.user, 'update_settings', target=setting,
                new_value={'dashboard_preset': preset_key, 'dashboard_widgets': setting.get_dashboard_widgets()},
                request=request,
            )
            messages.success(request, f'ปรับรูปแบบแดชบอร์ดเป็น "{p_label}" แล้ว')
        return redirect(dash_url)

    return redirect(dash_url)


def _build_dashboard_quick_toggles(setting, year_int, is_approved, cert_published):
    """รวบรวมสถานะรายการเปิด/ปิดทั้งหมดสำหรับแสดงในศูนย์ควบคุมบนแดชบอร์ด"""
    from food.exam_seating_service import check_plan_ready_to_open, get_exam_examinees
    from food.models import CampSurvey, FoodOrder, ScoreCategory, TrainingDate

    exam_dates = list(
        TrainingDate.objects.filter(academic_year=year_int, event_type=TrainingDate.TYPE_EXAM)
        .prefetch_related('seating_plans')
        .order_by('date', 'id')
    )
    exam_examinees = get_exam_examinees(year_int) if exam_dates else []
    exam_plan_items = []
    for td in exam_dates:
        plans = sorted(td.seating_plans.all(), key=lambda p: p.id)
        if plans:
            for p in plans:
                exam_plan_items.append({
                    'training_date': td,
                    'plan': p,
                    'readiness': check_plan_ready_to_open(p, examinees=exam_examinees),
                    'total_examinees': len(exam_examinees),
                })
        else:
            exam_plan_items.append({
                'training_date': td,
                'plan': None,
                'readiness': None,
                'total_examinees': len(exam_examinees),
            })

    rights_camp_items = []
    for camp_lv in (1, 2):
        rr = (
            RightsRound.objects.filter(academic_year=year_int, camp_level=camp_lv)
            .annotate(
                confirmed=Count('use_records', filter=Q(use_records__is_used=True, use_records__is_deleted=False)),
            )
            .order_by('-opened_at')
            .first()
        )
        rights_camp_items.append({
            'camp_level': camp_lv,
            'round': rr,
            'confirmed': rr.confirmed if rr else 0,
        })

    return {
        'is_approved': is_approved,
        'cert_published': cert_published,
        'food_system_open': setting.food_system_open,
        'exam_login_open': getattr(setting, 'exam_login_open', True),
        'editable_fields_count': len(setting.get_editable_fields()),
        'total_editable_fields_count': len(PROFILE_EDITABLE_CHOICES),
        'exam_plan_items': exam_plan_items,
        'rights_camp_items': rights_camp_items,
        'food_order_items': list(FoodOrder.objects.filter(academic_year=year_int).order_by('-food_date', '-id')[:8]),
        'survey_items': list(CampSurvey.objects.filter(academic_year=year_int).order_by('-created_at', '-id')[:8]),
        'score_cat_items': list(ScoreCategory.objects.filter(academic_year=year_int, parent__isnull=True).order_by('order', 'id')),
    }


@admin_required
def dashboard(request):
    from decimal import Decimal
    from django.urls import reverse
    from food.certificate_pdf import get_certificate_data_for_students
    from food.models import (
        AcademicYearConfig, Attendance, CampSurvey, CertificateRecipient, CertificateYearStatus, FoodOrder,
        QualificationResult, ScoreApproval, ScoreCategory, TrainingDate, build_survey_summary, compute_year_ranking,
        non_training_dates_for_year,
    )
    ScoreApproval, _, _, _, _ = _lock_helpers()
    setting = SystemSetting.get()
    year_req = (request.GET.get('year') or request.POST.get('year') or '').strip()
    try:
        year_int = int(year_req) if year_req else int(setting.current_academic_year)
    except (ValueError, TypeError):
        year_int = int(setting.current_academic_year)
    year = str(year_int)
    year_cfg = AcademicYearConfig.get_for_year(year_int)

    if request.method == 'POST':
        dash_url = reverse('composn:admin_dashboard') + (f'?year={year}' if year_req else '')
        return _handle_dashboard_post(request, setting, year_int, dash_url)

    active_widgets = setting.get_dashboard_widgets()
    active_widget_set = set(active_widgets)
    widget_labels = dict(DASHBOARD_WIDGET_CHOICES)
    group_by_widget = {}
    dashboard_widget_groups = []
    for grp in DASHBOARD_WIDGET_GROUPS:
        items = []
        for wk in grp['widgets']:
            group_by_widget[wk] = {'key': grp['key'], 'label': grp['label'], 'color': grp['color']}
            if wk in widget_labels:
                items.append({'key': wk, 'label': widget_labels[wk], 'enabled': wk in active_widget_set})
        dashboard_widget_groups.append({
            'key': grp['key'],
            'label': grp['label'],
            'color': grp['color'],
            'icon': grp['icon'],
            'items': items,
        })
    dashboard_widget_config = [
        {
            'key': k,
            'label': widget_labels[k],
            'enabled': True,
            'group_label': group_by_widget.get(k, {}).get('label', ''),
            'group_color': group_by_widget.get(k, {}).get('color', 'secondary'),
        }
        for k in active_widgets
        if k in widget_labels
    ] + [
        {
            'key': k,
            'label': lbl,
            'enabled': False,
            'group_label': group_by_widget.get(k, {}).get('label', ''),
            'group_color': group_by_widget.get(k, {}).get('color', 'secondary'),
        }
        for k, lbl in DASHBOARD_WIDGET_CHOICES
        if k not in active_widget_set
    ]
    hidden_dashboard_widgets = [w for w in dashboard_widget_config if not w['enabled']]
    active_widget_chips = [w for w in dashboard_widget_config if w['enabled']]
    unassigned_camp1_count = User.objects.filter(
        role=User.ROLE_MEMBER, is_active=True, academic_year=year_int,
    ).exclude(camp1_code__regex=CAMP_CODE_REGEX).count()

    members = User.objects.filter(role=User.ROLE_MEMBER).filter(current_cohort_q(year_int)).order_by('camp1_code')

    selected_summary_keys = setting.get_dashboard_summary_fields()
    all_summary_defs = {
        'is_muslim': {
            'key': 'is_muslim',
            'label': 'ศาสนาอิสลาม (อาหารฮาลาล)',
            'icon': 'bi-moon-stars-fill',
            'color': 'success',
            'qs': members.filter(is_muslim=True),
            'value_attr': None,
        },
        'food_allergy': {
            'key': 'food_allergy',
            'label': 'คนที่แพ้อาหาร',
            'icon': 'bi-exclamation-triangle-fill',
            'color': 'danger',
            'qs': members.exclude(food_allergy=''),
            'value_attr': 'food_allergy',
        },
        'chronic_disease': {
            'key': 'chronic_disease',
            'label': 'คนที่มีโรคประจำตัว',
            'icon': 'bi-heart-pulse-fill',
            'color': 'warning',
            'qs': members.exclude(chronic_disease=''),
            'value_attr': 'chronic_disease',
        },
        'student_phone': {
            'key': 'student_phone',
            'label': 'กรอกเบอร์โทรนักเรียนแล้ว',
            'icon': 'bi-telephone-fill',
            'color': 'primary',
            'qs': members.exclude(student_phone=''),
            'value_attr': 'student_phone',
        },
        'parent_phone': {
            'key': 'parent_phone',
            'label': 'กรอกเบอร์โทรผู้ปกครองแล้ว',
            'icon': 'bi-telephone-plus-fill',
            'color': 'info',
            'qs': members.exclude(parent_phone=''),
            'value_attr': 'parent_phone',
        },
        'email': {
            'key': 'email',
            'label': 'กรอกอีเมลแล้ว',
            'icon': 'bi-envelope-check-fill',
            'color': 'secondary',
            'qs': members.exclude(email=''),
            'value_attr': 'email',
        },
        'profile_photo': {
            'key': 'profile_photo',
            'label': 'อัปโหลดรูปประจำตัวแล้ว',
            'icon': 'bi-person-bounding-box',
            'color': 'primary',
            'qs': members.exclude(profile_photo='').exclude(profile_photo__isnull=True),
            'value_attr': None,
            'default_detail': 'มีรูปประจำตัว',
        },
        'camp2_code': {
            'key': 'camp2_code',
            'label': 'ได้รับรหัสค่าย 2 แล้ว',
            'icon': 'bi-award-fill',
            'color': 'danger',
            'qs': members.exclude(camp2_code__isnull=True).exclude(camp2_code=''),
            'value_attr': 'camp2_code',
        },
    }
    dashboard_summary_items = []
    if 'student_summary' in active_widget_set:
        for k in selected_summary_keys:
            d = all_summary_defs.get(k)
            if not d:
                continue
            u_list = list(d['qs'][:50])
            details = [
                {
                    'code': u.camp1_code,
                    'name': u.get_full_name(),
                    'detail': getattr(u, d['value_attr'], '') if d['value_attr'] else d.get('default_detail', 'อิสลาม'),
                }
                for u in u_list
            ]
            dashboard_summary_items.append({
                'key': k,
                'label': d['label'],
                'icon': d['icon'],
                'color': d['color'],
                'count': d['qs'].count(),
                'details': details,
            })

    att_stats = {}
    if 'attendance_summary' in active_widget_set:
        td_qs = TrainingDate.objects.filter(academic_year=year_int)
        non_train = non_training_dates_for_year(year_int)
        train_att_qs = Attendance.objects.filter(academic_year=year_int)
        if non_train:
            train_att_qs = train_att_qs.exclude(date__in=non_train)
        over_rows = list(
            train_att_qs.filter(status__in=Attendance.ABSENT_STATUSES)
            .values('user_id').annotate(cnt=Count('id')).filter(cnt__gt=year_cfg.max_absences)
            .order_by('-cnt')[:20]
        )
        over_users = User.objects.in_bulk([r['user_id'] for r in over_rows]) if over_rows else {}
        over_list = [
            {'user': over_users[r['user_id']], 'count': r['cnt']}
            for r in over_rows if r['user_id'] in over_users
        ]
        att_stats = {
            'training_days': td_qs.filter(event_type=TrainingDate.TYPE_TRAINING).count(),
            'exam_days': td_qs.filter(event_type=TrainingDate.TYPE_EXAM).count(),
            'holiday_days': td_qs.filter(event_type=TrainingDate.TYPE_HOLIDAY).count(),
            'present': train_att_qs.filter(status=Attendance.STATUS_PRESENT).count(),
            'absent': train_att_qs.filter(status=Attendance.STATUS_ABSENT).count(),
            'sick': train_att_qs.filter(status=Attendance.STATUS_SICK).count(),
            'personal': train_att_qs.filter(status=Attendance.STATUS_PERSONAL).count(),
            'max_absences': year_cfg.max_absences,
            'over_absence_list': over_list,
        }

    need_approval_status = bool({'quick_toggles', 'scores_certificates'} & active_widget_set)
    is_year_approved = ScoreApproval.is_year_approved(year_int) if need_approval_status else False
    cert_published = CertificateYearStatus.is_year_published(year_int) if need_approval_status else False

    quick_toggles = {}
    if 'quick_toggles' in active_widget_set:
        quick_toggles = _build_dashboard_quick_toggles(setting, year_int, is_year_approved, cert_published)

    score_cert_stats = {}
    if 'scores_certificates' in active_widget_set:
        main_cats = list(ScoreCategory.objects.filter(academic_year=year_int, parent__isnull=True))
        if is_year_approved:
            passed_cnt = QualificationResult.objects.filter(academic_year=year_int, passed=True).count()
        else:
            ranked_preview = compute_year_ranking(year_int, only_visible=False)
            passed_cnt = sum(1 for r in ranked_preview if r['passed'])
        cert_data = get_certificate_data_for_students(year_int)
        score_cert_stats = {
            'cat_count': len(main_cats),
            'total_weight': sum((c.weight for c in main_cats), Decimal('0')),
            'is_approved': is_year_approved,
            'passed_count': passed_cnt,
            'max_qualified_count': year_cfg.max_qualified_count,
            'passing_score': year_cfg.passing_score,
            'cert_eligible_count': sum(1 for s in cert_data if s['is_current'] and s['is_eligible']),
            'cert_ineligible_count': sum(1 for s in cert_data if s['is_current'] and not s['is_eligible']),
            'cert_rights_count': sum(1 for s in cert_data if not s['is_current']),
            'cert_published': cert_published,
            'lecturer_count': CertificateRecipient.objects.filter(
                academic_year=year_int, recipient_type=CertificateRecipient.TYPE_LECTURER
            ).count(),
            'committee_count': CertificateRecipient.objects.filter(
                academic_year=year_int, recipient_type=CertificateRecipient.TYPE_COMMITTEE
            ).count(),
        }

    survey_summaries = []
    if 'survey_summary' in active_widget_set:
        surveys = list(CampSurvey.objects.filter(academic_year=year).prefetch_related('questions', 'answers__user'))
        survey_summaries = [build_survey_summary(s) for s in surveys]

    recent_orders = list(
        FoodOrder.objects.filter(academic_year=year)
        .annotate(selected_users_count=Count('selections__user', distinct=True))[:6]
    ) if 'food_orders' in active_widget_set else []

    pending_school_req_list = []
    if 'school_requests' in active_widget_set:
        _sr_list = list(
            SchoolChangeRequest.objects.filter(status='pending').select_related('user').order_by('-created_at')[:10]
        )
        for _r in _sr_list:
            _r.req_type = 'school'
            _r.old_val = _r.old_school_name
            _r.new_val = _r.new_school_name
        _lr_list = list(
            LevelChangeRequest.objects.filter(status='pending').select_related('user').order_by('-created_at')[:10]
        )
        for _r in _lr_list:
            _r.req_type = 'level'
            _r.old_val = _r.old_level
            _r.new_val = f'{_r.new_level} (ปี {_r.academic_year})'
        pending_school_req_list = sorted(
            _sr_list + _lr_list, key=lambda x: x.created_at, reverse=True
        )[:10]

    open_rounds = list(
        RightsRound.objects.filter(is_open=True, academic_year=year).annotate(
            confirmed=Count('use_records', filter=Q(use_records__is_used=True, use_records__is_deleted=False)),
        )
    )

    m_stats = members.aggregate(
        member_count=Count('id'),
        member_active=Count('id', filter=Q(is_active=True)),
        camp2_count=Count('id', filter=Q(camp2_code__isnull=False) & ~Q(camp2_code='')),
        ds_count=Count('id', filter=Q(camp_center='DS')),
        km_count=Count('id', filter=Q(camp_center='KM')),
    )
    ur_stats = UseRecord.objects.filter(academic_year=year).aggregate(
        used_this_year=Count('id', filter=Q(is_used=True)),
        used_camp1=Count('id', filter=Q(is_used=True, camp_level=1)),
        used_camp2=Count('id', filter=Q(is_used=True, camp_level=2)),
        waived_this_year=Count('id', filter=Q(is_used=False)),
    )
    ctx = {
        'setting': setting,
        'member_count': m_stats['member_count'],
        'member_active': m_stats['member_active'],
        'camp2_count': m_stats['camp2_count'],
        'ds_count': m_stats['ds_count'],
        'km_count': m_stats['km_count'],
        'staff_count': User.objects.filter(role__in=[User.ROLE_STAFF, User.ROLE_ADMIN]).count(),
        'open_rounds': open_rounds,
        'used_this_year': ur_stats['used_this_year'],
        'used_camp1': ur_stats['used_camp1'],
        'used_camp2': ur_stats['used_camp2'],
        'waived_this_year': ur_stats['waived_this_year'],
        'pending_requests': (
            SchoolChangeRequest.objects.filter(status='pending').count()
            + LevelChangeRequest.objects.filter(status='pending').count()
        ),
        'pending_school_req_list': pending_school_req_list,
        'absent_this_year': Attendance.objects.filter(academic_year=year, status='absent').count(),
        'food_active': FoodOrder.objects.filter(academic_year=year, edit_toggle_open=True,
                                                food_date__gte=timezone.localdate()).count(),
        'food_total_count': FoodOrder.objects.filter(academic_year=year).count(),
        'recent_orders': recent_orders,
        'recent_logs': AuditLog.objects.select_related('user')[:10] if 'recent_logs' in active_widget_set else [],
        'action_labels': ACTION_LABELS,
        'year': year,
        'active_dashboard_widgets': active_widgets,
        'dashboard_widget_config': dashboard_widget_config,
        'dashboard_widget_groups': dashboard_widget_groups,
        'hidden_dashboard_widgets': hidden_dashboard_widgets,
        'active_widget_chips': active_widget_chips,
        'dashboard_presets': [
            {'key': k, 'label': lbl, 'icon': ic, 'active': active_widgets == wlist}
            for k, lbl, ic, wlist in DASHBOARD_PRESETS
        ],
        'unassigned_camp1_count': unassigned_camp1_count,
        'dashboard_summary_choices': DASHBOARD_SUMMARY_CHOICES,
        'selected_summary_keys': selected_summary_keys,
        'dashboard_summary_items': dashboard_summary_items,
        'att_stats': att_stats,
        'score_cert_stats': score_cert_stats,
        'survey_summaries': survey_summaries,
        'quick_toggles': quick_toggles,
        'is_year_approved': is_year_approved,
    }
    return render(request, 'admin/dashboard.html', ctx)


# =============================================================================
# จัดการผู้ใช้ / ผู้ดูแลและเจ้าหน้าที่ / ตั้งค่าหน้าผู้ใช้
# =============================================================================
@admin_required
def users_settings(request):
    """ตั้งค่าหน้าผู้ใช้ (กำหนดฟิลด์ที่สมาชิกแก้ไขเองได้ + ฟิลด์ที่สรุปบน Dashboard + คำขอแก้ไขชื่อโรงเรียน)"""
    setting = SystemSetting.get()
    if request.method == 'POST':
        fields = request.POST.getlist('editable_fields')
        setting.set_editable_fields(fields)
        setting.exam_login_open = (request.POST.get('exam_login_open') == '1')
        if 'save_dashboard_fields' in request.POST:
            dash_fields = request.POST.getlist('dashboard_summary_fields')
            setting.set_dashboard_summary_fields(dash_fields)
        setting.save()
        log_action(request.user, 'update_settings', target=setting,
                   new_value={'editable_profile_fields': fields, 'exam_login_open': setting.exam_login_open},
                   request=request)
        messages.success(request, 'บันทึกการตั้งค่าหน้าผู้ใช้เรียบร้อย')
        return redirect('composn:admin_users_settings')
    return render(request, 'admin/users_settings.html', {
        'setting': setting,
        'choices': PROFILE_EDITABLE_CHOICES,
        'selected': setting.get_editable_fields(),
        'dashboard_choices': DASHBOARD_SUMMARY_CHOICES,
        'dashboard_selected': setting.get_dashboard_summary_fields(),
        'pending_requests': (
            SchoolChangeRequest.objects.filter(status='pending').count()
            + LevelChangeRequest.objects.filter(status='pending').count()
        ),
    })


@admin_required
def all_users(request):
    """หน้าแสดงผู้ใช้ทั้งหมดทุกบทบาท (Admin, Staff, เจ้าหน้าที่ค่าย 2, นักเรียน)"""
    from django.db.models import Case, IntegerField, Value, When

    base = User.objects.all()
    role_counts = {
        'all': base.count(),
        'admin': base.filter(role=User.ROLE_ADMIN).count(),
        'staff': base.filter(role=User.ROLE_STAFF).count(),
        'camp2_staff': base.filter(role=User.ROLE_CAMP2_STAFF).count(),
        'member': base.filter(role=User.ROLE_MEMBER).count(),
    }

    q = request.GET.get('q', '').strip()
    role = request.GET.get('role', '').strip()
    active = request.GET.get('active', '').strip()
    pw_status = request.GET.get('pw_status', '').strip()

    qs = base
    valid_roles = (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF, User.ROLE_MEMBER)
    if role in valid_roles:
        qs = qs.filter(role=role)
    if q:
        qs = qs.filter(
            Q(camp1_code__icontains=q)
            | Q(exam_code__icontains=q)
            | Q(camp2_code__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(nickname__icontains=q)
            | Q(school_name__icontains=q)
        )
    if active in ('1', '0'):
        qs = qs.filter(is_active=(active == '1'))
    if pw_status == 'first':
        qs = qs.filter(is_first_login=True)
    elif pw_status == 'changed':
        qs = qs.filter(is_first_login=False)

    qs = qs.annotate(
        role_order=Case(
            When(role=User.ROLE_ADMIN, then=Value(0)),
            When(role=User.ROLE_STAFF, then=Value(1)),
            When(role=User.ROLE_CAMP2_STAFF, then=Value(2)),
            default=Value(3),
            output_field=IntegerField(),
        )
    ).order_by('role_order', 'camp1_code')

    page = _paginate(request, qs, 50)
    setting = SystemSetting.get()
    cur_year = setting.current_academic_year
    for u in page:
        if u.role == User.ROLE_MEMBER:
            u.display_level = u.level_for_year(cur_year) or u.current_level

    params = request.GET.copy()
    params.pop('page', None)

    return render(request, 'admin/all_users.html', {
        'page': page,
        'role_counts': role_counts,
        'q': q,
        'role': role,
        'active': active,
        'pw_status': pw_status,
        'cur_year': cur_year,
        'querystring': params.urlencode(),
    })


@admin_required
def admins_list(request):
    """จัดการผู้ดูแลและเจ้าหน้าที่ (เพิ่ม ลบ แก้ไข ค้นหา)"""
    qs = User.objects.filter(role__in=[User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF]).order_by('role', 'camp1_code')
    q = request.GET.get('q', '').strip()
    role = request.GET.get('role', '')
    if q:
        qs = qs.filter(Q(camp1_code__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    if role in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF):
        qs = qs.filter(role=role)
    return render(request, 'admin/admins.html', {
        'admins': qs, 'q': q, 'role': role,
    })


@admin_required
def admin_create(request):
    """เพิ่มผู้ดูแลระบบหรือเจ้าหน้าที่ใหม่ (มีเฉพาะ รหัสผู้ใช้ บทบาท และรหัสผ่าน)"""
    form = AdminUserCreateForm(request.POST or None, initial={'role': User.ROLE_STAFF})
    if request.method == 'POST' and form.is_valid():
        code = form.cleaned_data['camp1_code']
        role = form.cleaned_data['role']
        pw = form.cleaned_data['password']
        is_adm = (role == User.ROLE_ADMIN)
        is_std_staff = (role == User.ROLE_STAFF)
        user = User(
            camp1_code=code,
            role=role,
            is_active=True,
            is_first_login=True,
            is_superuser=is_adm,
            staff_can_view_users=True if is_adm else (bool(form.cleaned_data.get('staff_can_view_users')) if is_std_staff else False),
            staff_can_attendance=True if is_adm else (bool(form.cleaned_data.get('staff_can_attendance')) if is_std_staff else False),
            staff_can_signin_sheet=True if is_adm else (bool(form.cleaned_data.get('staff_can_signin_sheet')) if is_std_staff else False),
            staff_can_manage_food=True if is_adm else (bool(form.cleaned_data.get('staff_can_manage_food')) if is_std_staff else False),
            staff_can_scores=True if is_adm else (bool(form.cleaned_data.get('staff_can_scores')) if is_std_staff else False),
            staff_can_exam_seating=True if is_adm else (bool(form.cleaned_data.get('staff_can_exam_seating')) if is_std_staff else False),
            staff_can_activities=True if is_adm else (bool(form.cleaned_data.get('staff_can_activities')) if is_std_staff else False),
        )
        user.set_password(pw)
        user.save()
        log_action(request.user, 'create_user', target=user,
                   new_value={'camp1_code': user.camp1_code, 'role': user.role,
                              'permissions': user.staff_permission_labels()}, request=request)
        messages.success(request, f'เพิ่มบัญชี {user.get_role_display()} "{user.camp1_code}" เรียบร้อย')
        return redirect('composn:admin_admins')
    return render(request, 'admin/user_form.html', {
        'form': form, 'title': 'เพิ่มผู้ดูแลระบบ / เจ้าหน้าที่',
        'cancel_url': 'composn:admin_admins',
        'staff_perm_fields': STAFF_PERM_FIELDS,
    })


def _is_student_rights_eligible(user, eval_year, max_rights, confirmed_in_year_ids=None):
    """ตรวจสอบว่านักเรียนสามารถใช้สิทธิ์เข้าสอบท้ายค่ายในปีการศึกษา eval_year ได้หรือไม่"""
    if not user.is_active:
        return False
    if confirmed_in_year_ids and user.pk in confirmed_in_year_ids:
        return True
    used = getattr(user, 'used_count', None)
    if used is None:
        used = user.rights_used_count()
    if used >= max_rights:
        return False
    grade = user.level_for_year(eval_year)
    if grade:
        return bool(grade != levels.EXPIRED_TEXT and levels.is_within_limit(grade))
    base_y = user.base_academic_year
    if base_y and int(base_y) >= int(eval_year):
        cur_lv = (user.current_level or '').strip()
        return (not cur_lv) or (cur_lv != levels.EXPIRED_TEXT and levels.is_within_limit(cur_lv))
    return False


@staff_perm_required('staff_can_view_users')
def users(request):
    from django.db.models import Case, IntegerField, Value, When

    is_admin_viewer = request.user.is_admin_role
    setting = SystemSetting.get()
    cur_year = int(setting.current_academic_year)
    year_req = request.GET.get('year', '').strip()
    is_all_years = (year_req.lower() == 'all')
    try:
        year_int = cur_year if (is_all_years or not year_req) else int(year_req)
    except (ValueError, TypeError):
        year_int = cur_year
    is_cur_year_view = (not is_all_years) and (year_int == cur_year)
    yy_cur = f'{cur_year % 100:02d}'
    year = 'all' if is_all_years else str(year_int)

    qs = User.objects.all().annotate(
        used_count=Count('archive_records', filter=Q(archive_records__is_deleted=False))
    )
    q = request.GET.get('q', '').strip()
    role = request.GET.get('role', '') if is_admin_viewer else ''
    camp = request.GET.get('camp', '')
    active = request.GET.get('active', '')
    pw_status = request.GET.get('pw_status', '')
    health = request.GET.get('health', '')
    raw_rights_eligible = request.GET.get('rights_eligible', '').strip()
    if raw_rights_eligible in ('eligible', 'ineligible', 'all'):
        rights_eligible = raw_rights_eligible
    elif active == '0':
        rights_eligible = 'all'
    else:
        rights_eligible = 'eligible'
    raw_rights_used = request.GET.get('rights_used', '').strip()
    rights_used = raw_rights_used if raw_rights_used in ('used', 'unused') else ''
    if not is_cur_year_view:
        tab = 'all'
    else:
        tab = request.GET.get('tab', 'current')  # 'current', 'rights', 'all'
        if tab not in ('current', 'rights', 'all'):
            tab = 'current'
        if rights_used == 'used' and tab == 'current':
            tab = 'rights'

    # ปีการศึกษาในตัวกรองหมายถึง "รุ่นปีของนักเรียน" ส่วนสถานะการใช้สิทธิ์/ชั้นปัจจุบัน
    # อ้างอิงตามปีการศึกษาปัจจุบันที่ตั้งค่าไว้ในระบบเสมอ
    ScoreApproval, _, _, _, _ = _lock_helpers()
    is_cur_year_approved = ScoreApproval.is_year_approved(cur_year)
    rights_camp_level = 2 if is_cur_year_approved else 1
    used_ids = rights_user_ids_for_year(cur_year, camp_level=rights_camp_level)
    used_ids_for_rights_filter = rights_user_ids_for_year(
        cur_year, camp_level=2 if camp == '2' else rights_camp_level,
    )
    is_current_q = current_cohort_q(cur_year)
    is_rights_q = Q(pk__in=used_ids_for_rights_filter) & ~is_current_q

    is_non_member_role = bool(is_admin_viewer and role in (User.ROLE_ADMIN, User.ROLE_STAFF, User.ROLE_CAMP2_STAFF))
    if is_non_member_role:
        base_qs = qs.filter(role=role)
    elif is_all_years:
        base_qs = qs.filter(role=User.ROLE_MEMBER)
    elif is_cur_year_view:
        base_qs = qs.filter(role=User.ROLE_MEMBER).filter(is_current_q | Q(pk__in=used_ids_for_rights_filter))
    else:
        base_qs = qs.filter(role=User.ROLE_MEMBER).filter(current_cohort_q(year_int))

    # ใช้ตัวกรองทั้งหมดก่อน แล้วค่อยนับจำนวนบนปุ่มแท็บ เพื่อให้ตัวเลขตรงกับรายการที่แสดงจริง
    if q:
        base_qs = base_qs.filter(
            Q(camp1_code__icontains=q) | Q(exam_code__icontains=q) | Q(camp2_code__icontains=q) |
            Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(nickname__icontains=q) |
            Q(school_name__icontains=q)
        )
    if camp == '2':
        base_qs = base_qs.filter(camp2_code__isnull=False).exclude(camp2_code='')
    elif camp == '1':
        base_qs = base_qs.filter(Q(camp2_code__isnull=True) | Q(camp2_code=''))
    if active in ('1', '0'):
        base_qs = base_qs.filter(is_active=active == '1')
    if pw_status == 'first':
        base_qs = base_qs.filter(is_first_login=True)
    elif pw_status == 'changed':
        base_qs = base_qs.filter(is_first_login=False)
    if health == 'disease':
        base_qs = base_qs.exclude(chronic_disease='')
    elif health == 'allergy':
        base_qs = base_qs.exclude(food_allergy='')
    elif health == 'muslim':
        base_qs = base_qs.filter(is_muslim=True)

    if not is_non_member_role and rights_used in ('used', 'unused'):
        if rights_used == 'used':
            base_qs = base_qs.filter(pk__in=used_ids_for_rights_filter)
        else:
            base_qs = base_qs.exclude(pk__in=used_ids_for_rights_filter)

    if not is_non_member_role and rights_eligible in ('eligible', 'ineligible'):
        want_eligible = (rights_eligible == 'eligible')
        scan_qs = base_qs.only(
            'id', 'is_active', 'academic_year', 'camp1_code', 'camp2_code', 'current_level',
            'year_plus_1', 'year_plus_2', 'year_plus_3', 'year_plus_4', 'year_plus_5',
        )
        matched_pks = [
            u.pk for u in scan_qs
            if _is_student_rights_eligible(
                u, cur_year, setting.max_rights, confirmed_in_year_ids=used_ids_for_rights_filter,
            ) == want_eligible
        ]
        base_qs = base_qs.filter(pk__in=matched_pks)

    if is_non_member_role:
        current_count = 0
        rights_count = 0
        all_count = base_qs.count()
        qs = base_qs
    elif not is_cur_year_view:
        current_count = base_qs.filter(is_current_q).count()
        rights_count = base_qs.filter(is_rights_q).count()
        all_count = base_qs.count()
        qs = base_qs
    else:
        current_count = base_qs.filter(is_current_q).count()
        rights_count = base_qs.filter(is_rights_q).count()
        all_count = base_qs.count()
        if tab == 'current':
            qs = base_qs.filter(is_current_q)
        elif tab == 'rights':
            qs = base_qs.filter(is_rights_q)
        else:
            qs = base_qs

    # เรียงลำดับ: เมื่อเลือกทุกปีการศึกษาเรียงจากปีล่าสุดลงไป รุ่นปีเก่าเรียงตามรหัสค่าย 1 ปีปัจจุบันเรียงนักเรียนปัจจุบันขึ้นก่อน
    if is_all_years:
        qs = qs.order_by('-academic_year', 'camp1_code')
    elif not is_cur_year_view:
        qs = qs.order_by('camp1_code')
    else:
        qs = qs.annotate(
            cohort_order=Case(
                When(is_current_q, then=Value(0)),  # นักเรียนปัจจุบัน = 0
                default=Value(1),                   # นักเรียนใช้สิทธิ์ = 1
                output_field=IntegerField(),
            )
        ).order_by('cohort_order', 'camp1_code')

    if request.GET.get('export') == 'xlsx':
        if not is_admin_viewer:
            raise PermissionDenied('คุณไม่มีสิทธิ์ Export ข้อมูลผู้ใช้')
        log_action(request.user, 'export', target_model='User', new_value='รายชื่อผู้ใช้', request=request)
        return workbook_response(students_workbook(qs), f'รายชื่อนักเรียน_{year}_{tab}.xlsx')

    page = _paginate(request, qs)
    for u in page:
        u.display_level = u.level_for_year(cur_year) or u.current_level
        u.is_current_student = bool(u.camp1_code.upper().startswith(yy_cur) or (u.academic_year == cur_year))
        u.is_rights_eligible = _is_student_rights_eligible(
            u, cur_year, setting.max_rights, confirmed_in_year_ids=used_ids_for_rights_filter,
        )
        u.is_max_rights_reached = (
            getattr(u, 'used_count', 0) >= setting.max_rights and u.pk not in used_ids_for_rights_filter
        )

    first_login_pending_count = qs.filter(is_first_login=True).count() if pw_status != 'changed' else 0
    params = request.GET.copy()
    params.pop('page', None)

    def tab_url(t):
        p = params.copy()
        p['tab'] = t
        return '?' + p.urlencode()

    p_first = params.copy()
    p_first['pw_status'] = 'first'
    first_login_filter_url = '?' + p_first.urlencode()

    return render(request, 'admin/users.html', {
        'page': page, 'q': q, 'role': role, 'year': year, 'cur_year': cur_year,
        'camp': camp, 'active': active, 'pw_status': pw_status, 'health': health,
        'rights_eligible': rights_eligible,
        'rights_used': rights_used,
        'rights_camp_level': rights_camp_level,
        'tab': tab,
        'is_all_years': is_all_years,
        'is_cur_year_view': is_cur_year_view,
        'current_count': current_count,
        'rights_count': rights_count,
        'all_count': all_count,
        'first_login_pending_count': first_login_pending_count,
        'first_login_filter_url': first_login_filter_url,
        'tab_url_current': tab_url('current'),
        'tab_url_rights': tab_url('rights'),
        'tab_url_all': tab_url('all'),
        'role_choices': User.ROLE_CHOICES, 'querystring': params.urlencode(),
        'is_admin_viewer': is_admin_viewer,
    })


@admin_required
def user_create(request):
    form = UserForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        photo_cf = None
        if 'profile_photo' in request.FILES:
            try:
                photo_cf, _ = process_and_validate_profile_photo(
                    request.FILES['profile_photo'],
                    user_code=form.cleaned_data.get('camp1_code') or 'user',
                    allow_head_covering=bool(form.cleaned_data.get('is_muslim')),
                )
            except FacePhotoError as e:
                messages.error(request, str(e))
                return render(request, 'admin/user_form.html', {
                    'form': form, 'title': 'เพิ่มผู้ใช้', 'staff_perm_fields': STAFF_PERM_FIELDS,
                    'allow_photo_upload': True,
                })
        user = form.save(commit=False)
        if user.role == User.ROLE_MEMBER:
            ScoreApproval, _, _, _, year_locked_message = _lock_helpers()
            base_y = user.base_academic_year
            if base_y and ScoreApproval.is_year_approved(base_y):
                messages.error(request, year_locked_message(base_y))
                return render(request, 'admin/user_form.html', {
                    'form': form, 'title': 'เพิ่มผู้ใช้', 'staff_perm_fields': STAFF_PERM_FIELDS,
                    'allow_photo_upload': True,
                })
        if form.cleaned_data.get('auto_levels'):
            levels.apply_levels(user)
        pw = form.cleaned_data.get('password')
        generated_pw = ''
        if not pw:
            if user.role == User.ROLE_MEMBER:
                pw = user.camp1_code
            else:
                from django.utils.crypto import get_random_string
                pw = get_random_string(8)
                generated_pw = pw
        user.set_password(pw)
        user.is_first_login = True
        user.is_superuser = user.role == User.ROLE_ADMIN
        user.save()
        if photo_cf is not None:
            user.profile_photo.save(photo_cf.name, photo_cf, save=True)
        log_action(request.user, 'create_user', target=user,
                   new_value=model_snapshot(user, ['camp1_code', 'role', 'first_name', 'last_name']),
                   request=request)
        if generated_pw:
            messages.success(
                request,
                f'เพิ่มผู้ใช้ {user.camp1_code} เรียบร้อย — รหัสผ่านชั่วคราว: "{generated_pw}" (ต้องเปลี่ยนเมื่อ Login ครั้งแรก)',
            )
        else:
            messages.success(request, f'เพิ่มผู้ใช้ {user.camp1_code} เรียบร้อย')
        return redirect('composn:admin_user_detail', pk=user.pk)
    return render(request, 'admin/user_form.html', {
        'form': form, 'title': 'เพิ่มผู้ใช้', 'staff_perm_fields': STAFF_PERM_FIELDS,
        'allow_photo_upload': True,
    })


@admin_required
def user_edit(request, pk):
    user = get_object_or_404(User, pk=pk)
    before = model_snapshot(user, USER_FIELDS)
    orig_camp1 = user.camp1_code
    orig_camp2 = user.camp2_code
    orig_year = user.academic_year
    orig_active = user.is_active
    orig_role = user.role
    ScoreApproval, _, camp2_code_year, user_approved_years, _ = _lock_helpers()
    orig_locked_years = user_approved_years(user)
    orig_c2_year = camp2_code_year(orig_camp2)
    cancel_url = 'composn:admin_users' if user.role == User.ROLE_MEMBER else 'composn:admin_admins'
    form = UserForm(request.POST or None, instance=user, initial={'auto_levels': False})
    if request.method == 'POST' and form.is_valid():
        new_c2 = (form.cleaned_data.get('camp2_code') or '').strip().upper() or None
        new_c2_yr = camp2_code_year(new_c2)
        if new_c2 != orig_camp2:
            if ((orig_c2_year and ScoreApproval.is_year_approved(orig_c2_year))
                    or (new_c2_yr and ScoreApproval.is_year_approved(new_c2_yr))
                    or orig_locked_years):
                bad_yr = (
                    (orig_c2_year if (orig_c2_year and ScoreApproval.is_year_approved(orig_c2_year)) else None)
                    or (new_c2_yr if (new_c2_yr and ScoreApproval.is_year_approved(new_c2_yr)) else None)
                    or orig_locked_years[0]
                )
                messages.error(request, f'ปีการศึกษา {bad_yr} อนุมัติประกาศผลแล้ว ไม่สามารถเปลี่ยนแปลงรหัสค่าย 2 ได้ กรุณายกเลิกประกาศผลก่อน')
                return redirect('composn:admin_user_edit', pk=pk)
        if orig_locked_years:
            if (form.cleaned_data.get('camp1_code') != orig_camp1
                    or form.cleaned_data.get('academic_year') != orig_year
                    or form.cleaned_data.get('role') != orig_role):
                yr_txt = ', '.join(str(y) for y in orig_locked_years)
                messages.error(
                    request,
                    f'ผู้ใช้มีข้อมูลในปีการศึกษาที่อนุมัติประกาศผลแล้ว ({yr_txt}) '
                    f'ไม่สามารถแก้ไขรหัสค่าย 1 ปีการศึกษา หรือบทบาทได้',
                )
                return redirect('composn:admin_user_edit', pk=pk)
        if user.pk == request.user.pk and (form.cleaned_data['role'] != User.ROLE_ADMIN or
                                           not form.cleaned_data['is_active']):
            messages.error(request, 'ไม่สามารถลดสิทธิ์หรือปิดการใช้งานบัญชีของตนเองได้')
            return redirect('composn:admin_user_edit', pk=pk)
        photo_cf = None
        if 'profile_photo' in request.FILES:
            try:
                photo_cf, _ = process_and_validate_profile_photo(
                    request.FILES['profile_photo'],
                    user_code=form.cleaned_data.get('camp1_code') or user.camp1_code,
                    allow_head_covering=bool(form.cleaned_data.get('is_muslim')),
                )
            except FacePhotoError as e:
                messages.error(request, str(e))
                return render(request, 'admin/user_form.html', {
                    'form': form, 'title': f'แก้ไขผู้ใช้ {user.camp1_code}', 'obj': user,
                    'cancel_url': cancel_url, 'staff_perm_fields': STAFF_PERM_FIELDS,
                    'allow_photo_upload': True,
                    'password_form': AdminSetPasswordForm(target_user=user),
                })
        user = form.save(commit=False)
        if form.cleaned_data.get('auto_levels'):
            levels.apply_levels(user)
        user.is_superuser = user.role == User.ROLE_ADMIN
        if request.POST.get('clear_profile_photo') and user.profile_photo:
            try:
                user.profile_photo.delete(save=False)
            except Exception:
                pass
            user.profile_photo = None
        user.save()
        if photo_cf is not None:
            if user.profile_photo:
                try:
                    user.profile_photo.delete(save=False)
                except Exception:
                    pass
            user.profile_photo.save(photo_cf.name, photo_cf, save=True)
        old, new = diff_snapshot(before, model_snapshot(user, USER_FIELDS))
        if new or photo_cf is not None or request.POST.get('clear_profile_photo'):
            log_action(request.user, 'update_user', target=user, old_value=old, new_value=new, request=request)
        messages.success(request, 'บันทึกข้อมูลเรียบร้อย')
        return redirect('composn:admin_user_detail', pk=user.pk)
    return render(request, 'admin/user_form.html', {
        'form': form, 'title': f'แก้ไขผู้ใช้ {user.camp1_code}', 'obj': user,
        'cancel_url': cancel_url, 'staff_perm_fields': STAFF_PERM_FIELDS,
        'allow_photo_upload': True,
        'password_form': AdminSetPasswordForm(target_user=user),
    })


def user_detail(request, pk):
    if not request.user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    if not (
        request.user.is_admin_role
        or request.user.is_camp2_staff_role
        or (request.user.role == User.ROLE_STAFF and request.user.staff_can_view_users)
    ):
        raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงหน้านี้')
    is_admin_viewer = request.user.is_admin_role
    user = get_object_or_404(User, pk=pk)
    if not is_admin_viewer and user.role != User.ROLE_MEMBER:
        raise PermissionDenied('เจ้าหน้าที่สามารถดูรายละเอียดได้เฉพาะนักเรียน/ผู้ใช้สิทธิ์เท่านั้น')
    if request.GET.get('export') == 'xlsx':
        if not is_admin_viewer:
            raise PermissionDenied('คุณไม่มีสิทธิ์ Export ข้อมูลผู้ใช้')
        log_action(request.user, 'export', target=user, new_value='ประวัติการใช้สิทธิ์รายบุคคล', request=request)
        return workbook_response(history_workbook(user), f'ประวัติใช้สิทธิ์_{user.camp1_code}.xlsx')
    from food.models import Attendance, absence_status, total_score
    can_view_scores = bool(request.user.can_scores)
    if can_view_scores:
        total, breakdown = total_score(user)
    else:
        total, breakdown = None, []
    ctx = {
        'obj': user,
        'is_admin_viewer': is_admin_viewer,
        'can_view_scores': can_view_scores,
        'summary': rights.member_rights_summary(user) if user.is_member_role else None,
        'school_requests': user.school_requests.all() if is_admin_viewer else [],
        'level_requests': user.level_requests.all() if is_admin_viewer else [],
        'absence': absence_status(user),
        'attendances': Attendance.objects.filter(user=user)[:30],
        'total_score': total, 'score_breakdown': breakdown,
        'logs': AuditLog.objects.filter(Q(user=user) | Q(target_model='User', target_id=user.pk))[:30] if is_admin_viewer else [],
        'action_labels': ACTION_LABELS,
        'password_form': AdminSetPasswordForm(target_user=user) if is_admin_viewer else None,
    }
    return render(request, 'admin/user_detail.html', ctx)


@admin_required
def user_view_as(request, pk):
    """เปิดหน้าต่างใหม่สำหรับ Admin เพื่อดูมุมมองเสมือนผู้ใช้นั้นเข้าสู่ระบบด้วยตนเอง"""
    if getattr(request, 'is_view_as', False):
        raise PermissionDenied('ไม่สามารถเปิดโหมดดูมุมมองซ้อนกันได้')
    target = get_object_or_404(User, pk=pk)
    if not request.session.session_key:
        request.session.save()
    token = make_view_as_token(request.user, request.session.session_key, target)
    log_action(
        request.user,
        'admin_view_as',
        target=target,
        new_value={'target_code': target.camp1_code, 'target_role': target.role},
        request=request,
    )
    if target.is_admin_role:
        landing_url = reverse('composn:admin_dashboard')
    elif target.role == User.ROLE_CAMP2_STAFF:
        landing_url = reverse('food:camp2_manage')
    elif target.role == User.ROLE_STAFF:
        if target.staff_can_attendance:
            landing_url = reverse('food:staff_attendance')
        elif target.staff_can_scores:
            landing_url = reverse('food:staff_scores')
        elif target.staff_can_manage_food:
            landing_url = reverse('food:orders')
        elif target.staff_can_signin_sheet:
            landing_url = reverse('food:signin_sheet')
        elif target.staff_can_view_users:
            landing_url = reverse('composn:admin_users')
        elif target.staff_can_exam_seating:
            landing_url = reverse('food:exam_seating')
        elif target.staff_can_activities:
            landing_url = reverse('activities:staff_groups')
        else:
            landing_url = reverse('composn:display')
    else:
        landing_url = reverse('composn:profile')
    return redirect(append_view_as_param(landing_url, token))


@admin_required
@require_POST
def user_delete(request, pk):
    user = get_object_or_404(User, pk=pk)
    fallback_url = 'composn:admin_users' if user.role == User.ROLE_MEMBER else 'composn:admin_admins'
    if user.pk == request.user.pk:
        messages.error(request, 'ไม่สามารถลบบัญชีของตนเองได้')
        return _safe_redirect_next(request, fallback_url)
    if user.role == User.ROLE_MEMBER:
        if user.has_camp1_code or user.camp2_code:
            messages.error(
                request,
                f'ไม่สามารถลบนักเรียน {user.display_code} ได้ เนื่องจากมีรหัสค่าย 1 หรือรหัสค่าย 2 แล้ว (ระงับการใช้งานได้เท่านั้น)',
            )
            return _safe_redirect_next(request, fallback_url)
        admin_pw = request.POST.get('admin_password', '')
        if not admin_pw or not request.user.check_password(admin_pw):
            messages.error(request, 'กรุณากรอกรหัสผ่านผู้ดูแลระบบให้ถูกต้องเพื่อยืนยันการลบนักเรียน')
            return _safe_redirect_next(request, fallback_url)
    _, _, _, user_approved_years, _ = _lock_helpers()
    locked_years = user_approved_years(user)
    if locked_years:
        yr_txt = ', '.join(str(y) for y in locked_years)
        messages.error(
            request,
            f'ไม่สามารถลบผู้ใช้ {user.display_code} ได้ เนื่องจากมีข้อมูลในปีการศึกษาที่อนุมัติประกาศผลแล้ว ({yr_txt})',
        )
        return _safe_redirect_next(request, fallback_url)
    snap = model_snapshot(user, ['camp1_code', 'exam_code', 'first_name', 'last_name', 'role'])
    try:
        with transaction.atomic():
            uid = user.pk
            user.delete()
        log_action(request.user, 'delete_user', target_model='User', target_id=uid, old_value=snap, request=request)
        messages.success(request, f'ลบผู้ใช้ {user.display_code} เรียบร้อย')
    except ProtectedError:
        old_key = user.current_session_key or ''
        user.is_active = False
        user.current_session_key = ''
        user.save(update_fields=['is_active', 'current_session_key', 'updated_at'])
        if old_key:
            purge_session_key(old_key)
        log_action(request.user, 'toggle_user', target=user, old_value={'is_active': True},
                   new_value={'is_active': False, 'reason': 'ลบไม่ได้เพราะมีประวัติ'}, request=request)
        messages.warning(request, f'ผู้ใช้ {user.display_code} มีประวัติการใช้สิทธิ์/เวลาเรียน/คะแนน '
                                  f'จึงไม่สามารถลบได้ ระบบได้ปิดการใช้งานบัญชีแทน')
    return _safe_redirect_next(request, fallback_url)


@admin_required
@require_POST
def user_toggle(request, pk):
    user = get_object_or_404(User, pk=pk)
    if user.pk == request.user.pk:
        messages.error(request, 'ไม่สามารถระงับการใช้งานบัญชีของตนเองได้')
    else:
        user.is_active = not user.is_active
        old_key = ''
        if not user.is_active:
            old_key = user.current_session_key or ''
            user.current_session_key = ''
        user.save(update_fields=['is_active', 'current_session_key', 'updated_at'])
        if old_key:
            purge_session_key(old_key)
        log_action(request.user, 'toggle_user', target=user, old_value={'is_active': not user.is_active},
                   new_value={'is_active': user.is_active}, request=request)
        messages.success(request, f'{"เปิด" if user.is_active else "ระงับ"}การใช้งาน {user.display_code} แล้ว')
    return _safe_redirect_next(request, 'composn:admin_users')


@admin_required
@require_POST
def user_reset_password(request, pk):
    """Reset รหัสผ่านกลับเป็นค่าเริ่มต้น (Admin/Staff = สุ่มรหัสชั่วคราว, นักเรียน = รหัสค่าย 1 / รหัสค่าย 2 ตามชื่อผู้ใช้, นักเรียนใหม่ = ยืนยันด้วยรหัสสอบ)"""
    from django.contrib.auth import update_session_auth_hash

    user = get_object_or_404(User, pk=pk)
    is_self = (user.pk == request.user.pk)
    mode, _pw = user.reset_to_default_password(clear_session=(not is_self))
    if is_self:
        update_session_auth_hash(request, user)
        User.objects.filter(pk=user.pk).update(current_session_key=request.session.session_key or '')
    _unlock_user_if_locked(user, by=request.user, request=request)
    desc = f'รหัสผ่านชั่วคราว "{_pw}"' if mode == 'staff_default' else user.default_password_description
    if mode == 'exam_code':
        log_action(request.user, 'reset_password', target=user, new_value='reset ให้ยืนยันตัวตนด้วยรหัสสอบอีกครั้ง', request=request)
    elif mode == 'camp1_and_camp2':
        log_action(request.user, 'reset_password', target=user, new_value='reset เป็นรหัสเริ่มต้น (รหัสค่าย 1 / รหัสค่าย 2)', request=request)
    elif mode == 'staff_default':
        log_action(request.user, 'reset_password', target=user, new_value='reset เป็นรหัสผ่านชั่วคราวแบบสุ่ม', request=request)
    else:
        log_action(request.user, 'reset_password', target=user, new_value='reset เป็นรหัสเริ่มต้น', request=request)
    messages.success(
        request,
        f'Reset รหัสผ่านของ {user.display_code} เรียบร้อย — รหัสผ่านเริ่มต้น: {desc} (ต้องเปลี่ยนรหัสผ่านเมื่อ Login ครั้งถัดไป)',
    )
    return _safe_redirect_next(request, 'composn:admin_users')


@admin_required
@require_POST
def users_bulk_action(request):
    """จัดการผู้ใช้หลายรายการพร้อมกัน (เปิด/ปิดการใช้งาน, Reset รหัสผ่าน, กำหนดศูนย์, ลบ)"""
    ids = request.POST.getlist('user_ids')
    action = request.POST.get('bulk_action', '')
    qs = User.objects.filter(pk__in=ids).exclude(pk=request.user.pk)
    count = qs.count()
    if not count:
        messages.warning(request, 'กรุณาเลือกรายการผู้ใช้ก่อนดำเนินการ')
        return _safe_redirect_next(request, 'composn:admin_users')

    if action in ('activate', 'deactivate', 'assign_center', 'delete'):
        from food.models import locked_user_ids_for
        users_list = list(qs)
        locked_ids = locked_user_ids_for(users_list) if action in ('assign_center', 'delete') else set()
    if action == 'activate':
        allowed_pks = [u.pk for u in users_list]
        if allowed_pks:
            User.objects.filter(pk__in=allowed_pks).update(is_active=True)
            log_action(request.user, 'toggle_user', target_model='User', new_value={'bulk_activate': len(allowed_pks)}, request=request)
            messages.success(request, f'เปิดการใช้งาน {len(allowed_pks)} บัญชีเรียบร้อย')
    elif action == 'deactivate':
        allowed_pks = [u.pk for u in users_list]
        if allowed_pks:
            old_keys = [u.current_session_key for u in users_list if u.current_session_key]
            User.objects.filter(pk__in=allowed_pks).update(is_active=False, current_session_key='')
            for k in old_keys:
                purge_session_key(k)
            log_action(request.user, 'toggle_user', target_model='User', new_value={'bulk_deactivate': len(allowed_pks)}, request=request)
            messages.success(request, f'ระงับการใช้งาน {len(allowed_pks)} บัญชีเรียบร้อย')
    elif action == 'assign_center':
        center = request.POST.get('assign_center', '').upper()
        if center in ('DS', 'KM'):
            allowed_pks = [u.pk for u in users_list if u.pk not in locked_ids]
            if allowed_pks:
                User.objects.filter(pk__in=allowed_pks).update(camp_center=center)
                log_action(request.user, 'update_user', target_model='User',
                           new_value={'bulk_center': center, 'count': len(allowed_pks)}, request=request)
                messages.success(request, f'กำหนดศูนย์ {center} ให้ {len(allowed_pks)} บัญชีเรียบร้อย')
    elif action == 'reset_password':
        reset_users = list(qs)
        reset_results = []
        for u in reset_users:
            mode, pw = u.reset_to_default_password(clear_session=True)
            _unlock_user_if_locked(u, by=request.user, request=request)
            reset_results.append((u, mode, pw))
        log_action(request.user, 'reset_password', target_model='User', new_value={'bulk_reset': len(reset_users)}, request=request)
        if len(reset_users) <= 5:
            details = ', '.join(
                f'{u.display_code} → "{pw}"' if mode == 'staff_default' else f'{u.display_code} → {u.default_password_description}'
                for u, mode, pw in reset_results
            )
            messages.success(request, f'Reset รหัสผ่าน {len(reset_users)} บัญชีเรียบร้อย — รหัสผ่านเริ่มต้น: {details}')
        else:
            messages.success(
                request,
                f'Reset รหัสผ่าน {len(reset_users)} บัญชีเรียบร้อย — '
                f'รหัสผ่านเริ่มต้น: นักเรียนใช้รหัสค่าย 1 / รหัสค่าย 2 ตามชื่อผู้ใช้ที่กรอก, '
                f'นักเรียนใหม่ยืนยันด้วยรหัสสอบ, เจ้าหน้าที่ใช้รหัสชั่วคราวแบบสุ่ม (แนะนำ Reset รายบุคคลเพื่อดูรหัส)',
            )
    elif action == 'delete':
        deletable_members = [u for u in users_list if u.role == User.ROLE_MEMBER and u.can_be_deleted]
        blocked_camp_codes = [u.display_code for u in users_list if u.role == User.ROLE_MEMBER and not u.can_be_deleted]
        if deletable_members:
            admin_pw = request.POST.get('admin_password', '')
            if not admin_pw or not request.user.check_password(admin_pw):
                messages.error(request, 'กรุณากรอกรหัสผ่านผู้ดูแลระบบให้ถูกต้องเพื่อยืนยันการลบนักเรียน')
                return _safe_redirect_next(request, 'composn:admin_users')
        deleted, deactivated, locked_codes = 0, 0, []
        for u in users_list:
            if u.role == User.ROLE_MEMBER and not u.can_be_deleted:
                continue
            if u.pk in locked_ids:
                locked_codes.append(u.display_code)
                continue
            try:
                with transaction.atomic():
                    u.delete()
                deleted += 1
            except ProtectedError:
                old_key = u.current_session_key or ''
                u.is_active = False
                u.current_session_key = ''
                u.save(update_fields=['is_active', 'current_session_key', 'updated_at'])
                if old_key:
                    purge_session_key(old_key)
                deactivated += 1
        if deleted or deactivated:
            log_action(request.user, 'delete_user', target_model='User',
                       new_value={'bulk_deleted': deleted, 'deactivated': deactivated}, request=request)
            msg = f'ลบสำเร็จ {deleted} บัญชี'
            if deactivated:
                msg += f' (ปิดการใช้งานแทน {deactivated} บัญชีที่มีประวัติ)'
            messages.success(request, msg)
        if blocked_camp_codes:
            messages.error(
                request,
                f'ไม่สามารถลบนักเรียนที่มีรหัสค่าย 1 หรือรหัสค่าย 2 แล้วได้ (ระงับการใช้งานได้เท่านั้น): {", ".join(blocked_camp_codes[:10])}',
            )
        if locked_codes:
            messages.error(request, f'ไม่สามารถลบหรือปิดใช้งานบัญชีในปีที่อนุมัติประกาศผลแล้วได้: {", ".join(locked_codes[:10])}')
    return _safe_redirect_next(request, 'composn:admin_users')


@admin_required
@require_POST
def user_set_password(request, pk):
    from django.contrib.auth import update_session_auth_hash

    user = get_object_or_404(User, pk=pk)
    fallback_url = reverse('composn:admin_user_detail', args=[pk])
    form = AdminSetPasswordForm(request.POST, target_user=user)
    if form.is_valid():
        user.set_password(form.cleaned_data['new_password'])
        user.is_first_login = form.cleaned_data['force_change']
        if user.pk == request.user.pk:
            user.save(update_fields=['password', 'is_first_login', 'updated_at'])
            update_session_auth_hash(request, user)
            User.objects.filter(pk=user.pk).update(current_session_key=request.session.session_key or '')
        else:
            old_session_key = user.current_session_key or ''
            user.current_session_key = ''
            user.save(update_fields=['password', 'is_first_login', 'current_session_key', 'updated_at'])
            if old_session_key:
                purge_session_key(old_session_key)
        _unlock_user_if_locked(user, by=request.user, request=request)
        log_action(request.user, 'set_password', target=user, request=request)
        force_note = ' (บังคับเปลี่ยนรหัสผ่านเมื่อ Login ครั้งถัดไป)' if user.is_first_login else ''
        messages.success(request, f'เปลี่ยนรหัสผ่านให้ {user.display_code} เรียบร้อย{force_note}')
    else:
        err_msg = ' '.join(e for errs in form.errors.values() for e in errs) or 'รหัสผ่านไม่ถูกต้อง'
        messages.error(request, err_msg)
    return _safe_redirect_next(request, fallback_url)


# =============================================================================
# Import / คำนวณระดับชั้น
# =============================================================================
@admin_required
def import_students_view(request):
    form = ExcelUploadForm(request.POST or None, request.FILES or None)
    result = None
    preview = None
    if request.method == 'POST':
        action = request.POST.get('action', '')
        # กรณี 1: กดยืนยันนำเข้าจากหน้า Preview
        if action == 'confirm_import' and request.session.get('import_students_preview'):
            pdata = request.session.pop('import_students_preview')
            result = import_students_from_preview(pdata)
            log_action(request.user, 'import_students', target_model='User', new_value={
                'file': pdata.get('filename', ''), 'created': result['created'], 'updated': result['updated'],
                'errors': len(result['errors'])}, request=request)
            messages.success(request, f'Import สำเร็จ: เพิ่มใหม่ {result["created"]} คน, ทับข้อมูลเดิม {result["updated"]} คน')
        elif form.is_valid():
            uploaded = form.cleaned_data['file']
            if action == 'preview':
                try:
                    preview = preview_students(uploaded)
                    request.session['import_students_preview'] = {
                        'filename': uploaded.name,
                        'rows': preview['rows'],
                        'present_fields': preview.get('present_fields', []),
                    }
                except ValueError as e:
                    messages.error(request, str(e))
            else:
                try:
                    result = import_students(uploaded)
                except ValueError as e:
                    messages.error(request, str(e))
                else:
                    log_action(request.user, 'import_students', target_model='User', new_value={
                        'file': uploaded.name, 'created': result['created'],
                        'updated': result['updated'], 'errors': len(result['errors'])}, request=request)
                    messages.success(request, f'Import สำเร็จ: เพิ่มใหม่ {result["created"]} คน, '
                                              f'ทับข้อมูลเดิม {result["updated"]} คน')
    return render(request, 'admin/import.html', {
        'form': form, 'result': result, 'preview': preview,
        'title': 'Import ข้อมูลนักเรียน', 'columns': STUDENT_COLUMNS_TH, 'columns_en': STUDENT_COLUMNS,
        'template_url': 'composn:admin_template_students', 'supports_preview': True,
        'notes': [
            'Template มาตรฐานมี 7 คอลัมน์: รหัสสอบ, ชื่อ-นามสกุล, ระดับชั้น, โรงเรียน, วันเดือนปีเกิด, เบอร์โทรนักเรียน, เบอร์โทรผู้ปกครอง',
            'คอลัมน์ในไฟล์ที่นำเข้าสามารถเรียงลำดับแบบใดก็ได้ ระบบจะจับคู่คอลัมน์จากชื่อหัวตารางให้อัตโนมัติ และแจ้งเตือนหากพบคอลัมน์ไม่ตรงหรือไม่รู้จัก (หรือข้ามคอลัมน์ที่ไม่ได้ใช้)',
            'รองรับทั้งคอลัมน์ "ชื่อ-นามสกุล" ช่องเดียว และแบบแยก "ชื่อ" + "นามสกุล" รวมถึงรองรับวันเกิดรูปแบบ วว/ดด/ปปปป (พ.ศ./ค.ศ.) หรือวันที่ของ Excel',
            'นักเรียนที่นำเข้าด้วย รหัสสอบ จะเข้าสู่ระบบครั้งแรกผ่านแท็บ "นักเรียนใหม่ (รหัสสอบ)" ด้วย รหัสสอบ + วันเดือนปีเกิด + เบอร์โทรผู้ปกครอง เพื่อตั้งรหัสผ่านเอง',
            'หลังจากนำเข้าแล้ว ให้ไปที่เมนู นักเรียน > กำหนดรหัสค่าย 1 เพื่อเรียงลำดับตามรหัสสอบและกำหนดรหัสค่าย 1 ต่อไป',
            'ระบบคำนวณระดับชั้น +1 ถึง +5 ให้อัตโนมัติ และเติมคำว่า "โรงเรียน" นำหน้าชื่อโรงเรียนให้อัตโนมัติหากยังไม่มี (ยกเว้น สถาบัน / ศูนย์การเรียน / วิทยาลัย / มหาวิทยาลัย)',
        ],
    })


def _natural_exam_sort_key(user):
    s = (user.exam_code or user.camp1_code or '').upper()
    return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', s)]


@admin_required
def assign_camp1_codes_view(request):
    """กำหนดรหัสค่าย 1 ตามลำดับรหัสสอบ (น้อย -> มาก) พร้อม Preview, ยืนยัน และยกเลิก"""
    ScoreApproval, approved_years_set, _, _, year_locked_message = _lock_helpers()
    setting = SystemSetting.get()
    year_raw = request.POST.get('year') or request.GET.get('year') or str(setting.current_academic_year)
    try:
        year = int(year_raw)
    except (TypeError, ValueError):
        year = setting.current_academic_year
    center = (request.POST.get('center') or request.GET.get('center') or 'DS').strip().upper()
    if center not in ('DS', 'KM'):
        center = 'DS'

    yy = str(year)[-2:]
    prefix = f'{yy}{center}'
    approved_set = approved_years_set()
    is_year_approved = year in approved_set

    unassigned = list(
        User.objects.filter(role=User.ROLE_MEMBER, academic_year=year)
        .exclude(camp1_code__regex=CAMP_CODE_REGEX)
        .filter(Q(camp_center='') | Q(camp_center=center))
    )
    unassigned.sort(key=_natural_exam_sort_key)

    assigned_users = list(
        User.objects.filter(role=User.ROLE_MEMBER, camp1_code__regex=rf'^{prefix}\d{{2}}$')
        .order_by('camp1_code')
    )
    any_has_camp2 = any(bool(u.camp2_code) for u in assigned_users)

    existing_codes = set(
        User.objects.filter(camp1_code__startswith=prefix).values_list('camp1_code', flat=True)
    ) | set(
        User.objects.filter(camp2_code__startswith=prefix).values_list('camp2_code', flat=True)
    )
    used_nums = set()
    for c in existing_codes:
        m = re.match(rf'^{prefix}(\d+)$', (c or '').upper())
        if m:
            used_nums.add(int(m.group(1)))

    preview_rows = []
    next_num = 1
    overflow = False
    for u in unassigned:
        while next_num in used_nums:
            next_num += 1
        if next_num > 99:
            overflow = True
            break
        used_nums.add(next_num)
        preview_rows.append({'user': u, 'proposed_code': f'{prefix}{next_num:02d}'})
        next_num += 1

    if overflow:
        messages.warning(
            request,
            f'จำนวนนักเรียนเกินขีดจำกัดรหัส 2 หลัก ({prefix}01-{prefix}99) กรุณาตรวจสอบรายการหรือแบ่งศูนย์',
        )

    if request.method == 'POST':
        action = request.POST.get('action', '')
        redirect_url = f"{reverse('composn:admin_assign_camp1')}?year={year}&center={center}"
        if action == 'confirm_assign':
            if is_year_approved:
                messages.error(request, year_locked_message(year))
                return redirect(redirect_url)
            if not preview_rows:
                messages.warning(request, 'ไม่มีนักเรียนที่รอกำหนดรหัสค่าย 1')
                return redirect(redirect_url)
            if overflow:
                messages.error(request, f'ไม่สามารถกำหนดได้ เนื่องจากลำดับรหัสเกิน {prefix}99')
                return redirect(redirect_url)
            changed = []
            with transaction.atomic():
                for row in preview_rows:
                    u = row['user']
                    old_c1 = u.camp1_code
                    u.camp1_code = row['proposed_code']
                    u.camp_center = center
                    u.academic_year = year
                    u.save(update_fields=['camp1_code', 'camp_center', 'academic_year', 'updated_at'])
                    changed.append({'id': u.pk, 'exam_code': u.exam_code, 'old': old_c1, 'new': u.camp1_code})
            log_action(request.user, 'assign_camp1_codes', target_model='User',
                       new_value={'year': year, 'center': center, 'count': len(changed), 'sample': changed[:20]},
                       request=request)
            messages.success(request, f'กำหนดรหัสค่าย 1 ศูนย์ {center} ปีการศึกษา {year} สำเร็จ {len(changed)} คน')
            return redirect(redirect_url)

        if action == 'cancel_assign':
            if is_year_approved:
                messages.error(request, year_locked_message(year))
                return redirect(redirect_url)
            if any_has_camp2:
                messages.error(request, 'ไม่สามารถยกเลิกการกำหนดรหัสค่าย 1 ได้ เนื่องจากมีนักเรียนที่มีรหัสค่าย 2 แล้ว')
                return redirect(redirect_url)
            admin_pw = request.POST.get('admin_password', '')
            if not admin_pw or not request.user.check_password(admin_pw):
                messages.error(request, 'รหัสผ่านผู้ดูแลระบบไม่ถูกต้อง ไม่สามารถยกเลิกรหัสค่าย 1 ได้')
                return redirect(redirect_url)
            taken = set(User.objects.values_list('camp1_code', flat=True))
            reverted = 0
            skipped_no_exam = 0
            with transaction.atomic():
                for u in assigned_users:
                    if not u.exam_code:
                        skipped_no_exam += 1
                        continue
                    taken.discard(u.camp1_code)
                    new_placeholder = _make_placeholder_camp1_code(u.exam_code, taken)
                    taken.add(new_placeholder)
                    u.camp1_code = new_placeholder
                    u.save(update_fields=['camp1_code', 'updated_at'])
                    reverted += 1
            if reverted:
                log_action(request.user, 'cancel_camp1_codes', target_model='User',
                           new_value={'year': year, 'center': center, 'reverted': reverted}, request=request)
                messages.success(request, f'ยกเลิกการกำหนดรหัสค่าย 1 ของศูนย์ {center} แล้ว {reverted} คน')
            if skipped_no_exam:
                messages.warning(request, f'ข้าม {skipped_no_exam} คนที่ไม่มีรหัสสอบ')
            return redirect(redirect_url)

    return render(request, 'admin/assign_camp1.html', {
        'year': year,
        'center': center,
        'academic_year_choices': get_academic_year_choices(),
        'preview_rows': preview_rows,
        'assigned_users': assigned_users,
        'is_year_approved': is_year_approved,
        'any_has_camp2': any_has_camp2,
    })


@admin_required
def template_students(request):
    lang = 'en' if request.GET.get('lang') == 'en' else 'th'
    wb = students_template_workbook(lang=lang)
    fname = 'template_students_en.xlsx' if lang == 'en' else 'ตัวอย่างไฟล์นำเข้านักเรียน.xlsx'
    return workbook_response(wb, fname)


@camp2_manager_required
def template_rights(request):
    lang = 'en' if request.GET.get('lang') == 'en' else 'th'
    wb = rights_template_workbook(lang=lang)
    fname = 'template_rights_en.xlsx' if lang == 'en' else 'ตัวอย่างไฟล์นำเข้าผู้ใช้สิทธิ์.xlsx'
    return workbook_response(wb, fname)


@camp2_manager_required
def import_rights_users_view(request):
    """นำเข้าผู้ใช้สิทธิ์ในปีการศึกษานั้น (เจ้าหน้าที่ค่าย 2 จัดการได้เฉพาะค่าย 2 · ปีที่ประกาศผลค่าย 1 แล้วล็อกเฉพาะค่าย 1)"""
    ScoreApproval, _, _, _, year_locked_message = _lock_helpers()
    is_c2 = _is_camp2_only(request)
    setting = SystemSetting.get()
    year_choices = get_academic_year_choices()
    raw_year = (request.POST.get('year') or request.GET.get('year') or '').strip()
    try:
        year = int(raw_year) if raw_year else int(setting.current_academic_year)
    except (TypeError, ValueError):
        year = int(setting.current_academic_year)
    if year not in year_choices:
        year_choices = sorted(set(list(year_choices) + [year]), reverse=True)
    is_year_approved = ScoreApproval.is_year_approved(year)
    if is_c2:
        active_camp = 2
        active_rr = (
            RightsRound.objects.filter(academic_year=year, camp_level=2, is_open=True).order_by('-opened_at').first()
            or RightsRound.objects.filter(academic_year=year, camp_level=2).order_by('-opened_at').first()
        )
    else:
        active_camp, active_rr = rights.get_active_camp_for_year(year)
        if is_year_approved and active_camp == 1 and request.GET.get('camp') == '2':
            active_camp = 2
            active_rr = RightsRound.objects.filter(academic_year=year, camp_level=2).order_by('-opened_at').first()
    is_camp1_locked = bool(is_year_approved and active_camp == 1)
    form = ExcelUploadForm(request.POST or None, request.FILES or None)
    preview = None
    result = None
    raw_codes = request.POST.get('raw_codes', '').strip() if request.method == 'POST' else ''

    if request.method == 'POST':
        if is_camp1_locked:
            messages.error(request, year_locked_message(year))
            return redirect(f"{reverse('composn:admin_import_rights')}?year={year}")
        action = request.POST.get('action', 'preview')
        if action == 'confirm_import':
            valid_codes = request.POST.getlist('valid_codes')
            if not valid_codes and request.session.get('import_rights_preview'):
                pdata = request.session.pop('import_rights_preview', {})
                if pdata.get('academic_year') in (None, year):
                    valid_codes = pdata.get('codes', [])
            else:
                request.session.pop('import_rights_preview', None)
            if valid_codes:
                try:
                    result = rights.import_camp1_rights(
                        valid_codes, request.user, academic_year=year,
                        camp_level=2 if is_c2 else active_camp, request=request,
                    )
                except rights.RightsError as e:
                    messages.error(request, str(e))
                else:
                    messages.success(
                        request,
                        f'นำเข้าผู้ใช้สิทธิ์ (ค่ายที่ {result["camp_level"]}) ปีการศึกษา {year} สำเร็จ {result["imported"]} คน',
                    )
            else:
                messages.warning(request, 'ไม่มีรายการรหัสที่ผ่านการตรวจสอบให้นำเข้า')
        else:
            code_items = []
            meta = None
            uploaded = request.FILES.get('file')
            try:
                if uploaded:
                    code_items, meta = read_rights_codes_with_meta(uploaded, preferred_camp=active_camp)
                elif raw_codes:
                    code_items, meta = parse_rights_pasted_text(raw_codes, preferred_camp=active_camp)
                else:
                    raise ValueError('กรุณาเลือกไฟล์ Excel/CSV หรือวางรหัสที่ต้องการตรวจสอบ')
                preview = rights.preview_camp1_rights_import(
                    code_items, academic_year=year, camp_level=2 if is_c2 else active_camp,
                )
                if meta is not None:
                    preview['matched_columns'] = meta.get('matched_columns', [])
                    preview['ignored_columns'] = meta.get('ignored_columns', [])
                    preview['has_header'] = meta.get('has_header', False)
                request.session['import_rights_preview'] = {
                    'codes': [r['camp1_code'] for r in preview['rows'] if r['valid']],
                    'academic_year': year,
                }
            except ValueError as e:
                messages.error(request, str(e))

    return render(request, 'admin/import_rights.html', {
        'form': form,
        'preview': preview,
        'result': result,
        'raw_codes': raw_codes,
        'year': year,
        'academic_year_choices': year_choices,
        'active_camp': active_camp,
        'active_rr': active_rr,
        'setting': setting,
        'is_year_approved': is_year_approved,
        'is_camp1_locked': is_camp1_locked,
        'is_camp2_staff': is_c2,
    })


@admin_required
def calculate_level(request):
    if request.method == 'POST':
        _, _, _, user_approved_years, _ = _lock_helpers()
        qs = User.objects.filter(role=User.ROLE_MEMBER)
        if request.POST.get('only_empty'):
            qs = qs.filter(year_plus_1='')
        ok, skipped_locked, unknown = 0, 0, []
        with transaction.atomic():
            for u in qs:
                if user_approved_years(u):
                    skipped_locked += 1
                    continue
                if levels.apply_levels(u):
                    ok += 1
                else:
                    unknown.append(u.camp1_code)
                u.save(update_fields=['current_level', 'year_plus_1', 'year_plus_2', 'year_plus_3',
                                      'year_plus_4', 'year_plus_5', 'updated_at'])
        log_action(request.user, 'calculate_level', target_model='User',
                   new_value={'calculated': ok, 'skipped_locked': skipped_locked, 'unknown': len(unknown)},
                   request=request)
        messages.success(request, f'คำนวณระดับชั้นเรียบร้อย {ok} คน')
        if skipped_locked:
            messages.info(request, f'ข้ามนักเรียนในปีการศึกษาที่อนุมัติประกาศผลแล้ว {skipped_locked} คน')
        if unknown:
            messages.warning(request, f'ไม่สามารถคำนวณได้ {len(unknown)} คน (ระดับชั้นปัจจุบันไม่ถูกต้อง/ว่าง): '
                                      + ', '.join(unknown[:30]) + (' ...' if len(unknown) > 30 else ''))
        return redirect('composn:admin_calculate_level')
    sample = User.objects.filter(role=User.ROLE_MEMBER).order_by('camp1_code')[:20]
    return render(request, 'admin/calculate_level.html', {
        'sample': sample,
        'current_year': SystemSetting.get().current_academic_year,
    })


# =============================================================================
# รอบใช้สิทธิ์ & การใช้สิทธิ์
# =============================================================================
def _save_rights_settings_post(request, setting):
    if _is_camp2_only(request):
        setting.exam_date_camp2 = request.POST.get('exam_date_camp2', '').strip()
        setting.save(update_fields=['exam_date_camp2'])
        log_action(request.user, 'update_settings', target=setting,
                   new_value={'exam_date_camp2': setting.exam_date_camp2}, request=request)
        messages.success(request, 'บันทึกข้อความแจ้งเตือนการใช้สิทธิ์ค่าย 2 เรียบร้อย')
        return
    setting.rights_warning_text = request.POST.get('rights_warning_text', '').strip()
    setting.exam_date_camp1 = request.POST.get('exam_date_camp1', '').strip()
    setting.exam_date_camp2 = request.POST.get('exam_date_camp2', '').strip()
    setting.display_title = request.POST.get('display_title', setting.display_title).strip()
    setting.save()
    log_action(request.user, 'update_settings', target=setting,
               new_value='ตั้งค่าการใช้สิทธิ์', request=request)
    messages.success(request, 'บันทึกการตั้งค่าการใช้สิทธิ์เรียบร้อย')


@camp2_manager_required
def rights_settings(request):
    """ตั้งค่าการใช้สิทธิ์ (รวมกับเปิด-ปิดการใช้สิทธิ์)"""
    setting = SystemSetting.get()
    if request.method == 'POST':
        _save_rights_settings_post(request, setting)
        return redirect('composn:admin_rounds')
    return rounds(request)


@camp2_manager_required
def rounds(request):
    is_c2 = _is_camp2_only(request)
    setting = SystemSetting.get()
    if request.method == 'POST' and request.POST.get('action') == 'save_rights_settings':
        _save_rights_settings_post(request, setting)
        return redirect('composn:admin_rounds')
    year = setting.current_academic_year
    auto_exam_camp1 = setting.get_auto_exam_date_camp1(year)
    if not is_c2 and not (setting.exam_date_camp1 or '').strip() and auto_exam_camp1:
        setting.exam_date_camp1 = auto_exam_camp1
        setting.save(update_fields=['exam_date_camp1'])
    ScoreApproval, approved_years_set, _, _, _ = _lock_helpers()
    is_year_approved = ScoreApproval.is_year_approved(year)
    default_camp = 2 if (is_c2 or is_year_approved) else 1
    form = OpenRoundForm(initial={'academic_year': year, 'camp_level': default_camp})
    qs = RightsRound.objects.filter(academic_year=year)
    if is_c2:
        qs = qs.filter(camp_level=2)
    qs = qs.annotate(
        confirmed=Count('use_records', filter=Q(use_records__is_used=True, use_records__is_deleted=False)),
        waived=Count('use_records', filter=Q(use_records__is_used=False, use_records__is_deleted=False)),
    ).order_by('-opened_at')
    return render(request, 'admin/rounds.html', {
        'form': form, 'page': _paginate(request, qs, 30), 'setting': setting,
        'auto_exam_camp1': auto_exam_camp1,
        'is_year_approved': is_year_approved,
        'approved_years': approved_years_set(),
        'is_camp2_staff': is_c2,
    })


@camp2_manager_required
@require_POST
def open_round(request):
    is_c2 = _is_camp2_only(request)
    setting = SystemSetting.get()
    post_data = request.POST.copy()
    post_data['academic_year'] = str(setting.current_academic_year)
    if is_c2 and str(post_data.get('camp_level', '2')).strip() != '2':
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    form = OpenRoundForm(post_data)
    if form.is_valid():
        if is_c2 and form.cleaned_data['camp_level'] != 2:
            raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
        try:
            rr = rights.open_round(
                form.cleaned_data['academic_year'], form.cleaned_data['camp_level'],
                request.user, form.cleaned_data['title'], request=request,
                scheduled_open_at=form.cleaned_data.get('scheduled_open_at'),
                scheduled_close_at=form.cleaned_data.get('scheduled_close_at'),
            )
        except rights.RightsError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f'เปิดรอบใช้สิทธิ์ค่าย {rr.camp_level} ปีการศึกษา {rr.academic_year} แล้ว')
            return redirect('composn:admin_round_detail', pk=rr.pk)
    else:
        messages.error(request, 'ข้อมูลไม่ถูกต้อง')
    return redirect('composn:admin_rounds')


@camp2_manager_required
@require_POST
def close_round(request, pk):
    rr = get_object_or_404(RightsRound, pk=pk)
    if _is_camp2_only(request) and rr.camp_level != 2:
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    try:
        waived, path = rights.close_round(rr, request.user, mark_waived=bool(request.POST.get('mark_waived')),
                                          request=request)
    except rights.RightsError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f'ปิดรอบเรียบร้อย บันทึกสละสิทธิ์ {waived} คน และสำรองข้อมูลไว้ที่ {path.name}')
    return _safe_redirect_next(request, 'composn:admin_round_detail', pk=pk)


@camp2_manager_required
@require_POST
def reopen_round(request, pk):
    """เปิดรอบที่เคยปิดไปแล้วขึ้นมาใหม่"""
    rr = get_object_or_404(RightsRound, pk=pk)
    if _is_camp2_only(request) and rr.camp_level != 2:
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    try:
        rights.reopen_round(rr, request.user, request=request)
    except rights.RightsError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f'เปิดรอบใช้สิทธิ์ค่าย {rr.camp_level} ปีการศึกษา {rr.academic_year} ใหม่อีกครั้งแล้ว')
    return _safe_redirect_next(request, 'composn:admin_round_detail', pk=pk)


@camp2_manager_required
@require_POST
def round_edit_schedule(request, pk):
    """แก้ไขชื่อรอบ และวันเวลาเปิด-ปิดการใช้สิทธิ์"""
    rr = get_object_or_404(RightsRound, pk=pk)
    if _is_camp2_only(request) and rr.camp_level != 2:
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    ScoreApproval, _, _, _, year_locked_message = _lock_helpers()
    if rr.camp_level == 1 and ScoreApproval.is_year_approved(rr.academic_year):
        messages.error(request, year_locked_message(rr.academic_year))
        return _safe_redirect_next(request, 'composn:admin_round_detail', pk=pk)
    s_open = _parse_dt_local(request.POST.get('scheduled_open_at'))
    s_close = _parse_dt_local(request.POST.get('scheduled_close_at'))
    if s_open and s_close and s_close <= s_open:
        messages.error(request, 'เวลาปิดอัตโนมัติต้องมากกว่าเวลาเปิดอัตโนมัติ')
        return _safe_redirect_next(request, 'composn:admin_round_detail', pk=pk)
    rr.title = request.POST.get('title', rr.title).strip()
    rr.scheduled_open_at = s_open
    rr.scheduled_close_at = s_close
    if request.POST.get('opened_at'):
        dt_open = _parse_dt_local(request.POST.get('opened_at'))
        if dt_open:
            rr.opened_at = dt_open
    if request.POST.get('closed_at'):
        dt_close = _parse_dt_local(request.POST.get('closed_at'))
        if dt_close:
            rr.closed_at = dt_close
    rr.save()
    log_action(request.user, 'update_settings', target=rr,
               new_value={'scheduled_open_at': str(rr.scheduled_open_at),
                          'scheduled_close_at': str(rr.scheduled_close_at)}, request=request)
    messages.success(request, 'บันทึกการแก้ไขวันเวลาเปิด-ปิดรอบเรียบร้อย')
    return _safe_redirect_next(request, 'composn:admin_round_detail', pk=pk)


@camp2_manager_required
def use_records_list(request):
    """หน้าแสดงรายชื่อผู้ใช้สิทธิ์ (เจ้าหน้าที่ค่าย 2 เห็นเฉพาะค่าย 2)"""
    is_c2 = _is_camp2_only(request)
    setting = SystemSetting.get()
    year_req = request.GET.get('year', '').strip()
    try:
        year_int = int(year_req) if year_req else int(setting.current_academic_year)
    except (ValueError, TypeError):
        year_int = int(setting.current_academic_year)
    year = str(year_int)
    camp = '2' if is_c2 else request.GET.get('camp', '')
    center = request.GET.get('center', '')
    status = request.GET.get('status', 'used')
    q = request.GET.get('q', '').strip()

    vis = rights.visible_rights_camps_for_display(year_int)
    visible_camps = vis['visible_camps']
    base_qs = UseRecord.objects.filter(academic_year=year_int, camp_level__in=visible_camps) if visible_camps else UseRecord.objects.none()
    if is_c2:
        base_qs = base_qs.filter(camp_level=2)
    if center in ('DS', 'KM'):
        base_qs = base_qs.filter(center_snapshot=center)
    stats = base_qs.aggregate(
        total=Count('id', filter=Q(is_used=True)),
        camp1=Count('id', filter=Q(is_used=True, camp_level=1)),
        camp2=Count('id', filter=Q(is_used=True, camp_level=2)),
        waived=Count('id', filter=Q(is_used=False)),
    )
    yy = f'{year_int % 100:02d}'
    members_qs = User.objects.filter(role=User.ROLE_MEMBER, is_active=True).filter(
        Q(camp1_code__istartswith=yy) | Q(academic_year=year_int)
    )
    if center in ('DS', 'KM'):
        members_qs = members_qs.filter(camp_center=center)
    open_rounds = RightsRound.objects.filter(is_open=True, academic_year=year_int, camp_level__in=visible_camps) if visible_camps else RightsRound.objects.none()
    if is_c2:
        open_rounds = open_rounds.filter(camp_level=2)
    open_rounds = list(open_rounds)

    qs = UseRecord.objects.select_related('user', 'rights_round').filter(academic_year=year_int, camp_level__in=visible_camps) if visible_camps else UseRecord.objects.none()
    if camp in ('1', '2'):
        qs = qs.filter(camp_level=int(camp))
    if center in ('DS', 'KM'):
        qs = qs.filter(center_snapshot=center)
    if status == 'used':
        qs = qs.filter(is_used=True)
    elif status == 'waived':
        qs = qs.filter(is_used=False)
    if q:
        qs = qs.filter(Q(rights_code__icontains=q) | Q(user__camp1_code__icontains=q) |
                       Q(user__camp2_code__icontains=q) | Q(full_name_snapshot__icontains=q) |
                       Q(school_snapshot__icontains=q))
    qs = qs.order_by('-academic_year', 'camp_level', '-is_used', 'rights_code')

    if request.GET.get('export') == 'xlsx':
        wb = build_workbook([(f'ใช้สิทธิ์_{year or "ทั้งหมด"}', USE_RECORD_HEADERS, use_record_rows(qs))])
        log_action(
            request.user, 'export', target_model='UseRecord',
            new_value={'year': year_int, 'camp': camp, 'center': center, 'status': status}, request=request,
        )
        return workbook_response(wb, f'รายชื่อผู้ใช้สิทธิ์{"ค่าย2" if is_c2 else ""}_{year or "ทั้งหมด"}.xlsx')

    return render(request, 'admin/use_records.html', {
        'page': _paginate(request, qs, 50),
        'year': year, 'camp': camp, 'center': center, 'status': status, 'q': q,
        'stats': stats, 'member_total': members_qs.count(), 'open_rounds': open_rounds,
        'setting': setting,
        'is_camp2_staff': is_c2,
        'camp1_hidden': vis['camp1_hidden'],
        'camp2_hidden': vis['camp2_hidden'],
        'visible_camps': visible_camps,
    })


@admin_required
@require_POST
def archive_record_delete(request, pk):
    """ลบประวัติการใช้สิทธิ์แต่ละครั้ง (ARCHIVE_RECORD) และ USE_RECORD ที่ผูกกัน"""
    arc = get_object_or_404(ArchiveRecord, pk=pk)
    uid = arc.user_id
    ScoreApproval, _, _, _, year_locked_message = _lock_helpers()
    if arc.camp_level == 1 and ScoreApproval.is_year_approved(arc.academic_year):
        messages.error(request, year_locked_message(arc.academic_year))
        return _safe_redirect_next(request, 'composn:admin_user_detail', pk=uid)
    with transaction.atomic():
        if arc.use_record_id:
            UseRecord.objects.filter(pk=arc.use_record_id).delete(user=request.user)
        arc.delete(user=request.user)
    log_action(request.user, 'delete_use_record', target=arc,
               old_value={'rights_code': arc.rights_code, 'year': arc.academic_year}, request=request)
    messages.success(request, f'ลบประวัติการใช้สิทธิ์ {arc.rights_code} (ปี {arc.academic_year}) เรียบร้อย')
    return _safe_redirect_next(request, 'composn:admin_user_detail', pk=uid)


@camp2_manager_required
def round_detail(request, pk):
    rr = get_object_or_404(RightsRound, pk=pk)
    if _is_camp2_only(request) and rr.camp_level != 2:
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    qs = rr.use_records.select_related('user').order_by('-is_used', 'rights_code', 'user__camp1_code')
    if request.GET.get('export') == 'xlsx':
        log_action(request.user, 'export', target=rr, new_value='รายงานรอบใช้สิทธิ์', request=request)
        wb = build_workbook([(f'ค่าย{rr.camp_level}_{rr.academic_year}', USE_RECORD_HEADERS, use_record_rows(qs))])
        return workbook_response(wb, f'รายงานใช้สิทธิ์ค่าย{rr.camp_level}_ปีการศึกษา{rr.academic_year}.xlsx')
    pending = rights.eligible_unconfirmed_users(rr) if rr.is_open else []
    return render(request, 'admin/round_detail.html', {'rr': rr, 'records': qs, 'pending': pending})


@camp2_manager_required
def year_report(request):
    """ดาวน์โหลดรายงาน Excel ทั้งปีการศึกษา (เจ้าหน้าที่ค่าย 2 เฉพาะค่าย 2)"""
    try:
        year = int(request.GET.get('year') or SystemSetting.get().current_academic_year)
    except (TypeError, ValueError):
        year = SystemSetting.get().current_academic_year
    camp_raw = '2' if _is_camp2_only(request) else request.GET.get('camp')
    if camp_raw in ('1', '2'):
        camp = int(camp_raw)
        qs = use_records_queryset(year, camp)
        sheet_title = f'ค่าย{camp}_{year}'
        fname = f'ใช้สิทธิ์ค่าย{camp}_ปีการศึกษา{year}.xlsx'
    else:
        qs = UseRecord.objects.filter(academic_year=year).select_related('user').order_by(
            'camp_level', '-is_used', 'rights_code', 'user__camp1_code'
        )
        sheet_title = f'ใช้สิทธิ์_{year}'
        fname = f'ใช้สิทธิ์_ปีการศึกษา{year}.xlsx'
    log_action(request.user, 'export', target_model='UseRecord', new_value={'year': year}, request=request)
    wb = build_workbook([(sheet_title, USE_RECORD_HEADERS, use_record_rows(qs))])
    return workbook_response(wb, fname)


@camp2_manager_required
@require_POST
def use_record_delete(request, pk):
    rec = get_object_or_404(UseRecord, pk=pk)
    if _is_camp2_only(request) and rec.camp_level != 2:
        raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถจัดการได้เฉพาะรายการใช้สิทธิ์ค่าย 2 เท่านั้น')
    ScoreApproval, _, _, _, year_locked_message = _lock_helpers()
    if rec.camp_level == 1 and ScoreApproval.is_year_approved(rec.academic_year):
        messages.error(request, year_locked_message(rec.academic_year))
        return _safe_redirect_next(request, 'composn:admin_rounds')
    with transaction.atomic():
        ArchiveRecord.objects.filter(use_record=rec).delete(user=request.user)
        rec.delete(user=request.user)
    log_action(request.user, 'delete_use_record', target=rec, old_value={
        'rights_code': rec.rights_code, 'user': rec.user.camp1_code, 'year': rec.academic_year}, request=request)
    messages.success(request, f'ลบ (Soft Delete) บันทึก {rec.rights_code or "สละสิทธิ์"} ของ '
                              f'{rec.user.camp1_code} แล้ว')
    return _safe_redirect_next(request, 'composn:admin_rounds')


# =============================================================================
# คำขอแก้ไขชื่อโรงเรียน
# =============================================================================
@admin_required
def school_requests(request):
    if request.method == 'POST':
        req_type = (request.POST.get('req_type') or 'school').strip()
        action = request.POST.get('action')
        note = request.POST.get('admin_note', '').strip()
        if req_type == 'level':
            req = get_object_or_404(LevelChangeRequest, pk=request.POST.get('id'))
            if action in ('approve', 'reject') and req.status == LevelChangeRequest.STATUS_PENDING:
                req.reviewed_by = request.user
                req.reviewed_at = timezone.now()
                req.admin_note = note
                if action == 'approve':
                    try:
                        levels.apply_level_for_year(req.user, req.academic_year, req.new_level)
                    except ValueError as e:
                        messages.error(request, str(e))
                        return redirect(request.get_full_path())
                    req.user.save(update_fields=[
                        'current_level', 'year_plus_1', 'year_plus_2',
                        'year_plus_3', 'year_plus_4', 'year_plus_5', 'updated_at',
                    ])
                    ScoreApproval, *_ = _lock_helpers()
                    if not ScoreApproval.is_year_approved(req.academic_year):
                        UseRecord.objects.filter(user=req.user, academic_year=req.academic_year).update(
                            grade_level=req.new_level,
                        )
                    req.status = LevelChangeRequest.STATUS_APPROVED
                    log_action(
                        request.user, 'level_approve', target=req.user,
                        old_value={'academic_year': req.academic_year, 'level': req.old_level},
                        new_value={'academic_year': req.academic_year, 'level': req.new_level},
                        request=request,
                    )
                    messages.success(request, f'อนุมัติระดับชั้น ({req.new_level}) ของ {req.user.camp1_code} แล้ว')
                else:
                    req.status = LevelChangeRequest.STATUS_REJECTED
                    log_action(request.user, 'level_reject', target=req, new_value=note, request=request)
                    messages.success(request, 'บันทึกไม่อนุมัติแล้ว')
                req.save()
            elif action == 'clear':
                req.is_cleared = True
                req.save(update_fields=['is_cleared'])
                log_action(request.user, 'level_clear', target=req, request=request)
                messages.success(request, 'เคลียร์สถานะแล้ว ผู้ใช้สามารถส่งคำขอใหม่ได้')
            return redirect(request.get_full_path())

        req = get_object_or_404(SchoolChangeRequest, pk=request.POST.get('id'))
        if action in ('approve', 'reject') and req.status == SchoolChangeRequest.STATUS_PENDING:
            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.admin_note = note
            if action == 'approve':
                user = req.user
                _, _, _, user_approved_years, _ = _lock_helpers()
                locked_yrs = user_approved_years(user)
                if locked_yrs:
                    messages.error(request, f'ผู้ใช้มีข้อมูลในปีการศึกษา {locked_yrs[0]} ที่อนุมัติประกาศผลแล้ว ไม่สามารถแก้ไขชื่อโรงเรียนได้')
                    return redirect(request.get_full_path())
                old = user.school_name
                user.school_name = req.new_school_name
                user.save(update_fields=['school_name', 'updated_at'])
                req.status = SchoolChangeRequest.STATUS_APPROVED
                log_action(request.user, 'school_approve', target=user, old_value={'school_name': old},
                           new_value={'school_name': user.school_name}, request=request)
                messages.success(request, f'อนุมัติชื่อโรงเรียนของ {user.camp1_code} แล้ว')
            else:
                req.status = SchoolChangeRequest.STATUS_REJECTED
                log_action(request.user, 'school_reject', target=req, new_value=note, request=request)
                messages.success(request, 'บันทึกไม่อนุมัติแล้ว')
            req.save()
        elif action == 'clear':
            req.is_cleared = True
            req.save(update_fields=['is_cleared'])
            log_action(request.user, 'school_clear', target=req, request=request)
            messages.success(request, 'เคลียร์สถานะแล้ว ผู้ใช้สามารถส่งคำขอใหม่ได้')
        return redirect(request.get_full_path())
    status = request.GET.get('status', 'open')
    kind = request.GET.get('kind', 'all')
    if kind not in ('all', 'school', 'level'):
        kind = 'all'
    combined = []
    if kind in ('all', 'school'):
        sq = SchoolChangeRequest.objects.select_related('user', 'reviewed_by')
        if status == 'open':
            sq = sq.filter(is_cleared=False)
        elif status in ('pending', 'approved', 'rejected'):
            sq = sq.filter(status=status)
        for r in sq:
            r.req_type = 'school'
            r.old_val = r.old_school_name
            r.new_val = r.new_school_name
            combined.append(r)
    if kind in ('all', 'level'):
        lq = LevelChangeRequest.objects.select_related('user', 'reviewed_by')
        if status == 'open':
            lq = lq.filter(is_cleared=False)
        elif status in ('pending', 'approved', 'rejected'):
            lq = lq.filter(status=status)
        for r in lq:
            r.req_type = 'level'
            r.old_val = r.old_level
            r.new_val = r.new_level
            combined.append(r)
    combined.sort(key=lambda r: (r.is_cleared, -r.created_at.timestamp()))
    return render(request, 'admin/school_requests.html', {
        'page': _paginate(request, combined),
        'status': status,
        'kind': kind,
    })


# =============================================================================
# ตั้งค่าระบบ
# =============================================================================
def handle_add_academic_year_post(request, setting):
    """ตรวจสอบและเพิ่มปีการศึกษาใหม่เข้าระบบ ใช้ร่วมกันระหว่างหน้าตั้งค่าปีการศึกษาและ API เดิม"""
    raw_year = (request.POST.get('new_academic_year') or '').strip()
    set_as_current = request.POST.get('set_as_current') in ('1', 'true', 'on', 'yes')
    try:
        new_year = int(raw_year)
    except (TypeError, ValueError):
        messages.error(request, 'กรุณาระบุปีการศึกษา (พ.ศ.) เป็นตัวเลข 4 หลัก')
        return False
    if not (MIN_ACADEMIC_YEAR <= new_year <= MAX_ACADEMIC_YEAR):
        messages.error(request, f'ปีการศึกษาต้องอยู่ระหว่าง พ.ศ. {MIN_ACADEMIC_YEAR} ถึง {MAX_ACADEMIC_YEAR}')
        return False
    existing_years = set(get_academic_year_choices(setting.current_academic_year, setting=setting))
    if new_year in existing_years:
        messages.warning(request, f'ปีการศึกษา {new_year} มีอยู่ในระบบแล้ว กรุณาเลือกจากรายการด้านล่าง')
        return False
    before_year = setting.current_academic_year
    setting.add_academic_year(new_year)
    if set_as_current:
        setting.current_academic_year = new_year
    setting.save()
    log_action(
        request.user, 'update_settings', target=setting,
        old_value={'current_academic_year': before_year},
        new_value={
            'add_academic_year': new_year,
            'current_academic_year': setting.current_academic_year,
            'set_as_current': set_as_current,
        },
        request=request,
    )
    auto_res = year_archive.trigger_new_year_auto_backups(new_year, actor=request.user, request=request)
    auto_note = ' และเริ่มสำรองข้อมูลทั้งหมดอัตโนมัติในบันทึกสำรองแล้ว' if (
        auto_res.get('full_backup_file') or auto_res.get('year_archives')
    ) else ''
    if set_as_current:
        messages.success(
            request,
            f'เพิ่มปีการศึกษา {new_year} และสลับเป็นปีการศึกษาปัจจุบันเรียบร้อยแล้ว '
            f'สามารถเริ่มนำเข้านักเรียน ตั้งวันอบรม และกำหนดคะแนนของปี {new_year} ได้ทันที{auto_note}',
        )
    else:
        messages.success(
            request,
            f'เพิ่มปีการศึกษา {new_year} เข้าระบบเรียบร้อยแล้ว สามารถเลือกใช้งานจากตัวเลือกปีการศึกษาได้ทันที{auto_note}',
        )
    return True


def _apply_setting_logo_uploads(setting, request):
    logo_fields_list = (
        'login_logo', 'logo_school', 'logo_posn', 'logo_center',
        'logo_kmitl', 'logo_obec', 'logo_garuda', 'site_favicon',
    )
    for img_field, clear_key in (
        ('login_logo', 'clear_login_logo'),
        ('logo_school', 'clear_logo_school'),
        ('logo_posn', 'clear_logo_posn'),
        ('logo_center', 'clear_logo_center'),
        ('logo_kmitl', 'clear_logo_kmitl'),
        ('logo_obec', 'clear_logo_obec'),
        ('logo_garuda', 'clear_logo_garuda'),
        ('site_favicon', 'clear_site_favicon'),
    ):
        if img_field in request.FILES or request.POST.get(clear_key):
            old_fld = getattr(setting, img_field, None)
            old_name = getattr(old_fld, 'name', '') if old_fld else ''
            if old_name:
                still_used = any(
                    f != img_field and getattr(getattr(setting, f, None), 'name', '') == old_name
                    for f in logo_fields_list
                )
                if not still_used:
                    try:
                        old_fld.storage.delete(old_name)
                    except Exception:
                        pass
            if img_field in request.FILES:
                try:
                    setattr(
                        setting, img_field,
                        process_logo_upload(request.FILES[img_field], is_favicon=(img_field == 'site_favicon')),
                    )
                except ValueError as e:
                    messages.error(request, f'ไม่สามารถอัปโหลดรูปภาพ ({img_field}): {e}')
            else:
                setattr(setting, img_field, None)


@admin_required
def system_settings(request):
    from food.models import WarningColor
    ScoreApproval, _, _, _, _ = _lock_helpers()
    setting = SystemSetting.get()
    old_year = setting.current_academic_year
    old_max_abs = setting.max_absences
    old_max_qual = setting.max_qualified_count
    current_year_approved = ScoreApproval.is_year_approved(old_year)
    if request.method == 'POST' and request.POST.get('action') == 'add_academic_year':
        handle_add_academic_year_post(request, setting)
        return redirect('composn:admin_settings')
    if request.method == 'POST' and request.POST.get('action') == 'make_logos_transparent':
        converted = convert_existing_setting_logos_to_transparent(setting)
        log_action(request.user, 'update_settings', target=setting,
                   new_value={'make_logos_transparent': converted}, request=request)
        if converted:
            messages.success(request, f'แปลงพื้นหลังรูปตราสัญลักษณ์ให้โปร่งใสเรียบร้อยแล้ว ({len(converted)} รูป)')
        else:
            messages.success(request, 'รูปตราสัญลักษณ์ทั้งหมดมีพื้นหลังโปร่งใสอยู่แล้ว')
        return redirect('composn:admin_settings')
    if request.method == 'POST' and request.POST.get('action') == 'save_all_settings':
        # 1. บันทึกตั้งค่าหลัก (SystemSettingForm + fallback ฟิลด์พื้นฐาน)
        form = SystemSettingForm(request.POST, instance=setting)
        if form.is_valid():
            setting = form.save(commit=False)
        else:
            submitted_errors = [
                f'{form.fields[fname].label or fname}: {" ".join(errs)}'
                for fname, errs in form.errors.items()
                if fname in request.POST and fname in form.fields
            ]
            if submitted_errors:
                messages.warning(request, 'ค่าที่กรอกบางส่วนไม่ถูกต้อง: ' + ' | '.join(submitted_errors[:5]))
            if 'site_title' in request.POST and request.POST.get('site_title', '').strip():
                setting.site_title = request.POST.get('site_title').strip()
            if 'site_title_line2' in request.POST:
                setting.site_title_line2 = request.POST.get('site_title_line2', '').strip()
            if 'display_title' in request.POST and request.POST.get('display_title', '').strip():
                setting.display_title = request.POST.get('display_title').strip()
            try:
                if 'auto_logout_minutes' in request.POST and request.POST.get('auto_logout_minutes', '').strip() != '':
                    setting.auto_logout_minutes = max(0, min(1440, int(request.POST.get('auto_logout_minutes'))))
            except ValueError:
                pass
            if 'editable_fields' in request.POST:
                setting.set_editable_fields(request.POST.getlist('editable_fields'))
        # รองรับพารามิเตอร์ปีการศึกษา/สิทธิ์/จำนวนขาดสูงสุด หากมีการส่งมาโดยตรงเพื่อความเข้ากันได้ย้อนหลัง
        try:
            if request.POST.get('current_academic_year'):
                req_year = int(request.POST.get('current_academic_year'))
                allowed_years = set(get_academic_year_choices(setting.current_academic_year, setting=setting))
                if req_year in allowed_years:
                    setting.current_academic_year = req_year
                else:
                    messages.warning(
                        request,
                        f'ปีการศึกษา {req_year} ยังไม่มีในระบบ กรุณากดปุ่ม "เพิ่มปีการศึกษา" ก่อนเลือกใช้งาน',
                    )
        except ValueError:
            pass
        try:
            if request.POST.get('max_rights'):
                setting.max_rights = max(1, int(request.POST.get('max_rights')))
        except ValueError:
            pass
        try:
            if request.POST.get('max_absences'):
                setting.max_absences = max(1, int(request.POST.get('max_absences')))
        except ValueError:
            pass
        # 2. บันทึกสีและหน้า Login
        hex_color_fields = {
            'color_monday', 'color_tuesday', 'color_wednesday', 'color_thursday',
            'color_friday', 'color_saturday', 'color_sunday',
            'member_theme_primary', 'member_theme_gradient',
            'staff_theme_primary', 'staff_theme_gradient',
            'camp2_staff_theme_primary', 'camp2_staff_theme_gradient',
            'login_bg_color1', 'login_bg_color2', 'login_bg_color3',
            'login_btn_color1', 'login_btn_color2',
        }
        extra_text_fields = list(hex_color_fields) + [
            'login_subtitle',
            'announcement_school_name', 'announcement_center_name',
            'announcement_director_name', 'announcement_director_position',
            'announcement_date_text', 'announcement_title', 'announcement_note',
        ]
        for f in extra_text_fields:
            if f in request.POST:
                val = request.POST.get(f, '').strip()
                if f in hex_color_fields and not re.match(r'^#[0-9a-fA-F]{6}$', val):
                    continue
                setattr(setting, f, val)
        if 'max_qualified_count' in request.POST:
            try:
                setting.max_qualified_count = max(0, int(request.POST.get('max_qualified_count')))
            except (ValueError, TypeError):
                pass
        if 'editable_fields' in request.POST:
            setting.set_editable_fields(request.POST.getlist('editable_fields'))
        _apply_setting_logo_uploads(setting, request)
        if current_year_approved and int(setting.current_academic_year) == int(old_year):
            if int(setting.max_absences) != int(old_max_abs) or int(setting.max_qualified_count) != int(old_max_qual):
                setting.max_absences = old_max_abs
                setting.max_qualified_count = old_max_qual
                messages.warning(
                    request,
                    f'ปีการศึกษา {old_year} อนุมัติประกาศผลแล้ว ไม่สามารถเปลี่ยนจำนวนครั้งขาดอบรมสูงสุดหรือจำนวนผู้ผ่านการคัดเลือกได้ (คงค่าเดิมไว้)',
                )
        setting.save()
        from food.models import AcademicYearConfig
        AcademicYearConfig.sync_for_year(
            setting.current_academic_year,
            max_absences=setting.max_absences,
            max_qualified_count=setting.max_qualified_count,
        )
        for c in WarningColor.objects.all():
            cid = str(c.pk)
            if f'color_name_{cid}' in request.POST:
                cname = request.POST.get(f'color_name_{cid}', '').strip()
                ccode = request.POST.get(f'color_code_{cid}', c.color).strip()
                try:
                    cmin = max(1, int(request.POST.get(f'color_min_{cid}') or c.min_absences))
                except (ValueError, TypeError):
                    cmin = c.min_absences
                if cname:
                    c.name = cname
                if re.match(r'^#[0-9a-fA-F]{6}$', ccode):
                    c.color = ccode
                c.min_absences = cmin
                c.save()

        log_action(request.user, 'update_settings', target=setting, new_value='บันทึกการตั้งค่าระบบทั้งหมด',
                   request=request)
        if int(setting.current_academic_year) != int(old_year):
            year_archive.trigger_new_year_auto_backups(
                setting.current_academic_year, actor=request.user, request=request,
            )
            messages.info(
                request,
                f'ระบบได้เริ่มสำรองข้อมูลทั้งหมดอัตโนมัติในบันทึกสำรองเนื่องจากการสลับปีการศึกษาเป็น {setting.current_academic_year}',
            )
        messages.success(request, 'บันทึกการตั้งค่าระบบทั้งหมดเรียบร้อย')
        return redirect('composn:admin_settings')

    if request.method == 'POST' and request.POST.get('action') == 'save_theme':
        color_fields = [
            'color_monday', 'color_tuesday', 'color_wednesday', 'color_thursday',
            'color_friday', 'color_saturday', 'color_sunday',
            'member_theme_primary', 'member_theme_gradient',
            'staff_theme_primary', 'staff_theme_gradient',
            'camp2_staff_theme_primary', 'camp2_staff_theme_gradient',
            'login_subtitle', 'login_bg_color1', 'login_bg_color2', 'login_bg_color3',
            'login_btn_color1', 'login_btn_color2',
        ]
        for f in color_fields:
            if f in request.POST:
                val = request.POST.get(f, '').strip()
                if f != 'login_subtitle' and not re.match(r'^#[0-9a-fA-F]{6}$', val):
                    continue
                setattr(setting, f, val)
        _apply_setting_logo_uploads(setting, request)
        setting.save()
        log_action(request.user, 'update_settings', target=setting, new_value='อัปเดตโทนสีและหน้า Login',
                   request=request)
        messages.success(request, 'บันทึกการตั้งค่าโทนสีและหน้าเข้าสู่ระบบเรียบร้อย')
        return redirect('composn:admin_settings')

    form = SystemSettingForm(request.POST or None, instance=setting)
    if request.method == 'POST' and form.is_valid():
        before = model_snapshot(SystemSetting.get(), ['current_academic_year', 'max_rights', 'max_absences',
                                                      'editable_profile_fields', 'site_title', 'site_title_line2',
                                                      'display_title'])
        obj = form.save(commit=False)
        if current_year_approved and int(obj.current_academic_year) == int(old_year):
            if int(obj.max_absences) != int(old_max_abs):
                obj.max_absences = old_max_abs
                messages.warning(
                    request,
                    f'ปีการศึกษา {old_year} อนุมัติประกาศผลแล้ว ไม่สามารถเปลี่ยนจำนวนครั้งขาดอบรมสูงสุดได้ (คงค่าเดิมไว้)',
                )
        obj.save()
        from food.models import AcademicYearConfig
        AcademicYearConfig.sync_for_year(
            obj.current_academic_year,
            max_absences=obj.max_absences,
        )
        old, new = diff_snapshot(before, model_snapshot(obj, list(before)))
        log_action(request.user, 'update_settings', target=obj, old_value=old, new_value=new, request=request)
        if int(obj.current_academic_year) != int(old_year):
            year_archive.trigger_new_year_auto_backups(
                obj.current_academic_year, actor=request.user, request=request,
            )
            messages.info(
                request,
                f'ระบบได้เริ่มสำรองข้อมูลทั้งหมดอัตโนมัติในบันทึกสำรองเนื่องจากการสลับปีการศึกษาเป็น {obj.current_academic_year}',
            )
        messages.success(request, 'บันทึกการตั้งค่าเรียบร้อย')
        return redirect('composn:admin_settings')
    available_years_desc = get_academic_year_choices(setting.current_academic_year, setting=setting)
    available_years_asc = sorted(available_years_desc)
    max_academic_year = max(available_years_asc) if available_years_asc else MIN_ACADEMIC_YEAR
    return render(request, 'admin/settings.html', {
        'form': form, 'setting': setting,
        'colors': WarningColor.objects.all(),
        'available_years_asc': available_years_asc,
        'min_academic_year': MIN_ACADEMIC_YEAR,
        'max_academic_year': max_academic_year,
        'next_academic_year': min(MAX_ACADEMIC_YEAR, max_academic_year + 1),
        'current_year_approved': current_year_approved,
    })


# =============================================================================
# Backup / Export
# =============================================================================
@admin_required
def backups(request):
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'delete_full_backup':
            p = safe_full_backup_path(request.POST.get('name', ''))
            if p:
                p.unlink()
                log_action(request.user, 'delete_backup', target_model='Backup', old_value=p.name, request=request)
                messages.success(request, f'ลบไฟล์สำรอง {p.name} แล้ว')
            else:
                messages.error(request, 'ไม่พบไฟล์สำรอง')
        elif action == 'full_backup':
            try:
                p = create_full_backup()
            except SystemBackupError as e:
                messages.error(request, str(e))
            else:
                log_action(request.user, 'full_backup', target_model='Backup',
                           new_value={'file': p.name}, request=request)
                messages.success(request, f'สำรองฐานข้อมูลและไฟล์แนบทั้งระบบเป็น {p.name} แล้ว')
        elif action == 'repair_health':
            try:
                res = repair_sqlite_and_clean_sessions()
            except SystemBackupError as e:
                messages.error(request, str(e))
            else:
                log_action(request.user, 'update_settings', target_model='SystemHealth',
                           new_value=res, request=request)
                if res['integrity_ok']:
                    messages.success(
                        request,
                        f'ซ่อมดัชนีฐานข้อมูลเรียบร้อย (Integrity: ปกติ · ล้าง Session หมดอายุ {res["sessions_deleted"]} รายการ)',
                    )
                else:
                    messages.warning(
                        request,
                        f'ดำเนินการแล้วแต่ยังพบปัญหาในฐานข้อมูล: {"; ".join(res["integrity_details"][:3])}',
                    )
        elif action == 'prune_backups':
            removed = prune_auto_backups()
            log_action(request.user, 'delete_backup', target_model='Backup',
                       new_value={'pruned': removed}, request=request)
            if removed:
                messages.success(request, f'ล้างไฟล์สำรองอัตโนมัติเก่าออกแล้ว {len(removed)} ไฟล์')
            else:
                messages.info(request, 'ไม่มีไฟล์สำรองอัตโนมัติเก่าที่ต้องล้าง')
        elif action in ('restore_upload', 'restore_existing'):
            if request.POST.get('confirm_restore') != '1':
                messages.error(request, 'กรุณาติ๊กยืนยันก่อนกู้คืนฐานข้อมูล')
            elif not request.user.check_password(request.POST.get('confirm_password', '')):
                messages.error(request, 'รหัสผ่านผู้ดูแลระบบไม่ถูกต้อง')
            elif action == 'restore_existing':
                source = safe_full_backup_path(request.POST.get('name', ''))
                if not source:
                    messages.error(request, 'ไม่พบไฟล์สำรองที่เลือก')
                else:
                    actor_code = request.user.camp1_code
                    try:
                        res = restore_full_backup(source)
                    except SystemBackupError as e:
                        messages.error(request, str(e))
                    else:
                        try:
                            actor = User.objects.filter(camp1_code=actor_code).first()
                            log_action(actor, 'restore_backup', target_model='Backup',
                                       new_value=res, request=request)
                        except Exception:
                            pass
                        media_msg = ' และไฟล์สื่อ (media)' if res['media_restored'] else ''
                        messages.success(
                            request,
                            f'กู้คืนฐานข้อมูล{media_msg}เรียบร้อยแล้ว '
                            f'(ผู้ใช้ {res["users_count"]} คน · สำรองข้อมูลเดิมไว้ที่ {res["pre_restore_file"]}) '
                            f'หากระบบออกจากระบบอัตโนมัติ กรุณาเข้าสู่ระบบใหม่ด้วยบัญชี Admin จากฐานข้อมูลที่กู้คืน',
                        )
            else:
                uploaded_files = request.FILES.getlist('backup_file')
                if not uploaded_files:
                    messages.error(request, 'กรุณาเลือกไฟล์สำรอง (.zip หรือ .sqlite3)')
                else:
                    kinds = [year_archive.classify_backup_upload(f) for f in uploaded_files]
                    if len(uploaded_files) == 1 and kinds[0] == 'full_db':
                        actor_code = request.user.camp1_code
                        try:
                            res = restore_full_backup(uploaded_files[0])
                        except SystemBackupError as e:
                            messages.error(request, str(e))
                        else:
                            try:
                                actor = User.objects.filter(camp1_code=actor_code).first()
                                log_action(actor, 'restore_backup', target_model='Backup',
                                           new_value=res, request=request)
                            except Exception:
                                pass
                            media_msg = ' และไฟล์สื่อ (media)' if res['media_restored'] else ''
                            messages.success(
                                request,
                                f'กู้คืนฐานข้อมูล{media_msg}เรียบร้อยแล้ว '
                                f'(ผู้ใช้ {res["users_count"]} คน · สำรองข้อมูลเดิมไว้ที่ {res["pre_restore_file"]}) '
                                f'หากระบบออกจากระบบอัตโนมัติ กรุณาเข้าสู่ระบบใหม่ด้วยบัญชี Admin จากฐานข้อมูลที่กู้คืน',
                            )
                    elif all(k == 'year_archive' for k in kinds):
                        try:
                            res = year_archive.restore_multiple_year_archives(uploaded_files)
                        except SystemBackupError as e:
                            messages.error(request, str(e))
                        else:
                            try:
                                actor = User.objects.filter(pk=request.user.pk).first()
                                log_action(actor, 'restore_backup', target_model='YearArchive',
                                           new_value={k: v for k, v in res.items() if k != 'counts'},
                                           request=request)
                            except Exception:
                                pass
                            years_text = ', '.join(str(y) for y in res['academic_years'])
                            messages.success(
                                request,
                                f'กู้คืนข้อมูลปีการศึกษา {years_text} ({res["files_count"]} ไฟล์) เรียบร้อยแล้ว: '
                                f'{res["objects_restored"]} รายการ (รวมข้อมูลการใช้สิทธิ์) · ไฟล์แนบ {res["media_restored"]} ไฟล์'
                                + (f' · ข้ามบัญชี Admin/Staff ที่มีอยู่ {res["skipped_staff_accounts"]} บัญชี'
                                   if res['skipped_staff_accounts'] else '')
                                + (f' · สำรองข้อมูลเดิมไว้ที่ {res["safety_backup"]}' if res['safety_backup'] else ''),
                            )
                    elif 'full_db' in kinds and len(uploaded_files) > 1:
                        messages.error(
                            request,
                            'ไฟล์สำรองทั้งระบบ (db.sqlite3) มีข้อมูลทุกปีรวมอยู่ในไฟล์เดียวแล้ว '
                            'กรุณาเลือกเพียง 1 ไฟล์ หรือเลือกเฉพาะไฟล์สำรองรายปี (.zip) หลายไฟล์พร้อมกัน',
                        )
                    else:
                        messages.error(
                            request,
                            'ไฟล์ที่อัปโหลดไม่ถูกต้อง กรุณาเลือกไฟล์สำรองทั้งระบบ (.zip/.sqlite3) 1 ไฟล์ '
                            'หรือไฟล์คลังข้อมูลรายปี (.zip) 1 ไฟล์ขึ้นไป',
                        )
        return redirect('composn:admin_backups')
    return render(request, 'admin/backups.html', {
        'full_backups': list_full_backups(),
        'sqlite_backup_supported': is_sqlite_backup_supported(),
        'year': SystemSetting.get().current_academic_year,
        'health': get_system_health_stats(),
    })


@camp2_manager_required
def backup_download(request, name):
    if _is_camp2_only(request):
        p = safe_backup_path(name)
        if not p or not RightsRound.objects.filter(camp_level=2, backup_file=p.name).exists():
            raise PermissionDenied('เจ้าหน้าที่ค่าย 2 สามารถดาวน์โหลดได้เฉพาะไฟล์สำรองรอบใช้สิทธิ์ค่าย 2 เท่านั้น')
    else:
        p = safe_backup_path(name) or safe_full_backup_path(name)
        if not p:
            raise Http404
    log_action(request.user, 'export', target_model='Backup', new_value={'backup_download': p.name}, request=request)
    return FileResponse(open(p, 'rb'), as_attachment=True, filename=p.name)


@admin_required
def exports(request):
    from food.models import Attendance
    kind = request.GET.get('kind')
    if kind == 'students':
        qs = User.objects.filter(role=User.ROLE_MEMBER).annotate(
            used_count=Count('archive_records', filter=Q(archive_records__is_deleted=False)))
        log_action(request.user, 'export', target_model='User', new_value='รายชื่อนักเรียนทั้งหมด', request=request)
        return workbook_response(students_workbook(qs), 'รายชื่อนักเรียนทั้งหมด.xlsx')
    if kind == 'history':
        code = request.GET.get('code', '').strip()
        user = User.objects.filter(Q(camp1_code__iexact=code) | Q(camp2_code__iexact=code)).first()
        if not user:
            messages.error(request, f'ไม่พบรหัส {code}')
            return redirect('composn:admin_exports')
        log_action(request.user, 'export', target=user, new_value='ประวัติการใช้สิทธิ์รายบุคคล', request=request)
        return workbook_response(history_workbook(user), f'ประวัติใช้สิทธิ์_{user.camp1_code}.xlsx')
    if kind == 'annual_summary':
        try:
            rep_year = int(request.GET.get('year') or SystemSetting.get().current_academic_year)
        except (TypeError, ValueError):
            rep_year = SystemSetting.get().current_academic_year
        log_action(request.user, 'export', target_model='AnnualSummary', new_value={'year': rep_year}, request=request)
        return workbook_response(annual_summary_workbook(rep_year), f'สรุปภาพรวมประจำปี_{rep_year}.xlsx')
    if kind == 'all_history':
        rows = [[a.user.camp1_code, a.user.get_full_name(), a.academic_year, a.camp_level, a.rights_code, a.used_at]
                for a in ArchiveRecord.objects.select_related('user').order_by('user__camp1_code', 'used_at')]
        wb = build_workbook([('ARCHIVE_RECORD', ['รหัสค่าย 1', 'ชื่อ-นามสกุล', 'ปีการศึกษา', 'ค่าย',
                                                 'รหัสใช้สิทธิ์', 'ใช้สิทธิ์เมื่อ'], rows)])
        log_action(request.user, 'export', target_model='ArchiveRecord', new_value='ประวัติทั้งหมด', request=request)
        return workbook_response(wb, 'ประวัติการใช้สิทธิ์ทั้งหมด.xlsx')
    if kind == 'absence_monthly':
        month = request.GET.get('month') or timezone.localdate().strftime('%Y-%m')
        try:
            y, m = [int(x) for x in month.split('-')]
            start = dt.date(y, m, 1)
        except ValueError:
            messages.error(request, 'เดือนไม่ถูกต้อง')
            return redirect('composn:admin_exports')
        end = dt.date(y + (m == 12), m % 12 + 1, 1)
        qs = Attendance.objects.filter(date__gte=start, date__lt=end).select_related('user')
        summary = {}
        for a in qs:
            s = summary.setdefault(a.user_id, {
                'user': a.user, 'present': 0, 'absent': 0, 'sick': 0, 'personal': 0, 'total_absent': 0, 'reasons': {},
            })
            if a.status in s:
                s[a.status] += 1
            if a.status in Attendance.ABSENT_STATUSES:
                s['total_absent'] += 1
                if a.reason:
                    s['reasons'][a.reason] = s['reasons'].get(a.reason, 0) + 1
        rows = [[s['user'].camp1_code, s['user'].get_full_name(), s['present'], s['absent'],
                 s['sick'], s['personal'], s['total_absent'],
                 ', '.join(f'{k} {v}' for k, v in s['reasons'].items())]
                for s in sorted(summary.values(), key=lambda x: x['user'].camp1_code)]
        detail = [[a.date, a.get_session_period_display(), a.user.camp1_code, a.user.get_full_name(),
                   a.get_status_display(), a.reason, a.note] for a in qs.order_by('date', 'session_period')]
        wb = build_workbook([
            (f'สรุป {month}', ['รหัสค่าย 1', 'ชื่อ-นามสกุล', 'เข้าอบรม', 'ขาดอบรม', 'ลาป่วย', 'ลากิจ', 'รวมขาดอบรม', 'เหตุผล'], rows),
            ('รายละเอียด', ['วันที่', 'ช่วง', 'รหัสค่าย 1', 'ชื่อ-นามสกุล', 'สถานะ', 'เหตุผล', 'หมายเหตุ'], detail),
        ])
        log_action(request.user, 'export', target_model='Attendance', new_value={'absence_monthly': month},
                   request=request)
        return workbook_response(wb, f'สรุปการขาดเรียน_{month}.xlsx')
    return render(request, 'admin/exports.html', {
        'month': timezone.localdate().strftime('%Y-%m'), 'year': SystemSetting.get().current_academic_year,
    })


# =============================================================================
# Audit Log / ถังขยะ
# =============================================================================
@admin_required
def audit_logs(request):
    from .security import get_active_lockouts, unlock_login
    if request.method == 'POST' and request.POST.get('action') == 'unlock_login':
        ltype = request.POST.get('lock_type', '').strip()
        lval = request.POST.get('lock_value', '').strip()
        if unlock_login(ltype, lval, by=request.user, request=request):
            messages.success(request, f'ปลดล็อกการเข้าสู่ระบบสำหรับ "{lval}" เรียบร้อยแล้ว')
        return redirect('composn:admin_audit_logs')
    qs = AuditLog.objects.select_related('user')
    q = request.GET.get('q', '').strip()
    action = request.GET.get('action', '')
    if q:
        qs = qs.filter(Q(user__camp1_code__icontains=q) | Q(new_value__icontains=q) | Q(old_value__icontains=q) |
                       Q(target_model__icontains=q) | Q(ip_address__icontains=q))
    if action:
        qs = qs.filter(action=action)
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'admin/audit_logs.html', {
        'page': _paginate(request, qs, 100), 'q': q, 'action': action, 'action_labels': ACTION_LABELS,
        'querystring': params.urlencode(), 'active_lockouts': get_active_lockouts(),
    })


def _trash_models():
    from food.models import Attendance, Score
    return {'use_record': UseRecord, 'archive_record': ArchiveRecord, 'attendance': Attendance, 'score': Score}


@admin_required
def trash(request):
    ScoreApproval, approved_years_set, _, _, year_locked_message = _lock_helpers()
    models_map = _trash_models()
    if request.method == 'POST':
        model = models_map.get(request.POST.get('model'))
        if model:
            obj = get_object_or_404(model.all_objects, pk=request.POST.get('id'), is_deleted=True)
            obj_year = obj.category.academic_year if model.__name__ == 'Score' else getattr(obj, 'academic_year', None)
            is_camp1_rights = model in (UseRecord, ArchiveRecord) and getattr(obj, 'camp_level', 1) == 1
            if obj_year and ScoreApproval.is_year_approved(obj_year) and (
                model not in (UseRecord, ArchiveRecord) or is_camp1_rights
            ):
                messages.error(request, year_locked_message(obj_year))
                return redirect(request.get_full_path())
            if model is ArchiveRecord and ArchiveRecord.objects.filter(
                user_id=obj.user_id, academic_year=obj.academic_year
            ).exists():
                messages.error(
                    request,
                    f'ไม่สามารถกู้คืนได้: มีประวัติการใช้สิทธิ์ปี {obj.academic_year} ของผู้ใช้นี้อยู่แล้วในระบบ',
                )
                return redirect(request.get_full_path())
            try:
                with transaction.atomic():
                    obj.restore()
                    if model is UseRecord:
                        ArchiveRecord.all_objects.filter(use_record=obj, is_deleted=True).update(
                            is_deleted=False, deleted_at=None, deleted_by=None)
            except Exception as e:  # เช่น ชน unique (มีรายการใหม่แทนแล้ว)
                messages.error(request, f'ไม่สามารถกู้คืนได้: มีข้อมูลที่ซ้ำกันอยู่แล้ว ({e.__class__.__name__})')
            else:
                log_action(request.user, 'restore_record', target=obj, request=request)
                messages.success(request, 'กู้คืนข้อมูลเรียบร้อย')
        return redirect(request.get_full_path())
    approved_set = approved_years_set()
    sections = []
    labels = {'use_record': 'USE_RECORD', 'archive_record': 'ARCHIVE_RECORD', 'attendance': 'เวลาเรียน',
              'score': 'คะแนน'}
    for key, model in models_map.items():
        qs = model.all_objects.filter(is_deleted=True).select_related('user', 'deleted_by')
        if key == 'score':
            qs = qs.select_related('category')
        items = list(qs.order_by('-deleted_at')[:200])
        for item in items:
            iy = item.category.academic_year if key == 'score' else getattr(item, 'academic_year', None)
            is_locked_camp = (key not in ('use_record', 'archive_record')) or (getattr(item, 'camp_level', 1) == 1)
            item.is_year_locked = bool(iy in approved_set and is_locked_camp)
        sections.append({'key': key, 'label': labels[key], 'items': items})
    return render(request, 'admin/trash.html', {'sections': sections})


ANNOUNCEMENT_TABS_META = [
    {
        'key': SiteAnnouncement.KEY_CAMP1_RULES,
        'tab_label': '1. ข้อกำหนดการเข้าค่าย 1',
        'icon': 'bi-file-earmark-text',
        'default_title': 'ประกาศข้อกำหนดการเข้าค่าย 1',
        'usage_desc': 'แสดงในเมนู "ข้อกำหนดการเข้าค่าย 1" ของนักเรียน (อ่านอย่างเดียว) และเด้งแจ้งเตือนเมื่อ Login ตั้งรหัสผ่านครั้งแรก · ซ่อนเมื่อได้รหัสค่าย 2',
    },
    {
        'key': SiteAnnouncement.KEY_THEORY_EXAM,
        'tab_label': '2. ข้อกำหนดการสอบทฤษฎี',
        'icon': 'bi-journal-check',
        'default_title': 'ประกาศข้อกำหนดการสอบทฤษฎี',
        'usage_desc': 'แสดงเป็นหน้าต่างแจ้งเตือนก่อนนักเรียนเข้าดูที่นั่งสอบทฤษฎีทุกครั้ง',
    },
    {
        'key': SiteAnnouncement.KEY_PRACTICE_EXAM,
        'tab_label': '3. ข้อกำหนดการสอบปฏิบัติ',
        'icon': 'bi-pc-display',
        'default_title': 'ประกาศข้อกำหนดการสอบปฏิบัติ',
        'usage_desc': 'แสดงเป็นหน้าต่างแจ้งเตือนก่อนนักเรียนเข้าดูที่นั่งสอบปฏิบัติทุกครั้ง',
    },
]
ANNOUNCEMENT_TABS_BY_KEY = {m['key']: m for m in ANNOUNCEMENT_TABS_META}


@admin_required
def announcements_manage(request):
    """จัดการประกาศ 3 แท็บ (ข้อกำหนดเข้าค่าย 1, สอบทฤษฎี, สอบปฏิบัติ)"""
    all_map = SiteAnnouncement.get_all_map()
    if request.method == 'POST':
        key = request.POST.get('key', '').strip()
        if key not in ANNOUNCEMENT_TABS_BY_KEY:
            messages.error(request, 'ไม่พบแท็บประกาศที่เลือก')
            return redirect('composn:admin_announcements')
        ann = all_map[key]
        title = (request.POST.get('title') or '').strip()[:200] or ANNOUNCEMENT_TABS_BY_KEY[key]['default_title']
        content_html = sanitize_announcement_html(request.POST.get('content_html', ''))
        is_active = request.POST.get('is_active') == '1'
        ann.title = title
        ann.content_html = content_html
        ann.is_active = is_active
        ann.updated_by = request.user
        ann.save()
        log_action(request.user, 'announcement_update', target=ann,
                   new_value={'key': key, 'title': title, 'is_active': is_active}, request=request)
        messages.success(request, f'บันทึก "{ANNOUNCEMENT_TABS_BY_KEY[key]["tab_label"]}" เรียบร้อยแล้ว')
        return redirect(f"{reverse('composn:admin_announcements')}?tab={key}")

    active_tab = request.GET.get('tab', SiteAnnouncement.KEY_CAMP1_RULES)
    if active_tab not in ANNOUNCEMENT_TABS_BY_KEY:
        active_tab = SiteAnnouncement.KEY_CAMP1_RULES

    tabs_data = [{**m, 'obj': all_map[m['key']]} for m in ANNOUNCEMENT_TABS_META]
    return render(request, 'admin/announcements_manage.html', {
        'tabs_data': tabs_data,
        'active_tab': active_tab,
        'current_tab_meta': ANNOUNCEMENT_TABS_BY_KEY[active_tab],
        'current_ann': all_map[active_tab],
    })


@admin_required
@require_POST
def announcement_upload_image(request):
    """อัปโหลดรูปภาพประกอบประกาศ (PNG/JPG/WEBP/GIF สูงสุด 5 MB)"""
    uploaded = request.FILES.get('image')
    if not uploaded:
        return JsonResponse({'ok': False, 'error': 'ไม่พบไฟล์รูปภาพ'}, status=400)
    if uploaded.size > 5 * 1024 * 1024:
        return JsonResponse({'ok': False, 'error': 'ขนาดรูปภาพต้องไม่เกิน 5 MB'}, status=400)
    ext_by_mime = {
        'image/png': '.png',
        'image/jpeg': '.jpg',
        'image/webp': '.webp',
        'image/gif': '.gif',
    }
    ext = ext_by_mime.get((uploaded.content_type or '').lower())
    if not ext:
        return JsonResponse({'ok': False, 'error': 'รองรับเฉพาะไฟล์ PNG, JPG, WEBP หรือ GIF'}, status=400)
    try:
        from PIL import Image
        uploaded.seek(0)
        img = Image.open(uploaded)
        img.verify()
        uploaded.seek(0)
    except Exception:
        return JsonResponse({'ok': False, 'error': 'ไฟล์รูปภาพไม่ถูกต้องหรือเสียหาย'}, status=400)

    rel_dir = 'announcements'
    save_dir = os.path.join(settings.MEDIA_ROOT, rel_dir)
    os.makedirs(save_dir, exist_ok=True)
    fname = f'{uuid.uuid4().hex}{ext}'
    full_path = os.path.join(save_dir, fname)
    with open(full_path, 'wb') as f:
        for chunk in uploaded.chunks():
            f.write(chunk)
    url = f'{settings.MEDIA_URL.rstrip("/")}/{rel_dir}/{fname}'
    return JsonResponse({'ok': True, 'url': url})
