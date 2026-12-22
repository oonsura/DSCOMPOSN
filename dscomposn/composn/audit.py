"""
Audit Log helper — บันทึกการกระทำสำคัญลงฐานข้อมูล และไฟล์ใน audit_logs/
"""
import json
import logging
import threading

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)
_AUDIT_FILE_LOCK = threading.Lock()

ACTION_LABELS = {
    'login': 'เข้าสู่ระบบ',
    'logout': 'ออกจากระบบ',
    'login_failed': 'เข้าสู่ระบบไม่สำเร็จ',
    'login_blocked': 'ระงับการเข้าสู่ระบบชั่วคราว (ลองผิดเกินกำหนด)',
    'login_unlock': 'Admin ปลดล็อกการเข้าสู่ระบบ',
    'session_kicked': 'ถูกออกจากระบบ (Login จากเครื่องอื่น)',
    'change_password': 'เปลี่ยนรหัสผ่าน',
    'reset_password': 'Reset รหัสผ่าน',
    'set_password': 'Admin ตั้งรหัสผ่าน',
    'create_user': 'เพิ่มผู้ใช้',
    'update_user': 'แก้ไขข้อมูลผู้ใช้',
    'delete_user': 'ลบผู้ใช้',
    'toggle_user': 'เปิด/ปิดการใช้งานผู้ใช้',
    'update_profile': 'แก้ไขโปรไฟล์ตนเอง',
    'import': 'Import ข้อมูล',
    'import_students': 'Import ข้อมูลนักเรียน',
    'import_camp2': 'Import รหัสค่าย 2',
    'import_scores': 'Import คะแนน',
    'delete_camp2': 'ลบรหัสค่าย 2',
    'calculate_level': 'คำนวณระดับชั้น',
    'confirm_rights': 'ยืนยันใช้สิทธิ์',
    'cancel_rights': 'ยกเลิกการใช้สิทธิ์',
    'import_rights': 'นำเข้าผู้ใช้สิทธิ์ (ค่าย 1)',
    'waive_rights': 'สละสิทธิ์ (ไม่ยืนยันในรอบ)',
    'open_round': 'เปิดรอบใช้สิทธิ์',
    'close_round': 'ปิดรอบใช้สิทธิ์',
    'delete_use_record': 'ลบบันทึกการใช้สิทธิ์',
    'restore_record': 'กู้คืนข้อมูล',
    'school_request': 'ส่งคำขอแก้ไขชื่อโรงเรียน',
    'school_approve': 'อนุมัติชื่อโรงเรียน',
    'school_reject': 'ไม่อนุมัติชื่อโรงเรียน',
    'school_clear': 'เคลียร์สถานะคำขอโรงเรียน',
    'level_request': 'ส่งคำขอแก้ไขระดับชั้น',
    'level_approve': 'อนุมัติแก้ไขระดับชั้น',
    'level_reject': 'ไม่อนุมัติแก้ไขระดับชั้น',
    'level_clear': 'เคลียร์สถานะคำขอระดับชั้น',
    'update_settings': 'แก้ไขตั้งค่าระบบ',
    'save_attendance': 'บันทึกเวลาเรียน',
    'delete_attendance': 'ลบบันทึกเวลาเรียน',
    'save_score': 'บันทึกคะแนน',
    'delete_score': 'ลบคะแนน',
    'score_category': 'จัดการหมวดคะแนน',
    'backup': 'สำรองข้อมูล',
    'full_backup': 'สำรองฐานข้อมูลทั้งระบบ (.zip)',
    'restore_backup': 'กู้คืนฐานข้อมูลทั้งระบบ',
    'delete_backup': 'ลบไฟล์สำรอง',
    'export': 'Export ข้อมูล',
    'food_order': 'จัดการรายการอาหาร',
    'food_select': 'เลือกอาหาร',
    'toggle_cert_publish': 'เปิด/ปิดการแสดงเกียรติบัตร',
    'exam_room_create': 'สร้างห้องสอบ',
    'exam_room_delete': 'ลบห้องสอบ',
    'exam_plan_toggle': 'เปิด/ปิดแสดงที่นั่งสอบ',
    'exam_plan_clear': 'ล้างการจัดที่นั่งสอบ',
    'exam_plan_delete': 'ลบรอบจัดที่นั่งสอบ',
    'exam_room_plan_toggle': 'เปิด/ปิดห้องสอบในวันสอบ',
    'exam_save_proctors': 'บันทึกวิทยากรคุมสอบ',
    'exam_auto_assign_room': 'จัดที่นั่งสอบรายห้อง',
    'exam_auto_assign_multi': 'จัดที่นั่งสอบแบบหลายห้อง',
    'exam_clear_room': 'ล้างที่นั่งสอบในห้อง',
    'exam_seat_assign': 'จัดผู้เข้าสอบลงที่นั่ง',
    'exam_seat_cancel': 'ยกเลิกที่นั่งสอบ',
    'exam_seat_move_swap': 'ย้าย/สลับที่นั่งสอบ',
    'exam_seating_export': 'ส่งออกข้อมูลที่นั่งสอบ',
    'cert_revoke': 'เพิกถอน/คืนสิทธิ์เกียรติบัตร',
    'survey_manage': 'จัดการแบบสอบถามในค่าย',
    'admin_view_as': 'ดูมุมมองผู้ใช้ (View As)',
    'create_activity_group_session': 'สร้างชุดจับกลุ่มกิจกรรม',
    'delete_activity_group_session': 'ลบชุดจับกลุ่มกิจกรรม',
    'create_masterlogic_game': 'สร้างเกม MasterLogic',
    'delete_masterlogic_game': 'ลบเกม MasterLogic',
    'create_positionx_game': 'สร้างเกม Position X',
    'delete_positionx_game': 'ลบเกม Position X',
    'create_trophyline_game': 'สร้างเกม Trophy Line',
    'delete_trophyline_game': 'ลบเกม Trophy Line',
    'create_fruitbasket_game': 'สร้างเกม Fruit Basket',
    'delete_fruitbasket_game': 'ลบเกม Fruit Basket',
    'save_activity_game_app': 'ตั้งค่าเกมกิจกรรม',
    'delete_activity_game_app': 'ลบเกมกิจกรรม',
    'create_custom_game_session': 'สร้างรอบเกมกำหนดเอง',
    'delete_custom_game_session': 'ลบรอบเกมกำหนดเอง',
    'camp2_manage': 'จัดการค่าย 2',
    'camp2_confirm': 'ยืนยันสิทธิ์เข้าค่าย 2',
    'assign_camp1_codes': 'กำหนดรหัสค่าย 1',
    'cancel_camp1_codes': 'ยกเลิกกำหนดรหัสค่าย 1',
    'announcement_update': 'แก้ไขประกาศข้อกำหนด',
    'unauthorized_access': 'พยายามเข้าถึงโดยไม่มีสิทธิ์',
}


