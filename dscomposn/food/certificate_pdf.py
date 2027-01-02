"""
สร้างเกียรติบัตรออนไลน์ (Online Certificate Generator)
สำหรับนักเรียน, วิทยากร, และคณะกรรมการ โครงการ สอวน. วิชาคอมพิวเตอร์

กฎการรับเกียรติบัตร (นักเรียน):
1. นักเรียนปัจจุบัน: is_current_camp_student(user, year) == True
2. ขาดอบรมไม่เกินที่กำหนด (absence_count(user, year) <= setting.max_absences) (นับเฉพาะวันอบรม)
3. เข้าสอบครบทุกครั้ง (เข้าสอบทุกช่วงเวลาสอบใน TrainingDate event_type='exam')
4. นักเรียนใช้สิทธิ์ ไม่ต้องพิจารณาส่วนนี้ (ไม่ได้รับเกียรติบัตร)
5. กฎสำคัญ: **ทุกคนที่ได้รับเกียรติบัตร หรือไม่ได้รับเกียรติบัตร จะได้รับสิทธิ์สอบท้ายค่าย**

รูปแบบเกียรติบัตร (ดึงการตั้งค่าจาก CertificateSetting ในฐานข้อมูล):
- รองรับรูปพื้นหลังเต็มหน้า A4 แนวนอน (กรณีไม่มีรูปพื้นหลังจะวาดกรอบมาตรฐานเป็น Fallback)
- วางเฉพาะข้อความ 4 ส่วนด้วยฟอนต์ TH Sarabun New ตามตำแหน่งแกน Y, ขนาดตัวอักษร, ตัวหนา และสี:
  1. ชื่อ นามสกุล
  2. โรงเรียน จังหวัด
  3. ข้อความรายละเอียด (เช่น ได้เข้าร่วมเป็น ... ค่าย ๑ สอวน. วิชาคอมพิวเตอร์) รองรับหลายบรรทัด
  4. ให้ไว้ ณ วันที่ (ใช้ร่วมกันทุกกลุ่ม ตั้งค่าที่เดียว)
"""
import csv
import io
import os
import re
import zipfile
from datetime import date

from django.urls import reverse
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from PIL import Image
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from composn.models import SystemSetting, User
from composn.templatetags.composn_tags import to_thai_num
from food.models import (
    AcademicYearConfig, Attendance, CertificateRecipient, CertificateRecord, CertificateSetting, TrainingDate,
    absence_count, current_year, is_current_camp_student, is_future_attendance_date, to_ce_date,
)
from food.signin_pdf import (
    _draw_logo_box, _ensure_thai_fonts, _load_logo_reader, shape_thai,
)


def _build_exam_slots_for_tds(exam_tds):
    slots = []
    for td in exam_tds:
        if is_future_attendance_date(td.date):
            continue
        ce_d = to_ce_date(td.date)
        if getattr(td, 'exam_period', TrainingDate.EXAM_BOTH) == TrainingDate.EXAM_MORNING:
            periods = [(Attendance.PERIOD_MORNING, 'ภาคเช้า')]
        elif getattr(td, 'exam_period', TrainingDate.EXAM_BOTH) == TrainingDate.EXAM_AFTERNOON:
            periods = [(Attendance.PERIOD_AFTERNOON, 'ภาคบ่าย')]
        else:
            periods = [(Attendance.PERIOD_MORNING, 'ภาคเช้า'), (Attendance.PERIOD_AFTERNOON, 'ภาคบ่าย')]
        date_str = ce_d.strftime('%d/%m/%Y')
        for p_code, p_lbl in periods:
            slots.append((ce_d, td.date, p_code, f'{date_str} ({p_lbl})'))
    return slots


def _evaluate_cert_eligibility_from_data(absences, max_abs, exam_slots, present_pairs):
    absence_passed = (absences <= max_abs)
    total_exam_slots = len(exam_slots)
    attended_exam_slots = 0
    missing_exam_details = []
    for ce_d, _raw_d, p_code, detail_lbl in exam_slots:
        if (ce_d, p_code) in present_pairs:
            attended_exam_slots += 1
        else:
            missing_exam_details.append(detail_lbl)
    exams_passed = (len(missing_exam_details) == 0)
    is_eligible = absence_passed and exams_passed
    reasons = []
    if not absence_passed:
        reasons.append(f'ขาดอบรม {absences} ภาคเวลา (เกินเกณฑ์สูงสุด {max_abs} ภาคเวลา)')
    if not exams_passed:
        reasons.append(f'ขาดสอบ {len(missing_exam_details)} ครั้ง: ' + ', '.join(missing_exam_details[:3]))
    reason_str = 'ผ่านเกณฑ์ได้รับเกียรติบัตร (ขาดอบรมไม่เกินเกณฑ์และเข้าสอบครบ)' if is_eligible else ' · '.join(reasons)
    return {
        'is_eligible': is_eligible,
        'is_current': True,
        'absences': absences,
        'max_absences': max_abs,
        'absence_passed': absence_passed,
        'total_exam_slots': total_exam_slots,
        'attended_exam_slots': attended_exam_slots,
        'missing_exams': missing_exam_details,
        'exams_passed': exams_passed,
        'final_exam_eligible': True,
        'reason': reason_str,
    }


