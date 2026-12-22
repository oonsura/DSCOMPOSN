"""
Business logic สำหรับการจัดการค่าย 2 (ขั้นตอน 1.1 -> 1.2 -> 1.3 และการยกเลิกย้อนลำดับ 1.3 -> 1.2 -> 1.1)
"""
from django.db import transaction
from django.utils import timezone

from composn.models import User

from .models import (
    Camp2Candidate,
    Camp2Workflow,
    QualificationResult,
    ScoreApproval,
    sort_announcement_rows,
)
from .services import FoodError


def _get_or_lock_workflow(year):
    year_int = int(year)
    wf, _ = Camp2Workflow.objects.get_or_create(academic_year=year_int)
    return Camp2Workflow.objects.select_for_update().get(pk=wf.pk)


def open_camp2_confirmation(year, admin):
    """ขั้นตอน 1.1: เปิดระบบให้นักเรียนที่ผ่านการคัดเลือกเข้าค่าย 2 กดยืนยันสิทธิ์"""
    year_int = int(year)
    with transaction.atomic():
        if not ScoreApproval.is_year_approved(year_int):
            raise FoodError(
                f'ปีการศึกษา {year_int} ยังไม่ได้อนุมัติประกาศผลคะแนน กรุณาอนุมัติในหน้า "การประกาศผล" ก่อนเปิดระบบยืนยันสิทธิ์'
            )
        wf = _get_or_lock_workflow(year_int)
        if wf.confirmation_opened:
            raise FoodError(f'เปิดระบบยืนยันสิทธิ์ค่าย 2 ปีการศึกษา {year_int} ไว้แล้ว')

        passed_qrs = list(
            QualificationResult.objects.filter(academic_year=year_int, passed=True)
            .select_related('user')
            .order_by('rank', 'user__camp1_code')
        )
        if not passed_qrs:
            raise FoodError(f'ไม่พบรายชื่อผู้ผ่านการคัดเลือกเข้าค่าย 2 ในปีการศึกษา {year_int}')

        existing_uid_set = set(
            Camp2Candidate.objects.filter(academic_year=year_int).values_list('user_id', flat=True)
        )
        to_create = [
            Camp2Candidate(
                academic_year=year_int,
                user=qr.user,
                source=Camp2Candidate.SOURCE_INITIAL,
                status=Camp2Candidate.STATUS_PENDING,
                added_by=admin,
            )
            for qr in passed_qrs
            if qr.user_id not in existing_uid_set
        ]
        if to_create:
            Camp2Candidate.objects.bulk_create(to_create)

        wf.confirmation_opened = True
        wf.confirmation_opened_at = timezone.now()
        wf.confirmation_opened_by = admin
        wf.save(update_fields=['confirmation_opened', 'confirmation_opened_at', 'confirmation_opened_by', 'updated_at'])
        return wf, len(to_create)


