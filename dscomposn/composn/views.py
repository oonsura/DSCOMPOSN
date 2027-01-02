"""
Views: Login / Logout / เปลี่ยนรหัสผ่าน / Member / Display สาธารณะ
"""
import re

from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import levels, rights
from .audit import diff_snapshot, get_client_ip, log_action, model_snapshot
from .context_processors import get_academic_year_choices
from .decorators import admin_required, member_required, role_required
from .excel import (USE_RECORD_HEADERS, build_workbook, history_workbook, use_record_rows,
                    workbook_response)
from .face_photo import FacePhotoError, process_and_validate_profile_photo
from .forms import (ChangePasswordForm, ExamLoginForm, FirstLoginSetPasswordForm, LevelRequestForm,
                    LoginForm, ProfileForm, SchoolRequestForm)
from .models import (LevelChangeRequest, RightsRound, SchoolChangeRequest, SiteAnnouncement,
                     SystemSetting, UseRecord, User)
from .roster import current_students_qs
from .security import check_login_lockout, normalize_username, should_log_login_blocked


# =============================================================================
# Auth
# =============================================================================
def _complete_login_session(request, user, backend=None, extra_audit=None):
    """ดำเนินการ Login พร้อมจำกัด 1 Session/บัญชี และบันทึก AuditLog"""
    if backend:
        login(request, user, backend=backend)
    else:
        login(request, user)
    if not request.session.session_key:
        request.session.save()
    new_key = request.session.session_key
    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        old_key = locked_user.current_session_key
        kicked_old = bool(old_key and old_key != new_key)
        if kicked_old:
            Session.objects.filter(session_key=old_key).delete()
        User.objects.filter(pk=user.pk).update(current_session_key=new_key)
    user.current_session_key = new_key
    request.session.pop('first_login_identity_confirmed', None)
    audit_payload = {'kicked_old_session': kicked_old}
    if extra_audit:
        audit_payload.update(extra_audit)
    log_action(user, 'login', target=user, request=request, new_value=audit_payload)