def check_certificate_eligibility(user, year=None):
    """
    ตรวจสอบสิทธิ์การได้รับเกียรติบัตรออนไลน์ของนักเรียนในปีการศึกษาที่ระบุ
    คืนค่า dict รายละเอียดผลการตรวจสอบ
    """
    year = int(year) if year else current_year()
    max_abs = AcademicYearConfig.get_for_year(year).max_absences

    if not user or not getattr(user, 'is_active', False):
        return {
            'is_eligible': False,
            'is_current': False,
            'absences': 0,
            'max_absences': max_abs,
            'absence_passed': False,
            'total_exam_slots': 0,
            'attended_exam_slots': 0,
            'exams_passed': False,
            'final_exam_eligible': False,
            'reason': 'บัญชีนักเรียนถูกปิดการใช้งาน',
        }

    # 1. ตรวจว่าเป็นนักเรียนปัจจุบันหรือไม่ (นักเรียนใช้สิทธิ์ไม่พิจารณาส่วนนี้)
    is_current = (user.role == User.ROLE_MEMBER) and is_current_camp_student(user, year)
    if not is_current:
        return {
            'is_eligible': False,
            'is_current': False,
            'absences': 0,
            'max_absences': max_abs,
            'absence_passed': False,
            'total_exam_slots': 0,
            'attended_exam_slots': 0,
            'exams_passed': False,
            'final_exam_eligible': True,
            'reason': 'เป็นนักเรียนใช้สิทธิ์ (เกียรติบัตรสำหรับนักเรียนปัจจุบันเท่านั้น)',
        }

    # 2. ตรวจจำนวนครั้งที่ขาดอบรม + การเข้าสอบครบทุกครั้งด้วย Batch Query
    absences = absence_count(user, year)
    exam_tds = list(TrainingDate.objects.filter(academic_year=year, event_type=TrainingDate.TYPE_EXAM).order_by('date'))
    exam_slots = _build_exam_slots_for_tds(exam_tds)
    if exam_slots:
        exam_dates = list({d for s in exam_slots for d in (s[0], s[1])})
        present_pairs = {
            (to_ce_date(d_val), p_code)
            for d_val, p_code in Attendance.objects.filter(
                user=user, academic_year=year, date__in=exam_dates, status=Attendance.STATUS_PRESENT,
            ).values_list('date', 'session_period')
        }
    else:
        present_pairs = set()
    return _evaluate_cert_eligibility_from_data(absences, max_abs, exam_slots, present_pairs)


def get_certificate_data_for_students(year=None):
    """ดึงข้อมูลนักเรียนทุกคนในปีการศึกษา พร้อมสถานะเกียรติบัตรและสิทธิ์สอบท้ายค่าย (Batch Query ป้องกัน N+1)"""
    from django.db.models import Count
    from food.models import non_training_dates_for_year, score_members_for_year

    year = int(year) if year else current_year()
    max_abs = AcademicYearConfig.get_for_year(year).max_absences
    yy = f'{year % 100:02d}'

    members_qs, used_ids = score_members_for_year(year)
    members = list(members_qs)
    if not members:
        return []

    current_ids = []
    is_current_map = {}
    for m in members:
        code = (getattr(m, 'camp1_code', '') or '').upper()
        is_curr = (
            (m.role == User.ROLE_MEMBER)
            and (m.pk not in used_ids)
            and bool(code.startswith(yy) or getattr(m, 'academic_year', None) == year or getattr(m, 'base_academic_year', None) == year)
        )
        is_current_map[m.pk] = is_curr
        if is_curr:
            current_ids.append(m.pk)

    abs_map = {}
    present_by_user = {}
    all_tds = list(TrainingDate.objects.filter(academic_year=year).order_by('date'))
    exam_tds = [td for td in all_tds if td.event_type == TrainingDate.TYPE_EXAM]
    exam_slots = _build_exam_slots_for_tds(exam_tds)

    if current_ids:
        excl = {
            to_ce_date(td.date) for td in all_tds
            if td.event_type in (TrainingDate.TYPE_EXAM, TrainingDate.TYPE_HOLIDAY)
        }
        abs_qs = Attendance.objects.filter(
            user_id__in=current_ids, academic_year=year, status__in=Attendance.ABSENT_STATUSES,
        )
        if excl:
            abs_qs = abs_qs.exclude(date__in=excl)
        abs_map = dict(abs_qs.values('user_id').annotate(c=Count('id')).values_list('user_id', 'c'))

        if exam_slots:
            exam_dates = list({d for s in exam_slots for d in (s[0], s[1])})
            for uid, d_val, p_code in Attendance.objects.filter(
                user_id__in=current_ids, academic_year=year, date__in=exam_dates, status=Attendance.STATUS_PRESENT,
            ).values_list('user_id', 'date', 'session_period'):
                present_by_user.setdefault(uid, set()).add((to_ce_date(d_val), p_code))

    results = []
    for m in members:
        if not is_current_map.get(m.pk):
            elig = {
                'is_eligible': False,
                'is_current': False,
                'absences': 0,
                'max_absences': max_abs,
                'absence_passed': False,
                'total_exam_slots': 0,
                'attended_exam_slots': 0,
                'exams_passed': False,
                'final_exam_eligible': True,
                'reason': 'เป็นนักเรียนใช้สิทธิ์ (เกียรติบัตรสำหรับนักเรียนปัจจุบันเท่านั้น)',
            }
        else:
            elig = _evaluate_cert_eligibility_from_data(
                abs_map.get(m.pk, 0),
                max_abs,
                exam_slots,
                present_by_user.get(m.pk, set()),
            )
        results.append({
            'user': m,
            'eligibility': elig,
            'is_eligible': elig['is_eligible'],
            'is_current': elig['is_current'],
            'final_exam_eligible': elig['final_exam_eligible'],
        })
    return results


# =============================================================================
# PDF Rendering Helpers
# =============================================================================
_HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


def _safe_hex_color(value, default='#000000'):
    """แปลงโค้ดสี Hex ให้เป็น ReportLab Color อย่างปลอดภัย"""
    val = str(value or '').strip()
    if not _HEX_RE.match(val):
        val = default
    return colors.HexColor(val)