def add_camp2_extra_candidates(year, user_ids, admin):
    """ขั้นตอน 1.2: พิจารณาเข้าค่าย 2 เพิ่มเติม (เลือกจากรายชื่อที่ไม่ได้พิจารณาเข้าค่าย 2)"""
    year_int = int(year)
    clean_ids = []
    for raw in user_ids or []:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            continue
        if uid not in clean_ids:
            clean_ids.append(uid)

    if not clean_ids:
        raise FoodError('กรุณาเลือกนักเรียนอย่างน้อย 1 คนเพื่อพิจารณาเข้าค่าย 2 เพิ่มเติม')

    with transaction.atomic():
        if not ScoreApproval.is_year_approved(year_int):
            raise FoodError(f'ปีการศึกษา {year_int} ยังไม่ได้อนุมัติประกาศผลคะแนน')
        wf = _get_or_lock_workflow(year_int)
        if not wf.confirmation_opened:
            raise FoodError('กรุณาดำเนินการขั้นตอน 1.1 (เปิดระบบยืนยันสิทธิ์) ก่อนพิจารณาเข้าค่าย 2 เพิ่มเติม')
        if wf.codes_assigned:
            raise FoodError('กำหนดเลขประจำตัวค่าย 2 แล้ว กรุณายกเลิกขั้นตอน 1.3 (กำหนดเลขประจำตัวค่าย 2) ก่อนเพิ่มรายชื่อเพิ่มเติม')

        already_ids = set(
            Camp2Candidate.objects.filter(academic_year=year_int).values_list('user_id', flat=True)
        )
        eligible_users = list(
            User.objects.filter(pk__in=clean_ids, role=User.ROLE_MEMBER, is_active=True)
            .exclude(pk__in=already_ids)
        )
        if not eligible_users:
            raise FoodError('นักเรียนที่เลือกอยู่ในรายชื่อค่าย 2 แล้วหรือไม่พร้อมใช้งาน')

        to_create = [
            Camp2Candidate(
                academic_year=year_int,
                user=u,
                source=Camp2Candidate.SOURCE_EXTRA,
                status=Camp2Candidate.STATUS_PENDING,
                added_by=admin,
            )
            for u in eligible_users
        ]
        Camp2Candidate.objects.bulk_create(to_create)

        if not wf.extra_opened:
            wf.extra_opened = True
            wf.extra_opened_at = timezone.now()
            wf.extra_opened_by = admin
            wf.save(update_fields=['extra_opened', 'extra_opened_at', 'extra_opened_by', 'updated_at'])

        return wf, len(to_create)


def remove_camp2_extra_candidate(year, candidate_id, admin):
    """ลบรายชื่อนักเรียนที่เพิ่มในขั้นตอน 1.2 ออก (เฉพาะก่อนกำหนดเลขประจำตัวค่าย 2)"""
    year_int = int(year)
    with transaction.atomic():
        wf = _get_or_lock_workflow(year_int)
        if wf.codes_assigned:
            raise FoodError('กำหนดเลขประจำตัวค่าย 2 แล้ว กรุณายกเลิกขั้นตอน 1.3 ก่อนแก้ไขรายชื่อเพิ่มเติม')
        cand = Camp2Candidate.objects.filter(
            pk=candidate_id, academic_year=year_int, source=Camp2Candidate.SOURCE_EXTRA,
        ).select_related('user').first()
        if not cand:
            raise FoodError('ไม่พบรายชื่อนักเรียนพิจารณาเพิ่มเติมรายการนี้ (สามารถลบได้เฉพาะรายชื่อเพิ่มเติม 1.2)')
        code = cand.user.camp1_code
        cand.delete()
        if not Camp2Candidate.objects.filter(academic_year=year_int, source=Camp2Candidate.SOURCE_EXTRA).exists():
            wf.extra_opened = False
            wf.extra_opened_at = None
            wf.extra_opened_by = None
            wf.save(update_fields=['extra_opened', 'extra_opened_at', 'extra_opened_by', 'updated_at'])
        return code


def admin_update_candidate_status(year, candidate_id, new_status, admin):
    """Admin ปรับ/แก้ไขสถานะการยืนยันสิทธิ์ของนักเรียน (รวมถึงนักเรียนที่ขอสละสิทธิ์)"""
    year_int = int(year)
    valid_statuses = {
        Camp2Candidate.STATUS_PENDING,
        Camp2Candidate.STATUS_CONFIRMED,
        Camp2Candidate.STATUS_WAIVED,
    }
    if new_status not in valid_statuses:
        raise FoodError('สถานะยืนยันสิทธิ์ไม่ถูกต้อง')

    with transaction.atomic():
        wf = _get_or_lock_workflow(year_int)
        if not wf.confirmation_opened:
            raise FoodError('ยังไม่ได้เปิดระบบยืนยันสิทธิ์ (1.1)')
        if wf.codes_assigned:
            raise FoodError('กำหนดเลขประจำตัวค่าย 2 แล้ว กรุณายกเลิกขั้นตอน 1.3 ก่อนแก้ไขสถานะการยืนยันสิทธิ์')
        cand = Camp2Candidate.objects.select_for_update().select_related('user').filter(
            pk=candidate_id, academic_year=year_int,
        ).first()
        if not cand:
            raise FoodError('ไม่พบข้อมูลผู้มีสิทธิ์ยืนยันเข้าค่าย 2')
        old_status = cand.status
        cand.status = new_status
        if new_status == Camp2Candidate.STATUS_PENDING:
            cand.responded_at = None
            cand.responded_by = None
        else:
            cand.responded_at = timezone.now()
            cand.responded_by = admin
        cand.save(update_fields=['status', 'responded_at', 'responded_by', 'updated_at'])
        return cand, old_status