def login_view(request):
    if request.user.is_authenticated:
        return redirect('composn:home')
    setting = SystemSetting.get()
    exam_login_open = bool(getattr(setting, 'exam_login_open', True))
    active_tab = 'standard'
    form = LoginForm(request)
    exam_form = ExamLoginForm()

    if request.method == 'POST':
        login_mode = request.POST.get('login_mode', 'standard')
        client_ip = get_client_ip(request)

        if login_mode == 'exam':
            if not exam_login_open:
                messages.error(
                    request,
                    'ระบบปิดการเข้าสู่ระบบด้วยรหัสสอบชั่วคราว กรุณาเข้าสู่ระบบปกติหรือติดต่อผู้ดูแลระบบ',
                )
                return render(request, 'auth/login.html', {
                    'form': form, 'exam_form': exam_form, 'active_tab': 'standard',
                    'exam_login_open': exam_login_open,
                })
            active_tab = 'exam'
            raw_exam = request.POST.get('exam_code', '')
            uname_norm = normalize_username(raw_exam)
            lock = check_login_lockout(uname_norm, client_ip)
            if lock['locked']:
                if should_log_login_blocked(uname_norm, client_ip):
                    log_action(
                        None,
                        'login_blocked',
                        target_model='LoginLock',
                        new_value={
                            'username': uname_norm,
                            'reason': lock['reason'],
                            'fail_count': lock['fail_count'],
                            'remaining_minutes': lock['remaining_minutes'],
                        },
                        request=request,
                    )
                messages.error(
                    request,
                    f'มีการพยายามเข้าสู่ระบบไม่สำเร็จเกินกำหนด กรุณารอ {lock["remaining_minutes"]} นาที แล้วลองใหม่อีกครั้ง หรือติดต่อผู้ดูแลระบบ',
                )
                exam_form = ExamLoginForm(request.POST)
                return render(request, 'auth/login.html', {
                    'form': form, 'exam_form': exam_form, 'active_tab': active_tab,
                    'exam_login_open': exam_login_open,
                }, status=429)

            exam_form = ExamLoginForm(request.POST)
            if exam_form.is_valid():
                ex_code = exam_form.cleaned_data['exam_code']
                bdate = exam_form.cleaned_data['birth_date_text']
                pphone = exam_form.cleaned_data['parent_phone']
                u = User.objects.filter(role=User.ROLE_MEMBER, exam_code__iexact=ex_code).first()
                u_phone = re.sub(r'\D', '', u.parent_phone or '') if u else ''
                matched = bool(u and u.birth_date == bdate and u_phone and u_phone == pphone)
                if not matched:
                    log_action(None, 'login_failed', target_model='User',
                               new_value={'username': uname_norm, 'mode': 'exam_code'}, request=request)
                    after_lock = check_login_lockout(uname_norm, client_ip)
                    if after_lock['locked']:
                        messages.warning(
                            request,
                            f'กรอกข้อมูลไม่ถูกต้องเกินกำหนด ระบบระงับการเข้าสู่ระบบชั่วคราว {after_lock["remaining_minutes"]} นาที',
                        )
                    exam_form.add_error(None, 'รหัสสอบ วันเดือนปีเกิด หรือเบอร์โทรผู้ปกครองไม่ถูกต้อง')
                elif not u.is_active:
                    exam_form.add_error(None, 'บัญชีนี้ถูกปิดการใช้งาน กรุณาติดต่อผู้ดูแลระบบ')
                elif not u.is_first_login and u.has_usable_password():
                    exam_form.add_error(
                        None,
                        'ท่านตั้งรหัสผ่านแล้ว กรุณาเข้าสู่ระบบที่แท็บ "เข้าสู่ระบบปกติ" ด้วยรหัสสอบหรือรหัสค่าย 1 กับรหัสผ่านของท่าน',
                    )
                else:
                    _complete_login_session(
                        request, u,
                        backend='composn.backends.CampCodeAuthBackend',
                        extra_audit={'mode': 'exam_code'},
                    )
                    request.session['exam_first_login_verified'] = True
                    return redirect('composn:change_password')
            else:
                log_action(None, 'login_failed', target_model='User',
                           new_value={'username': uname_norm, 'mode': 'exam_code'}, request=request)
                after_lock = check_login_lockout(uname_norm, client_ip)
                if after_lock['locked']:
                    messages.warning(
                        request,
                        f'กรอกข้อมูลไม่ถูกต้องเกินกำหนด ระบบระงับการเข้าสู่ระบบชั่วคราว {after_lock["remaining_minutes"]} นาที',
                    )
        else:
            raw_username = request.POST.get('username', '')
            uname_norm = normalize_username(raw_username)
            lock = check_login_lockout(uname_norm, client_ip)
            if lock['locked']:
                if should_log_login_blocked(uname_norm, client_ip):
                    log_action(
                        None,
                        'login_blocked',
                        target_model='LoginLock',
                        new_value={
                            'username': uname_norm,
                            'reason': lock['reason'],
                            'fail_count': lock['fail_count'],
                            'remaining_minutes': lock['remaining_minutes'],
                        },
                        request=request,
                    )
                messages.error(
                    request,
                    f'มีการพยายามเข้าสู่ระบบไม่สำเร็จเกินกำหนด กรุณารอ {lock["remaining_minutes"]} นาที แล้วลองใหม่อีกครั้ง หรือติดต่อผู้ดูแลระบบ',
                )
                form = LoginForm(request, initial={'username': raw_username})
                return render(request, 'auth/login.html', {
                    'form': form, 'exam_form': exam_form, 'active_tab': active_tab,
                    'exam_login_open': exam_login_open,
                }, status=429)

            form = LoginForm(request, data=request.POST)
            if form.is_valid():
                user = form.get_user()
                _complete_login_session(request, user, extra_audit={'mode': 'standard'})
                request.session['login_identifier'] = uname_norm
                if user.is_first_login:
                    if user.role != User.ROLE_MEMBER:
                        messages.info(request, 'กรุณาเปลี่ยนรหัสผ่านก่อนใช้งานครั้งแรก')
                    return redirect('composn:change_password')
                nxt = request.GET.get('next')
                if nxt:
                    from django.utils.http import url_has_allowed_host_and_scheme
                    if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                        return redirect(nxt)
                return redirect('composn:home')
            log_action(None, 'login_failed', target_model='User',
                       new_value={'username': uname_norm}, request=request)
            after_lock = check_login_lockout(uname_norm, client_ip)
            if after_lock['locked']:
                messages.warning(
                    request,
                    f'กรอกรหัสผ่านผิดเกินกำหนด ระบบระงับการเข้าสู่ระบบชั่วคราว {after_lock["remaining_minutes"]} นาที',
                )

    if request.GET.get('timeout'):
        messages.warning(request, 'ออกจากระบบอัตโนมัติ เนื่องจากไม่มีการใช้งานเกินเวลาที่กำหนด')
    return render(request, 'auth/login.html', {
        'form': form, 'exam_form': exam_form, 'active_tab': active_tab,
        'exam_login_open': exam_login_open,
    })


