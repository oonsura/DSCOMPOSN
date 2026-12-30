"""
Views สำหรับการจัดการค่าย 2 (Admin) และการยืนยันสิทธิ์เข้าค่าย 2 (นักเรียน)
"""
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from composn.audit import log_action
from composn.decorators import camp2_manager_required, member_required
from composn.excel import build_workbook, workbook_response
from composn.models import SystemSetting, UseRecord
from composn.templatetags.composn_tags import format_datetime_thai

from .models import (
    Camp2Candidate,
    Camp2Workflow,
    QualificationResult,
    ScoreApproval,
    _natural_code_key,
    compute_year_ranking,
    current_year,
    score_members_for_year,
    sort_announcement_rows,
)
from .services import FoodError
from .services_camp2 import (
    add_camp2_extra_candidates,
    admin_update_candidate_status,
    assign_camp2_codes,
    cancel_camp2_codes,
    cancel_camp2_confirmation,
    cancel_camp2_extra,
    open_camp2_confirmation,
    remove_camp2_extra_candidate,
    reorder_camp2_codes,
    simulate_camp2_codes,
    student_submit_camp2_decision,
    swap_camp2_codes,
)


def _build_extra_pool(year, existing_user_ids, used_records):
    """รายชื่อนักเรียนที่ยังไม่ได้พิจารณาเข้าค่าย 2 เรียงตามคะแนนรวมจากมากไปน้อย"""
    qrs = list(
        QualificationResult.objects.filter(academic_year=year, user__is_active=True)
        .select_related('user')
        .order_by('-total', 'rank', 'user__camp1_code')
    )
    pool = []
    seen_ids = set(existing_user_ids)
    for qr in qrs:
        if qr.user_id in seen_ids:
            continue
        seen_ids.add(qr.user_id)
        u = qr.user
        pool.append({
            'user': u,
            'total': qr.total,
            'rank': qr.rank,
            'rights_code': used_records.get(u.pk) or u.camp1_code,
            'grade': u.level_for_year(year) or u.current_level or '-',
            'is_rights_user': u.pk in used_records,
        })

    # กรณีมีสมาชิกใหม่ที่ยังไม่มีใน QualificationResult ให้คำนวณเพิ่มเติมต่อท้าย
    members_qs, _ = score_members_for_year(year)
    missing_members = [m for m in members_qs if m.pk not in seen_ids]
    if missing_members:
        extra_ranked = compute_year_ranking(year, members=missing_members, only_visible=True)
        for r in extra_ranked:
            u = r['user']
            pool.append({
                'user': u,
                'total': r['total'],
                'rank': r['rank'],
                'rights_code': used_records.get(u.pk) or u.camp1_code,
                'grade': u.level_for_year(year) or u.current_level or '-',
                'is_rights_user': u.pk in used_records,
            })

    pool.sort(key=lambda item: (-Decimal(str(item['total'] or 0)), _natural_code_key(item['user'].camp1_code)))
    return pool