def _load_background_reader(cert_setting):
    """โหลดรูปพื้นหลังเกียรติบัตรจาก ImageField เป็น ReportLab ImageReader (ย่อขนาดหากใหญ่เกิน A4 212dpi เพื่อคุมขนาดไฟล์ PDF)"""
    if not cert_setting or not cert_setting.background_image:
        return None
    try:
        path = cert_setting.background_image.path
    except Exception:
        return None
    if not path or not os.path.exists(path):
        return None
    try:
        img = Image.open(path)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            rgba = img.convert('RGBA')
            bg = Image.new('RGBA', rgba.size, (255, 255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            img = bg.convert('RGB')
        elif img.mode != 'RGB':
            img = img.convert('RGB')
        # ย่อรูปที่ความละเอียดเกินความจำเป็น (2000 px สำหรับ A4 แนวนอน) เพื่อคุมขนาดไฟล์ PDF และความเร็ว Batch
        max_w = 2000
        if img.width > max_w:
            new_h = max(1, int(round(img.height * (max_w / float(img.width)))))
            img = img.resize((max_w, new_h), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=85, optimize=True)
        buf.seek(0)
        return ImageReader(buf)
    except Exception:
        return None


def _draw_centered_fitted_line(c, text, center_x, y_top_mm, font_name, font_size, color_hex, max_width, page_height):
    """วาดข้อความ 1 บรรทัดกึ่งกลางแนวนอน ณ ตำแหน่งแกน Y (mm จากขอบบน) โดยย่อขนาดอัตโนมัติหากยาวเกินขอบ"""
    raw = str(text or '').strip()
    if not raw:
        return
    shaped = shape_thai(raw)
    if not shaped:
        return

    actual_size = max(10.0, float(font_size or 18.0))
    while actual_size > 10.0 and c.stringWidth(shaped, font_name, actual_size) > max_width:
        actual_size = max(10.0, actual_size - 0.5)

    y_center_pt = page_height - (float(y_top_mm) * mm)
    # capHeight ของ THSarabunNew ~ 476/1000 -> จัดให้จุดกึ่งกลางตัวอักษรตรงกับ y_center_pt
    baseline_y = y_center_pt - (0.24 * actual_size)

    c.setFont(font_name, actual_size)
    c.setFillColor(_safe_hex_color(color_hex))
    c.drawCentredString(center_x, baseline_y, shaped)


def _draw_fallback_chrome(c, entry, year, setting, font_reg, font_bold, width, height):
    """วาดกรอบและโลโก้มาตรฐานเมื่อยังไม่ได้อัปโหลดรูปพื้นหลัง (จัดวางเหนือ y=78mm และใต้ y=172mm เพื่อไม่ซ้อนข้อความ 4 ส่วน)"""
    margin = 12 * mm
    c.saveState()

    c.setStrokeColor(colors.HexColor('#b8860b'))
    c.setLineWidth(3.0)
    c.rect(margin, margin, width - 2 * margin, height - 2 * margin)

    inner_margin = margin + 3.5 * mm
    c.setStrokeColor(colors.HexColor('#0f4c5c'))
    c.setLineWidth(1.2)
    c.rect(inner_margin, inner_margin, width - 2 * inner_margin, height - 2 * inner_margin)

    corner_size = 8 * mm
    c.setStrokeColor(colors.HexColor('#b8860b'))
    c.setLineWidth(1.5)
    for cx, cy, dx, dy in [
        (inner_margin + 2 * mm, inner_margin + 2 * mm, 1, 1),
        (width - inner_margin - 2 * mm, inner_margin + 2 * mm, -1, 1),
        (inner_margin + 2 * mm, height - inner_margin - 2 * mm, 1, -1),
        (width - inner_margin - 2 * mm, height - inner_margin - 2 * mm, -1, -1),
    ]:
        c.line(cx, cy, cx + dx * corner_size, cy)
        c.line(cx, cy, cx, cy + dy * corner_size)
    c.restoreState()

    center_x = width / 2.0

    # โลโก้ 4 รูปด้านบน
    logo_w, logo_h = 20 * mm, 20 * mm
    logo_y = height - margin - 24 * mm
    readers = [r for r in (
        _load_logo_reader(field)
        for field in (setting.logo_school, setting.logo_kmitl, setting.logo_obec, setting.logo_posn, setting.logo_center)
    ) if r]
    if readers:
        spacing = 34 * mm
        start_x = center_x - ((len(readers) - 1) * spacing) / 2.0 - (logo_w / 2.0)
        for idx, rdr in enumerate(readers):
            _draw_logo_box(c, rdr, start_x + idx * spacing, logo_y, logo_w, logo_h)

    # ลายเซ็นด้านล่าง (ใต้ y=172mm)
    sig_y = height - 180 * mm
    c.setFont(font_bold, 14)
    c.setFillColor(colors.HexColor('#111111'))
    c.drawCentredString(center_x, sig_y, shape_thai(f'({setting.announcement_director_name})'))

    pos_lines = [line.strip() for line in (setting.announcement_director_position or '').splitlines() if line.strip()]
    c.setFont(font_reg, 11.5)
    c.setFillColor(colors.HexColor('#444444'))
    for idx, pl in enumerate(pos_lines[:2]):
        c.drawCentredString(center_x, sig_y - 4.5 * mm - (idx * 4.0 * mm), shape_thai(pl))


def _draw_qr_and_ref_code(c, ref_code, cert_setting, verify_base_url, font_reg, width, height):
    """วาด QR Code และเลขที่อ้างอิงเกียรติบัตรสำหรับสแกนตรวจสอบว่าเป็นเอกสารจากศูนย์อบรมจริง"""
    ref_code = (ref_code or '').strip()
    if not getattr(cert_setting, 'show_qr_verify', True) or not ref_code:
        return

    verify_path = reverse('food:certificate_verify', args=[ref_code])
    verify_url = (verify_base_url.rstrip('/') + verify_path) if verify_base_url else verify_path

    qr_size_mm = max(12.0, min(50.0, float(getattr(cert_setting, 'qr_size', 24.0) or 24.0)))
    qr_size_pt = qr_size_mm * mm
    x_pt = max(6 * mm, min(width - qr_size_pt - 6 * mm, float(getattr(cert_setting, 'qr_x', 252.0) or 252.0) * mm))
    y_top_pt = height - (max(6.0, min(200.0, float(getattr(cert_setting, 'qr_y', 164.0) or 164.0))) * mm)
    y_bottom_pt = max(11 * mm, y_top_pt - qr_size_pt)

    pad = 1.5 * mm
    c.saveState()
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor('#cbd5e1'))
    c.setLineWidth(0.5)
    c.rect(x_pt - pad, y_bottom_pt - pad, qr_size_pt + 2 * pad, qr_size_pt + 2 * pad, fill=1, stroke=1)
    c.restoreState()

    qr_widget = qr.QrCodeWidget(verify_url)
    bounds = qr_widget.getBounds()
    w_qr = max(1.0, bounds[2] - bounds[0])
    h_qr = max(1.0, bounds[3] - bounds[1])
    drawing = Drawing(qr_size_pt, qr_size_pt, transform=[qr_size_pt / w_qr, 0, 0, qr_size_pt / h_qr, 0, 0])
    drawing.add(qr_widget)
    renderPDF.draw(drawing, c, x_pt, y_bottom_pt)

    ref_fs = max(6.5, min(20.0, float(getattr(cert_setting, 'ref_code_font_size', 9.5) or 9.5)))
    ref_color = _safe_hex_color(getattr(cert_setting, 'ref_code_color', '#333333'), '#333333')
    label_cx = max(24 * mm, min(width - 24 * mm, x_pt + (qr_size_pt / 2.0)))

    c.setFillColor(ref_color)
    c.setFont(font_reg, max(6.5, ref_fs - 1.0))
    c.drawCentredString(label_cx, y_bottom_pt - 4.0 * mm, shape_thai('สแกนตรวจสอบเกียรติบัตร'))
    c.setFont(font_reg, ref_fs)
    c.drawCentredString(label_cx, y_bottom_pt - 7.8 * mm, shape_thai(f'เลขที่อ้างอิง: {ref_code}'))


def draw_certificate_entry(c, entry, year, setting, cert_setting, font_reg, font_bold, width, height,
                           bg_reader=None, verify_base_url=''):
    """วาดหน้าเกียรติบัตร 1 หน้า: พื้นหลัง + ข้อความส่วนหัว (1–2) + ข้อความหลัก (1–4) + QR & เลขที่อ้างอิง"""
    if bg_reader is not None:
        c.drawImage(bg_reader, 0, 0, width=width, height=height, preserveAspectRatio=False)
    else:
        _draw_fallback_chrome(c, entry, year, setting, font_reg, font_bold, width, height)

    center_x = width / 2.0
    max_width = width - 24 * mm

    # ข้อความส่วนหัว 1 (รองรับหลายบรรทัด): มูลนิธิ / ศูนย์อบรม
    h1_raw = cert_setting.render_text(getattr(cert_setting, 'header1_text', ''), year)
    h1_lines = [ln.strip() for ln in h1_raw.splitlines() if ln.strip()]
    if h1_lines:
        fh1 = font_bold if getattr(cert_setting, 'header1_bold', True) else font_reg
        h1_y = float(getattr(cert_setting, 'header1_y', 45.0) or 45.0)
        h1_sp = float(getattr(cert_setting, 'header1_line_spacing', 10.0) or 10.0)
        h1_fs = getattr(cert_setting, 'header1_font_size', 22.0) or 22.0
        h1_color = getattr(cert_setting, 'header1_color', '#0f4c5c') or '#0f4c5c'
        for idx, ln in enumerate(h1_lines):
            _draw_centered_fitted_line(
                c, ln, center_x, h1_y + (idx * h1_sp),
                fh1, h1_fs, h1_color, max_width, height,
            )

    # ข้อความส่วนหัว 2: ขอมอบเกียรติบัตรฉบับนี้ให้ไว้เพื่อแสดงว่า
    h2_text = cert_setting.render_text(getattr(cert_setting, 'header2_text', ''), year).strip()
    if h2_text:
        fh2 = font_bold if getattr(cert_setting, 'header2_bold', True) else font_reg
        _draw_centered_fitted_line(
            c, h2_text, center_x, getattr(cert_setting, 'header2_y', 71.0) or 71.0,
            fh2, getattr(cert_setting, 'header2_font_size', 24.0) or 24.0,
            getattr(cert_setting, 'header2_color', '#b8860b') or '#b8860b', max_width, height,
        )

    # ข้อ 1: ชื่อ นามสกุล
    f1 = font_bold if cert_setting.line1_bold else font_reg
    _draw_centered_fitted_line(
        c, entry.get('full_name', ''), center_x, cert_setting.line1_y,
        f1, cert_setting.line1_font_size, cert_setting.line1_color, max_width, height,
    )

    # ข้อ 2: โรงเรียน จังหวัด
    f2 = font_bold if cert_setting.line2_bold else font_reg
    _draw_centered_fitted_line(
        c, entry.get('school_province', ''), center_x, cert_setting.line2_y,
        f2, cert_setting.line2_font_size, cert_setting.line2_color, max_width, height,
    )

    # ข้อ 3: รายละเอียด (รองรับหลายบรรทัด)
    desc_raw = cert_setting.render_text(entry.get('description', ''), year)
    desc_lines = [ln.strip() for ln in desc_raw.splitlines()]
    while desc_lines and not desc_lines[-1]:
        desc_lines.pop()
    f3 = font_bold if cert_setting.line3_bold else font_reg
    spacing_mm = float(cert_setting.line3_line_spacing or 11.0)
    for idx, ln in enumerate(desc_lines):
        if not ln:
            continue
        _draw_centered_fitted_line(
            c, ln, center_x, float(cert_setting.line3_y) + (idx * spacing_mm),
            f3, cert_setting.line3_font_size, cert_setting.line3_color, max_width, height,
        )

    # ข้อ 4: ให้ไว้ ณ วันที่ (ใช้ร่วมกันทุกกลุ่ม ตั้งค่าที่เดียว)
    date_line = cert_setting.render_text(cert_setting.line4_text, year)
    f4 = font_bold if cert_setting.line4_bold else font_reg
    _draw_centered_fitted_line(
        c, date_line, center_x, cert_setting.line4_y,
        f4, cert_setting.line4_font_size, cert_setting.line4_color, max_width, height,
    )

    # QR Code และเลขที่อ้างอิงเกียรติบัตร
    _draw_qr_and_ref_code(c, entry.get('ref_code', ''), cert_setting, verify_base_url, font_reg, width, height)


def build_entries_certificate_pdf(entries, year, setting=None, cert_setting=None, verify_base_url=''):
    """สร้างเอกสาร PDF เกียรติบัตรจากรายการ entries (ใช้ร่วมกันทุกกลุ่ม)"""
    font_reg, font_bold = _ensure_thai_fonts()
    setting = setting or SystemSetting.get()
    cert_setting = cert_setting or CertificateSetting.get()
    bg_reader = _load_background_reader(cert_setting)

    buf = io.BytesIO()
    width, height = landscape(A4)
    c = canvas.Canvas(buf, pagesize=landscape(A4))
    c.setTitle(f'เกียรติบัตร สอวน.คอมพิวเตอร์ ค่าย 1 ปีการศึกษา {year}')

    count = 0
    for entry in entries:
        draw_certificate_entry(
            c, entry, year, setting, cert_setting, font_reg, font_bold, width, height,
            bg_reader=bg_reader, verify_base_url=verify_base_url,
        )
        c.showPage()
        count += 1

    if count == 0:
        c.drawString(100, 100, 'No certificate')
        c.showPage()

    c.save()
    buf.seek(0)
    return buf.getvalue()


def build_student_cert_entry(user, year, cert_setting=None):
    """สร้างข้อมูลเกียรติบัตรสำหรับนักเรียน 1 คน พร้อมออกเลขที่อ้างอิง"""
    cert_setting = cert_setting or CertificateSetting.get()
    rec = CertificateRecord.issue_for_student(user, year, cert_setting)
    return {
        'full_name': user.get_full_name(),
        'school_province': cert_setting.format_student_school(user.school_name),
        'description': cert_setting.student_line3_text,
        'code': getattr(user, 'camp1_code', ''),
        'ref_code': rec.ref_code,
    }


def build_recipient_cert_entry(rec, cert_setting=None):
    """สร้างข้อมูลเกียรติบัตรสำหรับวิทยากร/คณะกรรมการ 1 คน พร้อมออกเลขที่อ้างอิง"""
    cert_setting = cert_setting or CertificateSetting.get()
    cert_rec = CertificateRecord.issue_for_recipient(rec, cert_setting)
    return {
        'full_name': rec.full_name,
        'school_province': rec.school_province,
        'description': rec.resolved_description(cert_setting),
        'code': '',
        'ref_code': cert_rec.ref_code,
    }


def build_certificate_pdf(students_data, year, setting=None, cert_setting=None, verify_base_url=''):
    """สร้างเอกสาร PDF เกียรติบัตรออนไลน์สำหรับนักเรียน พร้อมออกเลขที่อ้างอิงและ QR Code ตรวจสอบ"""
    cert_setting = cert_setting or CertificateSetting.get()
    entries = [
        build_student_cert_entry(item['user'] if isinstance(item, dict) else item, year, cert_setting)
        for item in students_data
    ]
    return build_entries_certificate_pdf(
        entries, year, setting=setting, cert_setting=cert_setting, verify_base_url=verify_base_url,
    )


def build_recipients_certificate_pdf(recipients, year, setting=None, cert_setting=None, verify_base_url=''):
    """สร้างเอกสาร PDF เกียรติบัตรสำหรับกลุ่มวิทยากรและคณะกรรมการ พร้อมออกเลขที่อ้างอิงและ QR Code ตรวจสอบ"""
    cert_setting = cert_setting or CertificateSetting.get()
    entries = [build_recipient_cert_entry(rec, cert_setting) for rec in recipients]
    return build_entries_certificate_pdf(
        entries, year, setting=setting, cert_setting=cert_setting, verify_base_url=verify_base_url,
    )


def _safe_zip_filename(text, fallback='certificate'):
    """ปรับชื่อไฟล์ PDF ภายใน ZIP ให้ปลอดภัยกับ Windows/macOS และยังคงอักษรไทยครบถ้วน"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', str(text or ''))
    cleaned = re.sub(r'\s+', '_', cleaned).strip(' ._')
    if len(cleaned) > 120:
        cleaned = cleaned[:120].rstrip(' ._')
    return cleaned or fallback


def build_certificates_zip(items, year, setting=None, cert_setting=None, verify_base_url=''):
    """
    สร้างไฟล์ ZIP รวมเกียรติบัตร PDF แยกเป็นรายบุคคล (1 ไฟล์ PDF ต่อ 1 คน)
    items: list of {'entry': dict, 'folder': str (ไม่บังคับ), 'filename': str}
    """
    font_reg, font_bold = _ensure_thai_fonts()
    setting = setting or SystemSetting.get()
    cert_setting = cert_setting or CertificateSetting.get()
    bg_reader = _load_background_reader(cert_setting)

    zip_buf = io.BytesIO()
    width, height = landscape(A4)
    used_paths = set()

    with zipfile.ZipFile(zip_buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, item in enumerate(items, 1):
            entry = item['entry']
            folder = _safe_zip_filename(item.get('folder') or '', fallback='') if item.get('folder') else ''
            raw_stem = str(item.get('filename') or f'certificate_{idx}')
            if raw_stem.lower().endswith('.pdf'):
                raw_stem = raw_stem[:-4]
            stem = _safe_zip_filename(raw_stem, fallback=f'certificate_{idx}')

            arc_base = f'{folder}/{stem}' if folder else stem
            arcname = f'{arc_base}.pdf'
            dup_i = 2
            while arcname.lower() in used_paths:
                arcname = f'{arc_base}_{dup_i}.pdf'
                dup_i += 1
            used_paths.add(arcname.lower())

            pdf_buf = io.BytesIO()
            c = canvas.Canvas(pdf_buf, pagesize=landscape(A4))
            c.setTitle(f"{entry.get('full_name', '')} - เกียรติบัตร {year}")
            draw_certificate_entry(
                c, entry, year, setting, cert_setting, font_reg, font_bold, width, height,
                bg_reader=bg_reader, verify_base_url=verify_base_url,
            )
            c.showPage()
            c.save()
            zf.writestr(arcname, pdf_buf.getvalue())

    zip_buf.seek(0)
    return zip_buf.getvalue()


# =============================================================================
# Excel / CSV Upload Parser (วิทยากร & คณะกรรมการ)
# =============================================================================
_RECIPIENT_HEADER_ALIASES = {
    'ประเภท': 'recipient_type',
    'กลุ่ม': 'recipient_type',
    'บทบาท': 'recipient_type',
    'ประเภทผู้รับ': 'recipient_type',
    'type': 'recipient_type',
    'recipient_type': 'recipient_type',
    'group': 'recipient_type',
    'role': 'recipient_type',
    'category': 'recipient_type',
    'ชื่อ-นามสกุล': 'full_name',
    'ชื่อ - นามสกุล': 'full_name',
    'ชื่อ นามสกุล': 'full_name',
    'ชื่อนามสกุล': 'full_name',
    'ชื่อ-สกุล': 'full_name',
    'ชื่อ - สกุล': 'full_name',
    'ชื่อ สกุล': 'full_name',
    'ชื่อสกุล': 'full_name',
    'ผู้รับเกียรติบัตร': 'full_name',
    'ชื่อผู้รับ': 'full_name',
    'full_name': 'full_name',
    'fullname': 'full_name',
    'name': 'full_name',
    'recipient_name': 'full_name',
    'คำนำหน้า': 'prefix',
    'คำนำหน้าชื่อ': 'prefix',
    'ยศ/คำนำหน้า': 'prefix',
    'prefix': 'prefix',
    'title': 'prefix',
    'ชื่อ': 'first_name',
    'ชื่อจริง': 'first_name',
    'first_name': 'first_name',
    'firstname': 'first_name',
    'นามสกุล': 'last_name',
    'สกุล': 'last_name',
    'last_name': 'last_name',
    'lastname': 'last_name',
    'surname': 'last_name',
    'โรงเรียน จังหวัด': 'school_province',
    'โรงเรียน/จังหวัด': 'school_province',
    'โรงเรียน-จังหวัด': 'school_province',
    'โรงเรียน/หน่วยงาน': 'school_province',
    'โรงเรียน/สังกัด': 'school_province',
    'โรงเรียน': 'school_province',
    'ชื่อโรงเรียน': 'school_province',
    'หน่วยงาน': 'school_province',
    'สังกัด': 'school_province',
    'สถานศึกษา': 'school_province',
    'school_province': 'school_province',
    'school': 'school_province',
    'organization': 'school_province',
    'affiliation': 'school_province',
    'จังหวัด': 'province',
    'province': 'province',
    'รายละเอียด': 'description',
    'รายละเอียด (ข้อ 3)': 'description',
    'รายละเอียด (ข้อ 3 - เว้นว่างใช้ค่าเริ่มต้น)': 'description',
    'ข้อความ': 'description',
    'ข้อความที่ 3': 'description',
    'ได้เข้าร่วมเป็น': 'description',
    'หน้าที่': 'description',
    'ตำแหน่ง': 'description',
    'description': 'description',
    'detail': 'description',
    'details': 'description',
    'position': 'description',
}
_COMPACT_RECIPIENT_HEADER_ALIASES = {
    re.sub(r'[\s_\-/]+', '', k.lower()): v for k, v in _RECIPIENT_HEADER_ALIASES.items()
}
_RECIPIENT_FIELD_LABELS_TH = {
    'recipient_type': 'ประเภท',
    'full_name': 'ชื่อ-นามสกุล',
    'prefix': 'คำนำหน้า',
    'first_name': 'ชื่อ',
    'last_name': 'นามสกุล',
    'school_province': 'โรงเรียน จังหวัด',
    'province': 'จังหวัด',
    'description': 'รายละเอียด',
}


def _resolve_recipient_header(raw_header):
    """จับคู่ชื่อหัวคอลัมน์จาก Excel/CSV สำหรับวิทยากร/คณะกรรมการ (รองรับวงเล็บ เครื่องหมาย และเว้นวรรคต่างกัน)"""
    s = str(raw_header or '').strip()
    if not s:
        return None
    norm = ' '.join(s.lower().split()).strip('*:：• ')
    if not norm:
        return None
    if norm in _RECIPIENT_HEADER_ALIASES:
        return _RECIPIENT_HEADER_ALIASES[norm]
    stripped = re.sub(r'\s*[\(\[].*?[\)\]]', '', norm).strip('*:：• ')
    if stripped in _RECIPIENT_HEADER_ALIASES:
        return _RECIPIENT_HEADER_ALIASES[stripped]
    compact = re.sub(r'[\s_\-/]+', '', stripped)
    return _COMPACT_RECIPIENT_HEADER_ALIASES.get(compact)


def recipients_template_workbook(lang='th'):
    """สร้างไฟล์ Template Excel สำหรับนำเข้ารายชื่อวิทยากร / คณะกรรมการ"""
    from composn.excel import build_workbook

    if lang == 'en':
        headers = ['recipient_type', 'full_name', 'school_province', 'description']
    else:
        headers = ['ประเภท', 'ชื่อ-นามสกุล', 'โรงเรียน จังหวัด', 'รายละเอียด']
    sample_rows = [
        ['วิทยากร', 'นายณัฏฐ์กวี ลืนภูเขียว', 'โรงเรียนไตรมิตรวิทยาลัย กรุงเทพมหานคร', ''],
        ['คณะกรรมการ', 'นายอรรถธรรม ตั้งปริมณฑล', 'โรงเรียนเทพศิรินทร์ กรุงเทพมหานคร', ''],
    ]
    guide_headers = ['ลำดับคอลัมน์', 'ชื่อหัวตาราง (ภาษาไทย)', 'ชื่อหัวตาราง (ภาษาอังกฤษ)', 'คำอธิบาย', 'ตัวอย่าง']
    guide_rows = [
        ['A', 'ประเภท', 'recipient_type', 'ระบุ "วิทยากร" หรือ "คณะกรรมการ" (หากไม่มีคอลัมน์นี้จะใช้กลุ่มที่เลือกในหน้าต่างนำเข้า)', 'วิทยากร'],
        ['B', 'ชื่อ-นามสกุล', 'full_name', 'ชื่อ-นามสกุล หรือแยกเป็นคอลัมน์ "คำนำหน้า", "ชื่อ", "นามสกุล" ก็ได้ (บังคับ)', 'นายณัฏฐ์กวี ลืนภูเขียว'],
        ['C', 'โรงเรียน จังหวัด', 'school_province', 'โรงเรียน/หน่วยงานและจังหวัด หรือแยกเป็นคอลัมน์ "โรงเรียน" และ "จังหวัด" ก็ได้', 'โรงเรียนไตรมิตรวิทยาลัย กรุงเทพมหานคร'],
        ['D', 'รายละเอียด', 'description', 'ข้อความข้อ 3 บนเกียรติบัตร (เว้นว่างไว้เพื่อใช้ข้อความเริ่มต้นจากหน้าตั้งค่าเกียรติบัตร)', ''],
        ['-', '-', '-', 'หมายเหตุ: คอลัมน์ในไฟล์ที่นำเข้าไม่จำเป็นต้องเรียงตาม Template ระบบตรวจสอบตามชื่อหัวคอลัมน์ให้อัตโนมัติ (รองรับ .xlsx และ .csv คอลัมน์อื่นที่ไม่เกี่ยวข้องจะถูกข้าม)', '-'],
    ]
    return build_workbook([
        ('รายชื่อวิทยากร_คณะกรรมการ', headers, sample_rows),
        ('คำอธิบายการกรอกข้อมูล', guide_headers, guide_rows),
    ])


def _normalize_recipient_type(raw_val, default_type):
    val = str(raw_val or '').strip().lower()
    if not val:
        return default_type
    if 'วิทยากร' in val or 'lecturer' in val:
        return CertificateRecipient.TYPE_LECTURER
    if 'กรรมการ' in val or 'committee' in val:
        return CertificateRecipient.TYPE_COMMITTEE
    return default_type


def _is_explicit_recipient_type(raw_val):
    val = str(raw_val or '').strip().lower()
    return any(k in val for k in ('วิทยากร', 'lecturer', 'กรรมการ', 'committee'))


def parse_recipients_upload_with_meta(uploaded_file, default_type=CertificateRecipient.TYPE_LECTURER):
    """
    อ่านรายชื่อวิทยากร / คณะกรรมการ จากไฟล์ Excel (.xlsx) หรือ CSV (.csv)
    รองรับการสลับลำดับคอลัมน์โดยตรวจจับจากชื่อหัวคอลัมน์
    คืนค่า (rows_list, errors_list, meta)
    """
    max_upload_bytes = 10 * 1024 * 1024
    max_upload_rows = 5000
    name = (getattr(uploaded_file, 'name', '') or '').lower()
    fsize = getattr(uploaded_file, 'size', None)
    if fsize is not None and fsize > max_upload_bytes:
        return [], ['ไฟล์มีขนาดใหญ่เกินกำหนด (สูงสุด 10 MB)'], {}
    if hasattr(uploaded_file, 'seek'):
        uploaded_file.seek(0)
    raw_rows = []
    if name.endswith('.csv'):
        raw_bytes = uploaded_file.read(max_upload_bytes + 1)
        if isinstance(raw_bytes, (bytes, str)) and len(raw_bytes) > max_upload_bytes:
            return [], ['ไฟล์มีขนาดใหญ่เกินกำหนด (สูงสุด 10 MB)'], {}
        if isinstance(raw_bytes, bytes):
            text = None
            for enc in ('utf-8-sig', 'cp874', 'tis-620', 'utf-8'):
                try:
                    text = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                return [], ['ไม่สามารถอ่านรหัสภาษาในไฟล์ CSV ได้ กรุณาบันทึกเป็น UTF-8 หรือ Excel (.xlsx)'], {}
        else:
            text = str(raw_bytes)
        reader = csv.reader(io.StringIO(text))
        for idx, r in enumerate(reader, start=1):
            if idx > max_upload_rows:
                return [], [f'ไฟล์มีจำนวนแถวเกินกำหนด (สูงสุด {max_upload_rows} แถว)'], {}
            cells = [str(c or '').strip() for c in r]
            if any(cells):
                raw_rows.append((idx, cells))
    elif name.endswith('.xlsx'):
        try:
            wb = load_workbook(uploaded_file, read_only=True, data_only=True)
            ws = wb.worksheets[0]
            for idx, r in enumerate(ws.iter_rows(values_only=True), start=1):
                if idx > max_upload_rows:
                    wb.close()
                    return [], [f'ไฟล์มีจำนวนแถวเกินกำหนด (สูงสุด {max_upload_rows} แถว)'], {}
                cells = [
                    str(int(c)) if (isinstance(c, float) and c.is_integer()) else (str(c).strip() if c is not None else '')
                    for c in r
                ]
                if any(cells):
                    raw_rows.append((idx, cells))
            wb.close()
        except Exception as exc:
            return [], [f'ไม่สามารถอ่านไฟล์ Excel ได้: {exc}'], {}
    else:
        return [], ['รองรับเฉพาะไฟล์ .xlsx หรือ .csv เท่านั้น'], {}

    if not raw_rows:
        return [], ['ไม่พบข้อมูลในไฟล์'], {}

    # ค้นหาแถวหัวตารางในช่วง 10 แถวแรกที่ไม่ว่าง (รองรับแถวหัวเรื่องด้านบนและคอลัมน์เรียงสลับกัน)
    header_pos = None
    best_resolved = []
    best_score = -1
    for pos, (_, cells) in enumerate(raw_rows[:10]):
        resolved = [_resolve_recipient_header(c) for c in cells]
        keys = {k for k in resolved if k}
        if 'full_name' in keys or 'first_name' in keys or len(keys) >= 2:
            score = len(keys) * 2 + (3 if ('full_name' in keys or 'first_name' in keys) else 0)
            if score > best_score:
                best_score = score
                header_pos = pos
                best_resolved = resolved
                if 'full_name' in keys or 'first_name' in keys:
                    break

    header_map = {}
    matched_columns = []
    ignored_columns = []
    if header_pos is not None:
        header_cells = raw_rows[header_pos][1]
        for idx, key in enumerate(best_resolved):
            orig_h = header_cells[idx].strip() if idx < len(header_cells) else ''
            if key and key not in header_map:
                header_map[key] = idx
                matched_columns.append({
                    'col_letter': get_column_letter(idx + 1),
                    'header': orig_h,
                    'field': key,
                    'label': _RECIPIENT_FIELD_LABELS_TH.get(key, key),
                })
            elif orig_h:
                ignored_columns.append(f'{orig_h} (ข้าม)')

    has_header = bool(header_map)
    meta = {
        'has_header': has_header,
        'matched_columns': matched_columns,
        'ignored_columns': ignored_columns,
    }
    if has_header and 'full_name' not in header_map and 'first_name' not in header_map:
        return [], ['ไฟล์ขาดคอลัมน์ชื่อ-นามสกุล (รองรับหัวคอลัมน์ "ชื่อ-นามสกุล" หรือ "ชื่อ" + "นามสกุล")'], meta

    data_rows = raw_rows[header_pos + 1:] if has_header else raw_rows

    parsed, errors = [], []
    for row_no, r in data_rows:
        if not any(r):
            continue

        def _get(col_key):
            i = header_map.get(col_key)
            return r[i].strip() if (i is not None and i < len(r)) else ''

        if has_header:
            rtype = _normalize_recipient_type(_get('recipient_type'), default_type)
            full_name = _get('full_name')
            if not full_name:
                fn = _get('first_name')
                ln = _get('last_name')
                pref = _get('prefix')
                if fn or ln:
                    name_part = f'{pref}{fn}'.strip() if (pref and not fn.startswith(pref)) else fn
                    full_name = f'{name_part} {ln}'.strip()
            school = _get('school_province')
            prov = _get('province')
            if school and prov and prov not in school:
                school = f'{school} {prov}'
            elif not school and prov:
                school = prov
            desc = _get('description')
        else:
            # ไม่มีหัวตาราง: เช็กว่าคอลัมน์แรกเป็นประเภทหรือไม่
            if len(r) >= 2 and _is_explicit_recipient_type(r[0]):
                rtype = _normalize_recipient_type(r[0], default_type)
                full_name = r[1] if len(r) > 1 else ''
                school = r[2] if len(r) > 2 else ''
                desc = r[3] if len(r) > 3 else ''
            else:
                rtype = default_type
                full_name = r[0] if len(r) > 0 else ''
                school = r[1] if len(r) > 1 else ''
                desc = r[2] if len(r) > 2 else ''

        if not full_name:
            errors.append(f'แถวที่ {row_no}: ไม่มีชื่อ-นามสกุล')
            continue

        parsed.append({
            'recipient_type': rtype,
            'full_name': full_name[:200],
            'school_province': school[:255],
            'description': desc,
        })

    if not parsed and not errors:
        errors.append('ไม่พบรายชื่อที่นำเข้าได้ในไฟล์')
    return parsed, errors, meta


def parse_recipients_upload(uploaded_file, default_type=CertificateRecipient.TYPE_LECTURER):
    """
    อ่านรายชื่อวิทยากร / คณะกรรมการ จากไฟล์ Excel (.xlsx) หรือ CSV (.csv)
    คืนค่า (rows_list, errors_list) โดยแต่ละแถวมี keys:
    {'recipient_type', 'full_name', 'school_province', 'description'}
    """
    parsed, errors, _ = parse_recipients_upload_with_meta(uploaded_file, default_type=default_type)
    return parsed, errors