def logout_view(request):
    if getattr(request, 'is_view_as', False):
        return render(request, 'auth/view_as_closed.html')
    if request.method != 'POST':
        if request.user.is_authenticated:
            return redirect('composn:home')
        return redirect('/login/?timeout=1' if request.GET.get('timeout') else 'composn:login')
    is_timeout = request.POST.get('timeout') == '1'
    _do_logout(request)
    if is_timeout:
        return redirect('/login/?timeout=1')
    messages.success(request, 'ออกจากระบบเรียบร้อย')
    return redirect('composn:login')


def _do_logout(request):
    user = request.user
    if user.is_authenticated:
        log_action(user, 'logout', target=user, request=request)
        if user.current_session_key == request.session.session_key:
            User.objects.filter(pk=user.pk).update(current_session_key='')
    logout(request)


@login_required
def change_password(request):
    is_view_as = bool(getattr(request, 'is_view_as', False))
    action = (request.POST.get('action') or '').strip() if request.method == 'POST' else ''

    if request.method == 'POST' and action == 'cancel_identity':
        if is_view_as:
            return render(request, 'auth/view_as_closed.html')
        request.session.pop('exam_first_login_verified', None)
        request.session.pop('first_login_identity_confirmed', None)
        _do_logout(request)
        return redirect('composn:login')

    if is_view_as and request.method == 'POST':
        messages.warning(request, 'ไม่สามารถเปลี่ยนรหัสผ่านในโหมดดูมุมมองผู้ใช้ได้')
        return redirect('composn:change_password')

    is_member_first_login = bool(
        request.user.role == User.ROLE_MEMBER
        and (
            request.user.is_first_login
            or request.session.get('exam_first_login_verified')
            or not request.user.has_usable_password()
        )
    )

    if request.method == 'POST' and action == 'confirm_identity':
        request.session['first_login_identity_confirmed'] = True
        return redirect('composn:change_password')

    need_old_pw = not (
        bool(request.session.get('exam_first_login_verified'))
        or not request.user.has_usable_password()
    )
    FormClass = ChangePasswordForm if need_old_pw else FirstLoginSetPasswordForm
    is_pw_post = (request.method == 'POST' and action not in ('confirm_identity', 'cancel_identity'))
    if need_old_pw:
        form = FormClass(
            request.user,
            request.POST if is_pw_post else None,
            login_identifier=request.session.get('login_identifier', ''),
        )
    else:
        form = FormClass(request.user, request.POST if is_pw_post else None)
    if is_pw_post and form.is_valid():
        user = request.user
        was_first_login = user.is_first_login
        user.set_password(form.cleaned_data['new_password1'])
        user.is_first_login = False
        user.save()
        update_session_auth_hash(request, user)
        # session key อาจเปลี่ยน -> อัปเดตให้ตรง
        User.objects.filter(pk=user.pk).update(current_session_key=request.session.session_key or '')
        request.session.pop('exam_first_login_verified', None)
        request.session.pop('first_login_identity_confirmed', None)
        request.session.pop('login_identifier', None)
        if (
            was_first_login
            and user.role == User.ROLE_MEMBER
            and not user.camp2_code
            and not user.has_seen_camp1_rules
        ):
            from .context_processors import is_member_event_menus_hidden
            if not is_member_event_menus_hidden(request):
                request.session['show_camp1_rules_popup'] = True
        log_action(user, 'change_password', target=user, request=request)
        messages.success(request, 'เปลี่ยนรหัสผ่านเรียบร้อยแล้ว')
        return redirect('composn:home')

    identity_confirmed = (
        (not is_member_first_login)
        or bool(request.session.get('first_login_identity_confirmed'))
        or is_pw_post
    )
    return render(request, 'auth/change_password.html', {
        'form': form,
        'need_old_pw': need_old_pw,
        'is_member_first_login': is_member_first_login,
        'identity_confirmed': identity_confirmed,
    })