@camp2_manager_required
def camp2_manage(request):
    """หน้าจัดการค่าย 2 สำหรับ Admin: 1.1 ยืนยันสิทธิ์ -> 1.2 พิจารณาเพิ่มเติม -> 1.3 กำหนดเลขประจำตัวค่าย 2"""
    year_req = request.GET.get('year') or request.POST.get('year')
    try:
        year = int(year_req) if year_req else current_year()
    except (TypeError, ValueError):
        year = current_year()

    status_filter = (request.GET.get('status') or request.POST.get('status') or '').strip()
    source_filter = (request.GET.get('source') or request.POST.get('source') or '').strip()
    q_filter = (request.GET.get('q') or request.POST.get('q') or '').strip()

    if request.method == 'GET' and request.GET.get('simulate') == '1':
        try:
            sim_data = simulate_camp2_codes(year)
        except FoodError as e:
            return JsonResponse({'ok': False, 'error': str(e)}, status=400)
        return JsonResponse({'ok': True, **sim_data})

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.POST.get('ajax') == '1'
        try:
            if action == 'open_confirmation':
                wf, cnt = open_camp2_confirmation(year, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={'action': 'open_confirmation', 'year': year, 'candidates': cnt},
                    request=request,
                )
                messages.success(
                    request,
                    f'ขั้นตอน 1.1 สำเร็จ: เปิดระบบยืนยันสิทธิ์เข้าค่าย 2 ปีการศึกษา {year} แล้ว (จำนวน {cnt} คน)',
                )
            elif action == 'add_extra':
                user_ids = request.POST.getlist('extra_user_ids')
                wf, cnt = add_camp2_extra_candidates(year, user_ids, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={'action': 'add_extra', 'year': year, 'added': cnt},
                    request=request,
                )
                messages.success(
                    request,
                    f'ขั้นตอน 1.2 สำเร็จ: เพิ่มรายชื่อพิจารณาเข้าค่าย 2 เพิ่มเติมจำนวน {cnt} คนแล้ว (รอนักเรียนกดยืนยันสิทธิ์)',
                )
            elif action == 'remove_extra':
                cid = request.POST.get('candidate_id')
                code = remove_camp2_extra_candidate(year, cid, request.user)
                log_action(
                    request.user, 'camp2_manage', target_model='Camp2Candidate', target_id=cid,
                    new_value={'action': 'remove_extra', 'year': year, 'camp1_code': code},
                    request=request,
                )
                messages.success(request, f'นำรายชื่อ {code} ออกจากกลุ่มพิจารณาเพิ่มเติมแล้ว')
            elif action == 'update_status':
                cid = request.POST.get('candidate_id')
                new_status = (request.POST.get('new_status') or '').strip()
                cand, old_st = admin_update_candidate_status(year, cid, new_status, request.user)
                log_action(
                    request.user, 'camp2_manage', target=cand,
                    old_value={'status': old_st},
                    new_value={'action': 'update_status', 'year': year, 'user': cand.user.camp1_code, 'status': new_status},
                    request=request,
                )
                if is_ajax:
                    qs = Camp2Candidate.objects.filter(academic_year=year)
                    total_c = qs.count()
                    confirmed_c = qs.filter(status=Camp2Candidate.STATUS_CONFIRMED).count()
                    waived_c = qs.filter(status=Camp2Candidate.STATUS_WAIVED).count()
                    pending_c = qs.filter(status=Camp2Candidate.STATUS_PENDING).count()
                    initial_c = qs.filter(source=Camp2Candidate.SOURCE_INITIAL).count()
                    extra_c = qs.filter(source=Camp2Candidate.SOURCE_EXTRA).count()
                    return JsonResponse({
                        'ok': True,
                        'candidate_id': cand.pk,
                        'status': cand.status,
                        'source': cand.source,
                        'status_display': cand.get_status_display(),
                        'responded_at': format_datetime_thai(cand.responded_at) if cand.responded_at else '',
                        'note': cand.note or '',
                        'counts': {
                            'total': total_c,
                            'confirmed': confirmed_c,
                            'waived': waived_c,
                            'pending': pending_c,
                            'initial': initial_c,
                            'extra': extra_c,
                        },
                    })
                messages.success(
                    request,
                    f'อัปเดตสถานะของ {cand.user.camp1_code} ({cand.user.get_full_name()}) เป็น "{cand.get_status_display()}" แล้ว',
                )
            elif action == 'assign_codes':
                wf, assigned_cnt, conf_cnt, waived_init_cnt, waived_ext_cnt = assign_camp2_codes(year, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={
                        'action': 'assign_codes',
                        'year': year,
                        'assigned_total': assigned_cnt,
                        'confirmed': conf_cnt,
                        'waived_initial': waived_init_cnt,
                        'waived_extra': waived_ext_cnt,
                    },
                    request=request,
                )
                messages.success(
                    request,
                    f'ขั้นตอน 1.3 สำเร็จ: กำหนดเลขประจำตัวค่าย 2 ปีการศึกษา {year} จำนวน {assigned_cnt} คนเรียบร้อยแล้ว '
                    f'(ยืนยันเข้าอบรม {conf_cnt} คน · สละสิทธิ์รอบแรก {waived_init_cnt} คน)',
                )
            elif action == 'cancel_codes':
                wf = cancel_camp2_codes(year, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={'action': 'cancel_codes', 'year': year},
                    request=request,
                )
                messages.info(request, f'ยกเลิกขั้นตอน 1.3 (ล้างเลขประจำตัวค่าย 2 ปี {year}) แล้ว สามารถแก้ไขขั้นตอน 1.2 / 1.1 ได้')
            elif action == 'cancel_extra':
                wf, del_cnt = cancel_camp2_extra(year, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={'action': 'cancel_extra', 'year': year, 'removed': del_cnt},
                    request=request,
                )
                messages.info(request, f'ยกเลิกขั้นตอน 1.2 (นำรายชื่อพิจารณาเพิ่มเติม {del_cnt} คนออก) แล้ว')
            elif action == 'cancel_confirmation':
                wf, del_cnt = cancel_camp2_confirmation(year, request.user)
                log_action(
                    request.user, 'camp2_manage', target=wf,
                    new_value={'action': 'cancel_confirmation', 'year': year, 'removed': del_cnt},
                    request=request,
                )
                messages.info(request, f'ยกเลิกขั้นตอน 1.1 (ปิดระบบยืนยันสิทธิ์ปี {year}) เรียบร้อยแล้ว')
            elif action == 'swap_codes':
                cid_a = request.POST.get('candidate_id_a')
                cid_b = request.POST.get('candidate_id_b')
                cand_a, cand_b, old_a, old_b = swap_camp2_codes(year, cid_a, cid_b, request.user)
                log_action(
                    request.user, 'camp2_manage', target_model='Camp2Workflow',
                    old_value={
                        cand_a.user.camp1_code: old_a,
                        cand_b.user.camp1_code: old_b,
                    },
                    new_value={
                        'action': 'swap_codes',
                        'year': year,
                        cand_a.user.camp1_code: old_b,
                        cand_b.user.camp1_code: old_a,
                    },
                    request=request,
                )
                messages.success(
                    request,
                    f'สลับรหัสค่าย 2 เรียบร้อยแล้ว: {cand_a.user.get_full_name()} ({old_a} → {old_b}) '
                    f'↔ {cand_b.user.get_full_name()} ({old_b} → {old_a})',
                )
            elif action == 'reorder_codes':
                raw_ids = request.POST.getlist('ordered_candidate_ids')
                if len(raw_ids) == 1 and ',' in (raw_ids[0] or ''):
                    raw_ids = [x.strip() for x in raw_ids[0].split(',') if x.strip()]
                changes = reorder_camp2_codes(year, raw_ids, request.user)
                if changes:
                    log_action(
                        request.user, 'camp2_manage', target_model='Camp2Workflow',
                        new_value={
                            'action': 'reorder_codes',
                            'year': year,
                            'changed_count': len(changes),
                            'changes': changes,
                        },
                        request=request,
                    )
                    messages.success(
                        request,
                        f'ปรับเปลี่ยน/จัดเรียงรหัสค่าย 2 เรียบร้อยแล้ว ({len(changes)} คน)',
                    )
                else:
                    messages.info(request, 'ลำดับรหัสค่าย 2 ไม่มีการเปลี่ยนแปลง')
            else:
                messages.warning(request, 'ไม่พบคำสั่งที่ต้องการดำเนินการ')
        except FoodError as e:
            if is_ajax:
                return JsonResponse({'ok': False, 'error': str(e)}, status=400)
            messages.error(request, str(e))

        params = {'year': year}
        if status_filter:
            params['status'] = status_filter
        if source_filter:
            params['source'] = source_filter
        if q_filter:
            params['q'] = q_filter
        return redirect(f"{reverse('food:camp2_manage')}?{urlencode(params)}")

    approval = ScoreApproval.objects.filter(academic_year=year, is_approved=True).select_related('approved_by').first()
    is_approved = bool(approval)
    wf = Camp2Workflow.objects.filter(academic_year=year).select_related(
        'confirmation_opened_by', 'extra_opened_by', 'codes_assigned_by'
    ).first()

    all_cands = list(
        Camp2Candidate.objects.filter(academic_year=year)
        .select_related('user', 'responded_by', 'added_by')
    )
    used_records = {ur.user_id: ur.rights_code for ur in UseRecord.objects.filter(academic_year=year, is_used=True)}
    qual_map = {qr.user_id: qr for qr in QualificationResult.objects.filter(academic_year=year)}

    for c in all_cands:
        c.rights_code = used_records.get(c.user_id) or c.user.camp1_code
        c.grade_display = c.user.level_for_year(year) or c.user.current_level or '-'
        c.is_rights_user = c.user_id in used_records
        qr = qual_map.get(c.user_id)
        c.score_total = qr.total if qr else None
        c.score_rank = qr.rank if qr else None

    assigned_cands = []
    if wf and wf.codes_assigned:
        assigned_cands = sorted(
            [c for c in all_cands if (c.assigned_camp2_code or '').strip()],
            key=lambda c: _natural_code_key(c.assigned_camp2_code),
        )
        unassigned_cands = [
            e['cand']
            for e in sort_announcement_rows(
                [{'user': c.user, 'cand': c} for c in all_cands if not (c.assigned_camp2_code or '').strip()],
                year, used_records=used_records,
            )
        ]
        all_cands = assigned_cands + unassigned_cands
    else:
        sorted_entries = sort_announcement_rows(
            [{'user': c.user, 'cand': c} for c in all_cands],
            year, used_records=used_records,
        )
        all_cands = [e['cand'] for e in sorted_entries]

    has_active_filter = bool(status_filter or source_filter or q_filter)
    for idx, c in enumerate(assigned_cands):
        if not has_active_filter:
            c.swap_prev_id = assigned_cands[idx - 1].pk if idx > 0 else None
            c.swap_next_id = assigned_cands[idx + 1].pk if idx + 1 < len(assigned_cands) else None
        else:
            c.swap_prev_id = None
            c.swap_next_id = None

    total_count = len(all_cands)
    confirmed_count = sum(1 for c in all_cands if c.status == Camp2Candidate.STATUS_CONFIRMED)
    waived_count = sum(1 for c in all_cands if c.status == Camp2Candidate.STATUS_WAIVED)
    pending_count = sum(1 for c in all_cands if c.status == Camp2Candidate.STATUS_PENDING)
    initial_count = sum(1 for c in all_cands if c.source == Camp2Candidate.SOURCE_INITIAL)
    extra_count = sum(1 for c in all_cands if c.source == Camp2Candidate.SOURCE_EXTRA)

    filtered_cands = all_cands
    if status_filter in (Camp2Candidate.STATUS_PENDING, Camp2Candidate.STATUS_CONFIRMED, Camp2Candidate.STATUS_WAIVED):
        filtered_cands = [c for c in filtered_cands if c.status == status_filter]
    if source_filter in (Camp2Candidate.SOURCE_INITIAL, Camp2Candidate.SOURCE_EXTRA):
        filtered_cands = [c for c in filtered_cands if c.source == source_filter]
    if q_filter:
        ql = q_filter.lower()
        filtered_cands = [
            c for c in filtered_cands
            if ql in (c.assigned_camp2_code or '').lower()
            or ql in (c.rights_code or '').lower()
            or ql in (c.user.camp1_code or '').lower()
            or ql in (c.user.get_full_name() or '').lower()
            or ql in (c.user.school_name or '').lower()
        ]

    if request.GET.get('export') == 'xlsx':
        headers = [
            'ลำดับ', 'เลขประจำตัวค่าย 2', 'เลขประจำตัวค่าย 1 / รหัสสิทธิ์',
            'ชื่อ นามสกุล', 'โรงเรียน', 'ระดับ', 'กลุ่ม', 'สถานะยืนยันสิทธิ์', 'หมายเหตุ',
        ]
        rows_xlsx = [
            [
                idx,
                c.assigned_camp2_code or '-',
                c.rights_code,
                c.user.get_full_name(),
                c.user.school_name,
                c.grade_display,
                c.get_source_display(),
                c.get_status_display(),
                c.note or '',
            ]
            for idx, c in enumerate(filtered_cands, 1)
        ]
        wb = build_workbook([(f'ค่าย2_{year}', headers, rows_xlsx)])
        log_action(
            request.user, 'export', target_model='Camp2Candidate',
            new_value={'camp2_manage_export': year, 'rows': len(rows_xlsx)}, request=request,
        )
        return workbook_response(wb, f'รายชื่อค่าย2_ปี{year}.xlsx')

    extra_pool = []
    if is_approved and wf and wf.confirmation_opened and not wf.codes_assigned:
        extra_pool = _build_extra_pool(year, {c.user_id for c in all_cands}, used_records)

    has_extra = bool((wf and wf.extra_opened) or extra_count > 0)
    passed_initial_count = QualificationResult.objects.filter(
        academic_year=year, passed=True
    ).count() if is_approved else 0

    return render(request, 'food/camp2_manage.html', {
        'year': year,
        'setting': SystemSetting.get(),
        'approval': approval,
        'is_approved': is_approved,
        'wf': wf,
        'has_extra': has_extra,
        'passed_initial_count': passed_initial_count,
        'candidates': filtered_cands,
        'assigned_cands': assigned_cands,
        'has_active_filter': has_active_filter,
        'total_count': total_count,
        'confirmed_count': confirmed_count,
        'waived_count': waived_count,
        'pending_count': pending_count,
        'initial_count': initial_count,
        'extra_count': extra_count,
        'extra_pool': extra_pool,
        'status_filter': status_filter,
        'source_filter': source_filter,
        'q_filter': q_filter,
    })


