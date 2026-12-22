"""หน้าจัดการ "คลังข้อมูลรายปี" — สำรอง/กู้คืนรายปี + ตั้งค่า Google Drive + สถานะไฟล์ (เฉพาะ Admin)"""
from django.conf import settings
from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render

from . import drive_upload, year_archive
from .audit import log_action
from .decorators import admin_required
from .models import DriveBackupSetting, SystemSetting, User, YearArchive
from .system_backup import SystemBackupError


def _int_year(raw):
    try:
        y = int(raw)
    except (TypeError, ValueError):
        return None
    return y if 2500 <= y <= 2700 else None


def _run_async():
    return not getattr(settings, 'TESTING', False)


@admin_required
def year_archives(request):
    drive = DriveBackupSetting.get()
    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'upload_sa_key':
            f = request.FILES.get('sa_key_file')
            if not f:
                messages.error(request, 'กรุณาเลือกไฟล์ Service Account key (.json)')
                return redirect('composn:admin_year_archives')
            raw = f.read(drive_upload.MAX_SA_KEY_BYTES + 1)
            try:
                email = drive_upload.save_uploaded_key(raw)
            except drive_upload.DriveUploadError as exc:
                messages.error(request, str(exc))
                return redirect('composn:admin_year_archives')
            log_action(request.user, 'full_backup', target_model='DriveBackupSetting',
                       new_value={'service_account_email': email}, request=request)
            messages.success(request, f'บันทึก Service Account ({email}) เรียบร้อยแล้ว — '
                                      'อย่าลืมแชร์โฟลเดอร์ Google Drive ให้อีเมลนี้เป็น Editor')
            if drive.is_configured:
                pending = list(YearArchive.objects.filter(
                    status__in=[YearArchive.STATUS_READY, YearArchive.STATUS_FAILED]
                ).values_list('academic_year', flat=True))
                if not pending and not drive.legacy_seeded:
                    pending = list(year_archive.LEGACY_YEARS)
                    drive.legacy_seeded = True
                    drive.save(update_fields=['legacy_seeded', 'updated_at'])
                if pending:
                    year_archive.queue_years(pending, request.user, run_async=_run_async())

        elif action == 'delete_sa_key':
            if not request.user.check_password(request.POST.get('confirm_password', '')):
                messages.error(request, 'รหัสผ่านผู้ดูแลระบบไม่ถูกต้อง')
            else:
                drive_upload.delete_uploaded_key()
                log_action(request.user, 'delete_backup', target_model='DriveBackupSetting',
                           new_value={'deleted_sa_key': True}, request=request)
                messages.info(request, 'ลบไฟล์ Service Account key ที่อัปโหลดไว้แล้ว')

        elif action == 'save_drive':
            raw = (request.POST.get('folder_url') or '').strip()
            if raw and not drive_upload.parse_folder_id(raw):
                messages.error(request, 'ลิงก์ไม่ถูกต้อง กรุณาวางลิงก์โฟลเดอร์ Google Drive '
                                        '(รูปแบบ https://drive.google.com/drive/folders/...)')
                return redirect('composn:admin_year_archives')
            new_id = drive_upload.parse_folder_id(raw)
            folder_changed = new_id != drive.folder_id
            drive.folder_url = raw
            drive.folder_id = new_id
            drive.updated_by = request.user
            drive.save()
            log_action(request.user, 'full_backup', target_model='DriveBackupSetting',
                       new_value={'folder_id': new_id}, request=request)
            if not new_id:
                messages.info(request, 'ล้างลิงก์ Google Drive แล้ว (ไฟล์สำรองจะเก็บไว้บนเซิร์ฟเวอร์เท่านั้น)')
            else:
                if folder_changed:
                    YearArchive.objects.update(drive_file_id='', drive_url='', uploaded_at=None)
                if folder_changed or not drive.legacy_seeded:
                    q = year_archive.queue_years(year_archive.LEGACY_YEARS, request.user, run_async=_run_async())
                    drive.legacy_seeded = True
                    drive.save(update_fields=['legacy_seeded', 'updated_at'])
                    messages.success(request, 'บันทึกลิงก์ Google Drive แล้ว และสั่งสร้างไฟล์สำรองข้อมูลปีเก่า '
                                              f'{", ".join(str(y) for y in q) or "2566-2568"} เรียบร้อย (ดูสถานะในตารางด้านล่าง)')
                else:
                    messages.success(request, 'บันทึกลิงก์ Google Drive แล้ว')
                ok, _email, err = drive_upload.credentials_status()
                if not ok:
                    messages.warning(request, f'ยังอัปโหลดขึ้น Drive อัตโนมัติไม่ได้: {err}')

        elif action in ('build', 'build_all'):
            if action == 'build_all':
                years = year_archive._years_for_listing()
            else:
                y = _int_year(request.POST.get('year'))
                years = [y] if y else []
            if not years:
                messages.error(request, 'ปีการศึกษาไม่ถูกต้อง')
            else:
                q = year_archive.queue_years(years, request.user, run_async=_run_async())
                log_action(request.user, 'full_backup', target_model='YearArchive',
                           new_value={'years': q}, request=request)
                if q:
                    messages.success(request, f'สั่งสร้างไฟล์สำรองปี {", ".join(str(y) for y in q)} แล้ว')
                else:
                    messages.info(request, 'ปีที่เลือกกำลังดำเนินการอยู่แล้ว')

        elif action in ('restore_upload', 'restore_existing'):
            if request.POST.get('confirm_restore') != '1':
                messages.error(request, 'กรุณาติ๊กยืนยันก่อนกู้คืนข้อมูล')
            elif not request.user.check_password(request.POST.get('confirm_password', '')):
                messages.error(request, 'รหัสผ่านผู้ดูแลระบบไม่ถูกต้อง')
            else:
                expected = None
                if action == 'restore_upload':
                    source = request.FILES.get('archive_file')
                    if not source:
                        messages.error(request, 'กรุณาเลือกไฟล์สำรองรายปี (.zip)')
                else:
                    expected = _int_year(request.POST.get('year'))
                    arch = YearArchive.objects.filter(academic_year=expected).first() if expected else None
                    source = year_archive.safe_archive_path(arch.file_name) if arch and arch.file_name else None
                    if not source:
                        messages.error(request, 'ไม่พบไฟล์สำรองของปีที่เลือกบนเซิร์ฟเวอร์')
                if source:
                    try:
                        res = year_archive.restore_year_archive(source, expected_year=expected)
                    except SystemBackupError as exc:
                        messages.error(request, str(exc))
                    else:
                        try:
                            actor = User.objects.filter(pk=request.user.pk).first()
                            log_action(actor, 'restore_backup', target_model='YearArchive',
                                       new_value={k: v for k, v in res.items() if k != 'counts'}, request=request)
                        except Exception:
                            pass
                        messages.success(
                            request,
                            f'กู้คืนข้อมูลปีการศึกษา {res["academic_year"]} สำเร็จ: {res["objects_restored"]} รายการ'
                            f' · ไฟล์แนบ {res["media_restored"]} ไฟล์'
                            + (f' · ข้ามบัญชี Admin/Staff ที่มีอยู่ {res["skipped_staff_accounts"]} บัญชี'
                               if res['skipped_staff_accounts'] else '')
                            + (f' · สำรองข้อมูลเดิมไว้ที่ {res["safety_backup"]}' if res['safety_backup'] else ''),
                        )
        return redirect('composn:admin_year_archives')

    year_archive.mark_stale_jobs()
    by_year = {a.academic_year: a for a in YearArchive.objects.all()}
    rows = [{'year': y, 'arch': by_year.get(y), 'is_legacy': y in year_archive.LEGACY_YEARS}
            for y in year_archive._years_for_listing()]
    ok, email, err = drive_upload.credentials_status()
    return render(request, 'admin/year_archives.html', {
        'drive': drive,
        'rows': rows,
        'has_active': any(r['arch'] and r['arch'].is_active for r in rows),
        'cred_ok': ok, 'cred_email': email, 'cred_error': err,
        'has_uploaded_key': drive_upload.has_uploaded_key(),
        'env_key_configured': bool((getattr(settings, 'GOOGLE_SERVICE_ACCOUNT_JSON', '') or '').strip()),
        'current_year': SystemSetting.get().current_academic_year,
        'summary_labels': list(year_archive.SUMMARY_LABELS.values()),
    })


@admin_required
def year_archive_download(request, year):
    arch = YearArchive.objects.filter(academic_year=year).first()
    p = year_archive.safe_archive_path(arch.file_name) if arch and arch.file_name else None
    if not p:
        raise Http404
    log_action(request.user, 'export', target_model='YearArchive', new_value={'download': p.name}, request=request)
    return FileResponse(open(p, 'rb'), as_attachment=True, filename=p.name)