def session_ping(request):
    """ใช้ตรวจสอบสถานะ session จากฝั่ง client (JS)"""
    if not request.user.is_authenticated:
        return JsonResponse({'ok': False}, status=401)
    return JsonResponse({'ok': True})


@login_required
def home(request):
    u = request.user
    if u.is_admin_role:
        return redirect('composn:admin_dashboard')
    if u.role == User.ROLE_CAMP2_STAFF:
        return redirect('food:camp2_manage')
    if u.role == User.ROLE_STAFF:
        if u.staff_can_attendance:
            return redirect('food:staff_attendance')
        if u.staff_can_scores:
            return redirect('food:staff_scores')
        if u.staff_can_manage_food:
            return redirect('food:orders')
        if u.staff_can_signin_sheet:
            return redirect('food:signin_sheet')
        if u.staff_can_view_users:
            return redirect('composn:admin_users')
        if u.staff_can_exam_seating:
            return redirect('food:exam_seating')
        if u.staff_can_activities:
            return redirect('activities:staff_groups')
        messages.info(request, 'บัญชีเจ้าหน้าที่ของท่านยังไม่ได้รับมอบหมายสิทธิ์เมนู กรุณาติดต่อผู้ดูแลระบบ')
        return redirect('composn:display')
    return redirect('composn:profile')