def get_active_camp2_candidate_for_user(user, year=None):
    """คืน Camp2Candidate ที่เปิดให้ยืนยันสิทธิ์และยังไม่ถึงขั้นตอน 1.3 (กำหนดเลขประจำตัวค่าย 2)"""
    if not user or not getattr(user, 'is_authenticated', False):
        return None, None
    qs = Camp2Candidate.objects.filter(user=user).select_related('user').order_by('-academic_year')
    if year is not None:
        try:
            qs = qs.filter(academic_year=int(year))
        except (TypeError, ValueError):
            pass
    for cand in qs:
        if not ScoreApproval.is_year_approved(cand.academic_year):
            continue
        wf = Camp2Workflow.objects.filter(
            academic_year=cand.academic_year,
            confirmation_opened=True,
            codes_assigned=False,
        ).first()
        if wf:
            return cand, wf
    return None, None


@member_required
def member_camp2_confirm(request):
    """หน้านักเรียนยืนยันสิทธิ์เข้าอบรมค่าย 2 / ยอมรับตามเงื่อนไข / ขอสละสิทธิ์"""
    year_req = request.GET.get('year') or request.POST.get('year')
    cand, wf = get_active_camp2_candidate_for_user(request.user, year=year_req)
    if not cand or not wf:
        messages.info(request, 'ขณะนี้ไม่มีรายการยืนยันสิทธิ์เข้าค่าย 2 ที่เปิดให้ดำเนินการ')
        return redirect('composn:profile')

    if request.method == 'POST':
        decision = (request.POST.get('decision') or '').strip()
        try:
            cand = student_submit_camp2_decision(request.user, cand.academic_year, decision)
            log_action(
                request.user, 'camp2_confirm', target=cand,
                new_value={'year': cand.academic_year, 'source': cand.source, 'decision': decision},
                request=request,
            )
            if decision == Camp2Candidate.STATUS_CONFIRMED:
                msg = (
                    'บันทึกการยอมรับตามเงื่อนไขเข้าอบรมค่าย 2 เรียบร้อยแล้ว'
                    if cand.source == Camp2Candidate.SOURCE_EXTRA
                    else 'บันทึกการยืนยันเข้าอบรมค่าย 2 เรียบร้อยแล้ว'
                )
            else:
                msg = 'บันทึกการขอสละสิทธิ์เรียบร้อยแล้ว'
            messages.success(request, msg)
        except FoodError as e:
            messages.error(request, str(e))
        return redirect(f"{reverse('food:member_camp2_confirm')}?year={cand.academic_year}")

    used_rec = UseRecord.objects.filter(
        user=request.user, academic_year=cand.academic_year, is_used=True
    ).first()
    qr = QualificationResult.objects.filter(academic_year=cand.academic_year, user=request.user).first()

    return render(request, 'food/member_camp2_confirm.html', {
        'cand': cand,
        'wf': wf,
        'year': cand.academic_year,
        'is_extra': cand.source == Camp2Candidate.SOURCE_EXTRA,
        'is_locked': cand.status != Camp2Candidate.STATUS_PENDING,
        'used_record': used_rec,
        'qual_result': qr,
        'grade_display': request.user.level_for_year(cand.academic_year) or request.user.current_level or '-',
    })