def student_submit_camp2_decision(user, year, decision):
    """นักเรียนบันทึกการตัดสินใจยืนยันสิทธิ์ / ยอมรับตามเงื่อนไข / ขอสละสิทธิ์ (ล็อกทันทีหลังบันทึก)"""
    year_int = int(year)
    if decision not in (Camp2Candidate.STATUS_CONFIRMED, Camp2Candidate.STATUS_WAIVED):
        raise FoodError('คำสั่งยืนยันสิทธิ์ไม่ถูกต้อง')

    with transaction.atomic():
        if not ScoreApproval.is_year_approved(year_int):
            raise FoodError('ระบบยังไม่เปิดให้ยืนยันสิทธิ์ในปีการศึกษานี้')
        wf = Camp2Workflow.objects.select_for_update().filter(academic_year=year_int).first()
        if not wf or not wf.confirmation_opened:
            raise FoodError('ผู้ดูแลระบบยังไม่เปิดระบบยืนยันสิทธิ์เข้าค่าย 2')
        if wf.codes_assigned:
            raise FoodError('ผู้ดูแลระบบได้กำหนดเลขประจำตัวค่าย 2 เรียบร้อยแล้ว ไม่สามารถแก้ไขการยืนยันสิทธิ์ได้')

        cand = Camp2Candidate.objects.select_for_update().filter(
            academic_year=year_int, user=user,
        ).first()
        if not cand:
            raise FoodError('ไม่พบสิทธิ์การยืนยันเข้าค่าย 2 ของท่าน')
        if cand.status != Camp2Candidate.STATUS_PENDING:
            raise FoodError('ท่านได้บันทึกการยืนยันสิทธิ์ไปแล้ว ระบบล็อกคำตอบทันที หากต้องการเปลี่ยนแปลงกรุณาติดต่อผู้ดูแลระบบ')

        cand.status = decision
        cand.responded_at = timezone.now()
        cand.responded_by = user
        cand.save(update_fields=['status', 'responded_at', 'responded_by', 'updated_at'])
        return cand