# =============================================================================
# Member
# =============================================================================
@member_required
def profile(request):
    user = request.user
    setting = SystemSetting.get()
    allowed = setting.get_editable_fields()
    form = ProfileForm(request.POST or None, instance=user, allowed_fields=allowed) if allowed else None
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'upload_photo':
            uploaded = request.FILES.get('profile_photo')
            try:
                cf, info = process_and_validate_profile_photo(
                    uploaded, user_code=user.camp1_code, allow_head_covering=bool(user.is_muslim),
                )
            except FacePhotoError as e:
                messages.error(request, str(e))
            else:
                if user.profile_photo:
                    try:
                        user.profile_photo.delete(save=False)
                    except Exception:
                        pass
                user.profile_photo.save(cf.name, cf, save=True)
                log_action(user, 'update_profile', target=user,
                           new_value={'profile_photo': user.profile_photo.name, 'size_bytes': info['size_bytes']},
                           request=request)
                size_kb = max(1, info['size_bytes'] // 1024)
                messages.success(
                    request,
                    f'อัปโหลดรูปภาพประจำตัวเรียบร้อย (ครอปเฉพาะใบหน้า {info["width"]}×{info["height"]} px, ขนาด {size_kb} KB)'
                )
            return redirect('composn:profile')
        if action == 'delete_photo':
            if user.profile_photo:
                try:
                    user.profile_photo.delete(save=False)
                except Exception:
                    pass
                user.profile_photo = None
                user.save(update_fields=['profile_photo', 'updated_at'])
                log_action(user, 'update_profile', target=user, new_value={'profile_photo': 'deleted'}, request=request)
                messages.success(request, 'ลบรูปภาพประจำตัวแล้ว')
            return redirect('composn:profile')
        if action == 'profile':
            if not form:
                messages.error(request, 'ไม่มีฟิลด์ที่อนุญาตให้แก้ไข')
                return redirect('composn:profile')
            snap_fields = list(allowed)
            if 'first_name' in snap_fields and 'last_name' not in snap_fields:
                snap_fields.append('last_name')
            before = model_snapshot(User.objects.get(pk=user.pk), snap_fields)
            if form.is_valid():
                form.save()
                old, new = diff_snapshot(before, model_snapshot(user, snap_fields))
                if new:
                    log_action(user, 'update_profile', target=user, old_value=old, new_value=new, request=request)
                messages.success(request, 'บันทึกข้อมูลเรียบร้อย')
                return redirect('composn:profile')

    from food.certificate_pdf import check_certificate_eligibility
    from food.models import CertificateYearStatus, ScoreApproval, user_has_camp2_exam_rights
    summary = rights.member_rights_summary(user)
    open_request = SchoolChangeRequest.objects.filter(user=user, is_cleared=False).first()
    open_level_request = LevelChangeRequest.objects.filter(user=user, is_cleared=False).first()
    active_academic_year = int(setting.current_academic_year)
    current_academic_level = user.get_level_for_active_year(active_academic_year)
    raw_levels = [
        (y, '-' if (not lv or lv == 'หมดสิทธิ์') else lv)
        for y, lv in user.future_levels()
    ]
    # แสดง 5 ปีการศึกษาตามรูปแบบมาตรฐาน (หากปีที่ 6 ยังไม่จบ ม.6/ปวช.3 ให้แสดงครบ 6 ปี)
    selected_levels = raw_levels if (len(raw_levels) > 5 and raw_levels[5][1] != '-') else raw_levels[:5]
    use_map = {}
    for rec in UseRecord.objects.filter(user=user).only('academic_year', 'is_used'):
        ry = int(rec.academic_year)
        if ry not in use_map or rec.is_used:
            use_map[ry] = bool(rec.is_used)
    base_y = int(user.base_academic_year) if user.base_academic_year else None
    profile_levels = []
    for y, lv in selected_levels:
        y_int = int(y) if y else None
        if base_y is not None and y_int == base_y:
            st_kind, st_label = 'training', 'อบรม'
        elif y_int is not None and y_int in use_map:
            if use_map[y_int]:
                st_kind, st_label = 'rights', 'ใช้สิทธิ์'
            else:
                st_kind, st_label = 'waived', 'สละสิทธิ์'
        else:
            st_kind, st_label = 'none', '-'
        profile_levels.append({
            'year': y,
            'level': lv,
            'status_kind': st_kind,
            'status_label': st_label,
        })
    cert_year = int(user.base_academic_year or setting.current_academic_year)
    if summary['is_current_student']:
        cert_eligibility = check_certificate_eligibility(user, cert_year)
    else:
        cert_eligibility = {
            'is_eligible': False,
            'is_current': False,
            'absences': 0,
            'max_absences': setting.max_absences,
            'absence_passed': False,
            'total_exam_slots': 0,
            'attended_exam_slots': 0,
            'exams_passed': False,
            'final_exam_eligible': True,
            'reason': 'เป็นนักเรียนใช้สิทธิ์ (เกียรติบัตรสำหรับนักเรียนปัจจุบันเท่านั้น)',
        }
    cert_year_published = CertificateYearStatus.is_year_published(cert_year)
    cohort_approved = ScoreApproval.is_year_approved(cert_year)
    profile_has_camp2_exam_rights = user_has_camp2_exam_rights(user)
    show_profile_exam_status = (
        ((not summary['is_current_student']) and summary['status'] != 'หมดสิทธิ์')
        or cohort_approved
        or profile_has_camp2_exam_rights
    )
    open_exam_seats = []
    from .context_processors import is_member_event_menus_hidden
    if not user.camp2_code and not is_member_event_menus_hidden(request):
        try:
            from food.models import ExamSeatAssignment
            open_exam_seats = list(
                ExamSeatAssignment.objects.filter(
                    user=user,
                    status=ExamSeatAssignment.STATUS_ASSIGNED,
                    plan__is_open=True,
                    plan_room__is_open=True,
                    plan_room__room__is_active=True,
                    seat__is_active=True,
                ).select_related('plan__training_date', 'plan_room__room', 'seat')
                .order_by('plan__training_date__date', 'plan__session_period')
            )
        except Exception:
            open_exam_seats = []
    ctx = {
        'summary': summary,
        'profile_levels': profile_levels,
        'form': form,
        'editable_field_names': set(form.fields.keys()) if form else set(),
        'edit_mode_open': bool(form and form.errors),
        'school_form': SchoolRequestForm(),
        'open_request': open_request,
        'open_level_request': open_level_request,
        'active_academic_year': active_academic_year,
        'current_academic_level': current_academic_level,
        'level_request_choices': levels.LEVEL_REQUEST_CHOICES,
        'cert_year': cert_year,
        'cert_eligibility': cert_eligibility,
        'cert_year_published': cert_year_published,
        'show_profile_exam_status': show_profile_exam_status,
        'profile_has_camp2_exam_rights': profile_has_camp2_exam_rights,
        'open_exam_seats': open_exam_seats,
    }
    return render(request, 'member/profile.html', ctx)


@member_required
def training_scores(request, year=None):
    """หน้าข้อมูลการอบรม แยกตามปีการศึกษา (เฉพาะปีที่เข้าอบรมและปีที่ใช้สิทธิ์)"""
    from food.models import member_year_results
    all_results = member_year_results(request.user)
    if year is not None:
        year_int = int(year)
        matched = next((r for r in all_results if int(r['year']) == year_int), None)
        if matched is None:
            messages.warning(request, f'ไม่พบข้อมูลการอบรมหรือการใช้สิทธิ์ในปีการศึกษา {year_int}')
            if all_results:
                return redirect('composn:training_scores_year', year=all_results[0]['year'])
            return render(request, 'member/training_scores.html', {
                'year_results': [],
                'selected_year': None,
                'all_year_results': [],
            })
        selected_list = [matched]
        selected_year = matched['year']
    elif all_results:
        selected_list = [all_results[0]]
        selected_year = all_results[0]['year']
    else:
        selected_list = []
        selected_year = None
    return render(request, 'member/training_scores.html', {
        'year_results': selected_list,
        'selected_year': selected_year,
        'all_year_results': all_results,
    })


@member_required
@require_POST
def confirm_rights(request):
    try:
        rec = rights.confirm_rights(request.user, request=request)
    except rights.RightsError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f'ยืนยันใช้สิทธิ์เรียบร้อย รหัสใช้สิทธิ์ของท่านคือ {rec.rights_code}')
    return redirect('composn:profile')