def get_client_ip(request):
    if request is None:
        return ''
    remote_addr = request.META.get('REMOTE_ADDR', '') or ''
    trusted = set(getattr(settings, 'TRUSTED_PROXY_IPS', []) or [])
    if remote_addr in trusted:
        xff = request.META.get('HTTP_X_FORWARDED_FOR')
        if xff:
            return xff.split(',')[0].strip()
    return remote_addr


def _to_text(value):
    if value is None or value == '':
        return ''
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def log_action(user, action, target=None, target_model='', target_id=None,
               old_value=None, new_value=None, request=None):
    """บันทึก Audit Log (ห้ามทำให้งานหลักล้ม)"""
    from .models import AuditLog

    if target is not None:
        target_model = target_model or target.__class__.__name__
        target_id = target_id if target_id is not None else getattr(target, 'pk', None)
    if user is not None and not getattr(user, 'is_authenticated', False):
        user = None
    impersonator = getattr(request, 'impersonator', None) if request is not None else None
    if impersonator and getattr(impersonator, 'is_authenticated', False):
        if isinstance(new_value, dict):
            new_value = {**new_value, 'impersonated_by': impersonator.camp1_code}
        elif new_value not in (None, ''):
            new_value = {'detail': new_value, 'impersonated_by': impersonator.camp1_code}
        else:
            new_value = {'impersonated_by': impersonator.camp1_code}
    try:
        entry = AuditLog.objects.create(
            user=user, action=action, target_model=target_model or '',
            target_id=target_id, old_value=_to_text(old_value), new_value=_to_text(new_value),
            ip_address=get_client_ip(request),
        )
    except Exception:  # pragma: no cover
        logger.exception('ไม่สามารถบันทึก AuditLog')
        return None
    if action in ('login', 'login_failed', 'login_unlock'):
        cache.delete('dscomposn:auth_lockout_scan')
    _write_file(entry)
    return entry


def _write_file(entry):
    try:
        log_dir = settings.AUDIT_LOG_DIR
        log_dir.mkdir(parents=True, exist_ok=True)
        now = timezone.localtime(entry.created_at)
        path = log_dir / f'audit_{now:%Y-%m-%d}.log'
        line = '\t'.join([
            now.strftime('%Y-%m-%d %H:%M:%S'),
            entry.user.camp1_code if entry.user else '-',
            entry.action,
            f'{entry.target_model}#{entry.target_id or ""}',
            entry.ip_address or '-',
            (entry.old_value or '').replace('\n', ' ')[:500],
            '=>',
            (entry.new_value or '').replace('\n', ' ')[:500],
        ])
        with _AUDIT_FILE_LOCK:
            with open(path, 'a', encoding='utf-8') as fh:
                fh.write(line + '\n')
    except Exception:  # pragma: no cover
        logger.exception('ไม่สามารถเขียนไฟล์ audit log')


def model_snapshot(obj, fields):
    data = {}
    for f in fields:
        v = getattr(obj, f, None)
        data[f] = v.isoformat() if hasattr(v, 'isoformat') else v
    return data


def diff_snapshot(old, new):
    old_d = {k: v for k, v in old.items() if new.get(k) != v}
    new_d = {k: new[k] for k in old_d}
    return old_d, new_d