def assign_camp2_codes(year, admin):
    """ขั้นตอน 1.3: กำหนดเลขประจำตัวค่าย 2
    เรียงลำดับ:
    1) กลุ่มที่ยืนยันสิทธิ์เข้าอบรม (ทั้งรอบแรกและเพิ่มเติม) — เรียงตามรหัสค่าย 1 (นักเรียนปัจจุบันก่อน ตามด้วยใช้สิทธิ์)
    2) กลุ่มที่สละสิทธิ์เฉพาะประกาศผลรอบแรก — เรียงตามรหัสค่าย 1 พร้อมหมายเหตุรอใช้สิทธิ์สอบท้ายค่าย 2 ปีถัดไป
    3) กลุ่มที่สละสิทธิ์กรณีพิจารณาเพิ่มเติม (1.2) — ไม่ได้รับเลขค่าย 2 กลับไปใช้สิทธิ์สอบท้ายค่าย 1 ในปีถัดไป
    """
    year_int = int(year)
    prefix = f'{str(year_int)[-2:]}KM'

    with transaction.atomic():
        if not ScoreApproval.is_year_approved(year_int):
            raise FoodError(f'ปีการศึกษา {year_int} ยังไม่ได้อนุมัติประกาศผลคะแนน')
        wf = _get_or_lock_workflow(year_int)
        if not wf.confirmation_opened:
            raise FoodError('กรุณาดำเนินการขั้นตอน 1.1 (เปิดระบบยืนยันสิทธิ์) ก่อนกำหนดเลขประจำตัวค่าย 2')
        if wf.codes_assigned:
            raise FoodError(f'กำหนดเลขประจำตัวค่าย 2 ปีการศึกษา {year_int} เรียบร้อยแล้ว')

        cands = list(
            Camp2Candidate.objects.select_for_update()
            .filter(academic_year=year_int)
            .select_related('user')
        )
        if not cands:
            raise FoodError('ไม่พบรายชื่อนักเรียนในขั้นตอนยืนยันสิทธิ์')

        pending_cands = [c for c in cands if c.status == Camp2Candidate.STATUS_PENDING]
        if pending_cands:
            raise FoodError(
                f'ยังมีนักเรียนที่ "ยังไม่ยืนยันสิทธิ์" จำนวน {len(pending_cands)} คน '
                f'ไม่สามารถกำหนดเลขประจำตัวค่าย 2 ได้ กรุณารอให้นักเรียนยืนยันครบ หรือปรับสถานะให้ครบทุกคนก่อน'
            )

        confirmed_rows = sort_announcement_rows(
            [{'user': c.user, 'cand': c} for c in cands if c.status == Camp2Candidate.STATUS_CONFIRMED],
            year_int,
        )
        waived_initial_rows = sort_announcement_rows(
            [
                {'user': c.user, 'cand': c}
                for c in cands
                if c.status == Camp2Candidate.STATUS_WAIVED and c.source == Camp2Candidate.SOURCE_INITIAL
            ],
            year_int,
        )
        waived_extra_cands = [
            c for c in cands
            if c.status == Camp2Candidate.STATUS_WAIVED and c.source == Camp2Candidate.SOURCE_EXTRA
        ]

        # เคลียร์รหัสค่าย 2 เดิมของปีนี้ก่อน เพื่อป้องกัน unique constraint ชนกัน
        User.objects.filter(camp2_code__startswith=prefix).update(camp2_code=None)

        assigned_count = 0
        waived_initial_count = len(waived_initial_rows)
        waived_extra_count = len(waived_extra_cands)

        ordered_code_entries = [(entry['cand'], 'ยืนยันเข้าอบรม') for entry in confirmed_rows] + [
            (entry['cand'], 'สละสิทธิ์เข้าอบรม รอใช้สิทธิ์สอบท้ายค่าย 2 ในปีการศึกษาถัดไป')
            for entry in waived_initial_rows
        ]
        for idx, (cand, note_text) in enumerate(ordered_code_entries, start=1):
            km_code = f'{prefix}{idx:02d}'
            u = cand.user
            u.camp2_code = km_code
            u.save(update_fields=['camp2_code'])
            cand.assigned_camp2_code = km_code
            cand.note = note_text
            cand.save(update_fields=['assigned_camp2_code', 'note', 'updated_at'])
            assigned_count += 1

        for cand in waived_extra_cands:
            cand.assigned_camp2_code = ''
            cand.note = 'สละสิทธิ์กรณีพิเศษ กลับไปใช้สิทธิ์สอบท้ายค่าย 1 ในปีถัดไป'
            cand.save(update_fields=['assigned_camp2_code', 'note', 'updated_at'])

        wf.codes_assigned = True
        wf.codes_assigned_at = timezone.now()
        wf.codes_assigned_by = admin
        wf.save(update_fields=['codes_assigned', 'codes_assigned_at', 'codes_assigned_by', 'updated_at'])
        return wf, assigned_count, len(confirmed_rows), waived_initial_count, waived_extra_count