@member_required
@require_POST
def cancel_rights(request):
    try:
        old_code = rights.cancel_rights(request.user, request=request)
    except rights.RightsError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f'ยกเลิกการใช้สิทธิ์ (รหัส {old_code}) เรียบร้อยแล้ว ท่านสามารถกดใช้สิทธิ์ใหม่ได้ก่อนหมดเวลา')
    return redirect('composn:profile')


@member_required
@require_POST
def school_request(request):
    user = request.user
    if SchoolChangeRequest.objects.filter(user=user, is_cleared=False).exists():
        messages.error(request, 'ท่านส่งคำขอไปแล้ว ต้องรอให้ผู้ดูแลระบบเคลียร์สถานะก่อนจึงจะส่งใหม่ได้')
        return redirect('composn:profile')
    form = SchoolRequestForm(request.POST)
    if form.is_valid():
        req = SchoolChangeRequest.objects.create(
            user=user, old_school_name=user.school_name,
            new_school_name=form.cleaned_data['new_school_name'].strip(),
            reason=form.cleaned_data['reason'],
        )
        log_action(user, 'school_request', target=req, old_value=user.school_name,
                   new_value=req.new_school_name, request=request)
        messages.success(request, 'ส่งคำขอแก้ไขชื่อโรงเรียนแล้ว กรุณารอผู้ดูแลระบบอนุมัติ')
    else:
        messages.error(request, 'กรุณากรอกชื่อโรงเรียนใหม่')
    return redirect('composn:profile')


@member_required
@require_POST
def level_request(request):
    user = request.user
    if LevelChangeRequest.objects.filter(user=user, is_cleared=False).exists():
        messages.error(request, 'ท่านส่งคำขอแก้ไขระดับชั้นไปแล้ว ต้องรอให้ผู้ดูแลระบบเคลียร์สถานะก่อนจึงจะส่งใหม่ได้')
        return redirect('composn:profile')
    form = LevelRequestForm(request.POST)
    if form.is_valid():
        cur_year = int(SystemSetting.get().current_academic_year)
        base = user.base_academic_year
        if base and (cur_year - int(base)) > 5:
            messages.error(request, 'เกินช่วง 5 ปีหลังปีที่เข้าค่าย ไม่สามารถส่งคำร้องแก้ไขระดับชั้นได้')
            return redirect('composn:profile')
        old_lv = user.get_level_for_active_year(cur_year)
        new_lv = form.cleaned_data['new_level']
        if new_lv == old_lv:
            messages.warning(request, 'ระดับชั้นที่เลือกตรงกับระดับชั้นปัจจุบันในระบบอยู่แล้ว')
            return redirect('composn:profile')
        req = LevelChangeRequest.objects.create(
            user=user,
            academic_year=cur_year,
            old_level=old_lv,
            new_level=new_lv,
            reason=form.cleaned_data['reason'].strip(),
        )
        log_action(user, 'level_request', target=req, old_value=old_lv, new_value=new_lv, request=request)
        messages.success(request, 'ส่งคำขอแก้ไขระดับชั้นแล้ว กรุณารอผู้ดูแลระบบอนุมัติ')
    else:
        messages.error(request, 'กรุณาเลือกระดับชั้นที่ถูกต้อง')
    return redirect('composn:profile')


@member_required
def my_history_export(request):
    log_action(request.user, 'export', target_model='ArchiveRecord', new_value='ประวัติการใช้สิทธิ์ของตนเอง',
               request=request)
    return workbook_response(history_workbook(request.user), f'ประวัติใช้สิทธิ์_{request.user.camp1_code}.xlsx')


# =============================================================================
# Display สาธารณะ (ไม่ต้อง Login / ไม่แสดงข้อมูลส่วนตัวที่ละเอียดอ่อน)
# =============================================================================
def mask_name(first, last):
    first = (first or '').strip()
    last = (last or '').strip()
    return f'{first} {last[:1]}.' if last else first


def _display_data(center=None, year=None):
    setting = SystemSetting.get()
    if not year:
        year = int(setting.current_academic_year)
    else:
        try:
            year = int(year)
        except (ValueError, TypeError):
            year = int(setting.current_academic_year)
    vis = rights.visible_rights_camps_for_display(year)
    visible_camps = vis['visible_camps']
    open_rounds = [r for r in RightsRound.objects.filter(is_open=True, academic_year=year) if r.camp_level in visible_camps]
    records = UseRecord.objects.filter(academic_year=year, is_used=True, camp_level__in=visible_camps).select_related('user') if visible_camps else UseRecord.objects.none()
    members = current_students_qs(year, require_active=True, exclude_rights=False)
    if center:
        records = records.filter(center_snapshot=center)
        members = members.filter(camp_center=center)
    records = records.order_by('camp_level', 'confirmed_at')
    rows = [{
        'rights_code': r.rights_code,
        'name': mask_name(r.user.first_name, r.user.last_name),
        'center': r.center_snapshot,
        'camp_level': r.camp_level,
        'grade_level': r.grade_level,
        'confirmed_at': r.confirmed_at,
    } for r in records]
    stats = records.aggregate(
        total=Count('id'), camp1=Count('id', filter=Q(camp_level=1)), camp2=Count('id', filter=Q(camp_level=2)))
    return {
        'year': year, 'rows': rows, 'stats': stats, 'open_rounds': open_rounds,
        'member_total': members.count(), 'center': center, 'setting': setting,
        'camp1_hidden': vis['camp1_hidden'], 'camp2_hidden': vis['camp2_hidden'],
    }