def cancel_camp2_codes(year, admin):
    """ยกเลิกขั้นตอน 1.3: ล้างเลขประจำตัวค่าย 2 ของปีการศึกษานี้ เพื่อกลับไปแก้ไข 1.2 หรือ 1.1 ได้"""
    year_int = int(year)
    prefix = f'{str(year_int)[-2:]}KM'
    with transaction.atomic():
        wf = _get_or_lock_workflow(year_int)
        if not wf.codes_assigned:
            raise FoodError('ยังไม่ได้กำหนดเลขประจำตัวค่าย 2 (1.3)')

        User.objects.filter(camp2_code__startswith=prefix).update(camp2_code=None)
        Camp2Candidate.objects.filter(academic_year=year_int).update(assigned_camp2_code='', note='')
        wf.codes_assigned = False
        wf.codes_assigned_at = None
        wf.codes_assigned_by = None
        wf.save(update_fields=['codes_assigned', 'codes_assigned_at', 'codes_assigned_by', 'updated_at'])
        return wf


def cancel_camp2_extra(year, admin):
    """ยกเลิกขั้นตอน 1.2: ลบรายชื่อที่พิจารณาเข้าค่าย 2 เพิ่มเติมทั้งหมด (ต้องยกเลิก 1.3 ก่อน)"""
    year_int = int(year)
    with transaction.atomic():
        wf = _get_or_lock_workflow(year_int)
        if wf.codes_assigned:
            raise FoodError(
                'ไม่สามารถยกเลิกขั้นตอน 1.2 ได้ กรุณายกเลิกขั้นตอน 1.3 (กำหนดเลขประจำตัวค่าย 2) ก่อน'
            )
        extra_qs = Camp2Candidate.objects.filter(academic_year=year_int, source=Camp2Candidate.SOURCE_EXTRA)
        deleted_cnt = extra_qs.count()
        if not wf.extra_opened and deleted_cnt == 0:
            raise FoodError('ยังไม่มีการพิจารณาเข้าค่าย 2 เพิ่มเติม (1.2)')
        extra_qs.delete()
        wf.extra_opened = False
        wf.extra_opened_at = None
        wf.extra_opened_by = None
        wf.save(update_fields=['extra_opened', 'extra_opened_at', 'extra_opened_by', 'updated_at'])
        return wf, deleted_cnt


def cancel_camp2_confirmation(year, admin):
    """ยกเลิกขั้นตอน 1.1: ปิดระบบยืนยันสิทธิ์และล้างรายชื่อทั้งหมด (ต้องยกเลิก 1.3 และ 1.2 ก่อน)"""
    year_int = int(year)
    with transaction.atomic():
        wf = _get_or_lock_workflow(year_int)
        if wf.codes_assigned:
            raise FoodError(
                'ไม่สามารถยกเลิกขั้นตอน 1.1 ได้ กรุณายกเลิกขั้นตอน 1.3 (กำหนดเลขประจำตัวค่าย 2) → 1.2 (พิจารณาเพิ่มเติม) ก่อน'
            )
        if wf.extra_opened or Camp2Candidate.objects.filter(
            academic_year=year_int, source=Camp2Candidate.SOURCE_EXTRA
        ).exists():
            raise FoodError(
                'ไม่สามารถยกเลิกขั้นตอน 1.1 ได้ กรุณายกเลิกขั้นตอน 1.2 (พิจารณาเข้าค่าย 2 เพิ่มเติม) ก่อน'
            )
        if not wf.confirmation_opened and not Camp2Candidate.objects.filter(academic_year=year_int).exists():
            raise FoodError('ยังไม่ได้เปิดระบบยืนยันสิทธิ์ (1.1)')

        deleted_cnt, _ = Camp2Candidate.objects.filter(academic_year=year_int).delete()
        wf.confirmation_opened = False
        wf.confirmation_opened_at = None
        wf.confirmation_opened_by = None
        wf.save(update_fields=['confirmation_opened', 'confirmation_opened_at', 'confirmation_opened_by', 'updated_at'])
        return wf, deleted_cnt