@login_required
def display(request, center=None):
    from .decorators import require_member_event_menu_open
    require_member_event_menu_open(request, 'เมนูแสดงรายชื่อผู้ใช้สิทธิ์ถูกปิดแล้ว (ผ่านปีการศึกษาหรือเปิดแสดงเกียรติบัตรแล้ว)')
    raw_center = (center or request.GET.get('center') or '').strip().upper()
    clean_center = raw_center if raw_center in ('DS', 'KM') else None
    year = request.GET.get('year')
    ctx = _display_data(clean_center, year=year)
    ctx['updated_at'] = timezone.now()
    ctx['academic_year_choices'] = get_academic_year_choices(ctx['setting'].current_academic_year, setting=ctx['setting'])
    return render(request, 'display/display.html', ctx)


@admin_required
def display_download(request):
    center = (request.GET.get('center') or '').upper() or None
    year = request.GET.get('year')
    data = _display_data(center if center in ('DS', 'KM') else None, year=year)
    qs = UseRecord.objects.filter(academic_year=data['year']).select_related('user')
    if data['center']:
        qs = qs.filter(center_snapshot=data['center'])
    qs = qs.order_by('camp_level', '-is_used', 'rights_code')
    wb = build_workbook([(f'สรุป {data["year"]}', USE_RECORD_HEADERS, use_record_rows(qs))])
    log_action(request.user, 'export', target_model='UseRecord', new_value={'display_report': data['year'],
                                                                             'center': center}, request=request)
    return workbook_response(wb, f'รายงานใช้สิทธิ์_{data["year"]}{"_" + center if center else ""}.xlsx')


@role_required(User.ROLE_MEMBER)
def member_camp1_rules(request):
    """หน้าประกาศข้อกำหนดการเข้าค่าย 1 (อ่านอย่างเดียว) — ซ่อน/ปิดสิทธิ์เมื่อนักเรียนได้รหัสค่าย 2 แล้ว"""
    from .decorators import require_member_event_menu_open
    if request.user.camp2_code:
        raise PermissionDenied('เมนูข้อกำหนดการเข้าค่าย 1 สำหรับนักเรียนค่าย 1 เท่านั้น')
    require_member_event_menu_open(request, 'เมนูข้อกำหนดการเข้าค่าย 1 ถูกปิดแล้ว (ผ่านปีการศึกษาหรือเปิดแสดงเกียรติบัตรแล้ว)')
    ann = SiteAnnouncement.get_by_key(SiteAnnouncement.KEY_CAMP1_RULES)
    return render(request, 'member/camp1_rules.html', {'announcement': ann})


@role_required(User.ROLE_MEMBER)
@require_POST
def member_camp1_rules_ack(request):
    """บันทึกการรับทราบหน้าต่างลอยข้อกำหนดการเข้าค่าย 1 หลัง Login ครั้งแรก"""
    request.session.pop('show_camp1_rules_popup', None)
    if not getattr(request, 'is_view_as', False) and not request.user.has_seen_camp1_rules:
        User.objects.filter(pk=request.user.pk).update(has_seen_camp1_rules=True)
    return JsonResponse({'ok': True})
