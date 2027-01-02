"""ทดสอบ: ไอคอน PDF เกียรติบัตร (เปิดแล้ว/รีเซ็ต/hover), ซ่อนเมนูนักเรียน, คลังข้อมูลรายปี + Google Drive"""
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from composn import drive_upload, year_archive
from composn.context_processors import member_event_menus_hidden
from composn.models import DriveBackupSetting, SystemSetting, User, YearArchive
from composn.system_backup import SystemBackupError
from food.models import CertificateRecipient, CertificateRecord, CertificateYearStatus


class CertificateOpenedIconTests(TestCase):
    def setUp(self):
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('1234')
        self.admin.is_first_login = False
        self.admin.save()
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.stu = User.objects.create_user('69DS01', role=User.ROLE_MEMBER, first_name='ดูกร', last_name='ทดสอบ',
                                            academic_year=2569)
        self.rec = CertificateRecord.objects.create(
            ref_code='DSPOSN-2569-S-69DS01-AAAAAAAAAAAA', academic_year=2569,
            recipient_type=CertificateRecord.TYPE_STUDENT, user=self.stu, full_name='x')
        self.client.login(username='admin', password='1234')

    def test_mark_opened_and_reset(self):
        self.assertIsNone(CertificateRecord.objects.get(pk=self.rec.pk).pdf_opened_at)
        CertificateRecord.mark_opened(2569, user=self.stu)
        self.assertIsNotNone(CertificateRecord.objects.get(pk=self.rec.pk).pdf_opened_at)
        self.assertEqual(CertificateRecord.reset_opened(2569), 1)
        self.assertIsNone(CertificateRecord.objects.get(pk=self.rec.pk).pdf_opened_at)

    def test_unpublish_resets_all_icons(self):
        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        CertificateRecord.mark_opened(2569, user=self.stu)
        resp = self.client.post(reverse('food:admin_certificates') + '?year=2569',
                                {'action': 'toggle_cert_publish', 'year': 2569, 'tab': 'students'})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(CertificateYearStatus.is_year_published(2569))
        self.assertIsNone(CertificateRecord.objects.get(pk=self.rec.pk).pdf_opened_at)

    def test_publish_does_not_reset(self):
        CertificateRecord.mark_opened(2569, user=self.stu)
        self.client.post(reverse('food:admin_certificates') + '?year=2569',
                         {'action': 'toggle_cert_publish', 'year': 2569, 'tab': 'students'})
        self.assertTrue(CertificateYearStatus.is_year_published(2569))
        self.assertIsNotNone(CertificateRecord.objects.get(pk=self.rec.pk).pdf_opened_at)


class MemberMenuHidingTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.stu = User.objects.create_user('69DS02', role=User.ROLE_MEMBER, academic_year=2569)

    def test_visible_until_year_published(self):
        self.assertFalse(member_event_menus_hidden(self.stu, 2569, {}))
        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        self.assertTrue(member_event_menus_hidden(self.stu, 2569, {}))
        CertificateYearStatus.objects.filter(academic_year=2569).update(is_published=False)
        self.assertFalse(member_event_menus_hidden(self.stu, 2569, {}))

    def test_past_year_is_hidden(self):
        old = User.objects.create_user('68DS01', role=User.ROLE_MEMBER, academic_year=2568)
        self.assertTrue(member_event_menus_hidden(old, 2569, {}))

    def test_rights_in_current_year_follows_current_year(self):
        old = User.objects.create_user('67DS01', role=User.ROLE_MEMBER, academic_year=2567)
        self.assertFalse(member_event_menus_hidden(old, 2569, {2569: 2}))
        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        self.assertTrue(member_event_menus_hidden(old, 2569, {2569: 2}))

    def test_sidebar_rendered(self):
        self.stu.set_password('x1234567')
        self.stu.is_first_login = False
        self.stu.save()
        self.client.login(username='69DS02', password='x1234567')
        html = self.client.get(reverse('composn:profile')).content.decode()
        self.assertIn(reverse('food:member_exam_seating'), html)
        self.assertIn('bi-cup-hot-fill', html)
        self.assertIn(reverse('composn:display'), html)
        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        html = self.client.get(reverse('composn:profile')).content.decode()
        self.assertNotIn(reverse('food:member_exam_seating'), html)
        self.assertNotIn('bi-cup-hot-fill', html)
        self.assertNotIn(reverse('food:member_training_schedule'), html)
        self.assertNotIn(reverse('composn:member_camp1_rules'), html)
        self.assertNotIn(reverse('composn:display'), html)

        old = User.objects.create_user('68DS02', role=User.ROLE_MEMBER, academic_year=2568)
        old.set_password('x1234567')
        old.is_first_login = False
        old.save()
        self.client.login(username='68DS02', password='x1234567')
        html_old = self.client.get(reverse('composn:profile')).content.decode()
        self.assertNotIn(reverse('composn:display'), html_old)


class DriveHelperTests(TestCase):
    def test_parse_folder_id(self):
        fid = '1AbCdEfGhIjKlMnOpQrStUvWxYz'
        self.assertEqual(drive_upload.parse_folder_id(f'https://drive.google.com/drive/folders/{fid}?usp=sharing'), fid)
        self.assertEqual(drive_upload.parse_folder_id(f'https://drive.google.com/drive/u/0/folders/{fid}'), fid)
        self.assertEqual(drive_upload.parse_folder_id(f'https://drive.google.com/open?id={fid}'), fid)
        self.assertEqual(drive_upload.parse_folder_id(fid), fid)
        self.assertEqual(drive_upload.parse_folder_id('https://example.com/x'), '')
        self.assertEqual(drive_upload.parse_folder_id(''), '')

    @override_settings(GOOGLE_SERVICE_ACCOUNT_JSON='')
    def test_credentials_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(BACKUP_DIR=Path(tmpdir)):
                ok, _email, err = drive_upload.credentials_status()
                self.assertFalse(ok)
                self.assertIn('Service Account', err)

    def test_save_and_delete_uploaded_key(self):
        import json
        from django.core.files.uploadedfile import SimpleUploadedFile

        admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        admin.set_password('1234')
        admin.is_first_login = False
        admin.save()
        self.client.login(username='admin', password='1234')

        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(GOOGLE_SERVICE_ACCOUNT_JSON='', BACKUP_DIR=Path(tmpdir)):
                # invalid JSON
                with self.assertRaises(drive_upload.DriveUploadError):
                    drive_upload.save_uploaded_key(b'{not json')
                # missing fields
                with self.assertRaises(drive_upload.DriveUploadError):
                    drive_upload.save_uploaded_key(json.dumps({'client_email': 'a@b.com'}).encode('utf-8'))
                # non-dict JSON
                with self.assertRaises(drive_upload.DriveUploadError):
                    drive_upload.save_uploaded_key(b'[]')
                # valid JSON (mocked Google credential parse)
                payload = json.dumps({
                    'type': 'service_account',
                    'client_email': 'backup@test.iam.gserviceaccount.com',
                    'private_key': '-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n',
                }).encode('utf-8')
                with mock.patch('google.oauth2.service_account.Credentials.from_service_account_info'):
                    email = drive_upload.save_uploaded_key(payload)
                self.assertEqual(email, 'backup@test.iam.gserviceaccount.com')
                self.assertTrue(drive_upload.has_uploaded_key())
                ok, loaded_email, err = drive_upload.credentials_status()
                self.assertTrue(ok, err)
                self.assertEqual(loaded_email, 'backup@test.iam.gserviceaccount.com')

                # delete via helper
                drive_upload.delete_uploaded_key()
                self.assertFalse(drive_upload.has_uploaded_key())

                # upload via view
                upload = SimpleUploadedFile('sa.json', payload, content_type='application/json')
                with mock.patch('google.oauth2.service_account.Credentials.from_service_account_info'):
                    resp = self.client.post(reverse('composn:admin_year_archives'), {
                        'action': 'upload_sa_key', 'sa_key_file': upload,
                    })
                self.assertEqual(resp.status_code, 302)
                self.assertTrue(drive_upload.has_uploaded_key())
                page = self.client.get(reverse('composn:admin_year_archives'))
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, 'backup@test.iam.gserviceaccount.com')
                self.assertNotContains(page, 'BEGIN PRIVATE KEY')

                # delete via view requires correct password
                self.client.post(reverse('composn:admin_year_archives'), {
                    'action': 'delete_sa_key', 'confirm_password': 'wrong',
                })
                self.assertTrue(drive_upload.has_uploaded_key())
                self.client.post(reverse('composn:admin_year_archives'), {
                    'action': 'delete_sa_key', 'confirm_password': '1234',
                })
                self.assertFalse(drive_upload.has_uploaded_key())


class YearArchiveTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.adir = Path(self.tmp.name) / 'archives'
        self.media = Path(self.tmp.name) / 'media'
        self.media.mkdir()
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('1234')
        self.admin.is_first_login = False
        self.admin.save()
        self.stu = User.objects.create_user('69DS03', role=User.ROLE_MEMBER, first_name='เด็ก', last_name='ทดสอบ',
                                            academic_year=2569)
        other = User.objects.create_user('68DS03', role=User.ROLE_MEMBER, academic_year=2568)
        self.other_pk = other.pk
        self.rec = CertificateRecord.objects.create(
            ref_code='DSPOSN-2569-S-69DS03-BBBBBBBBBBBB', academic_year=2569,
            recipient_type=CertificateRecord.TYPE_STUDENT, user=self.stu, full_name='เด็ก ทดสอบ')
        self.lec = CertificateRecipient.objects.create(academic_year=2569, full_name='วิทยากร')

    def test_build_contains_only_that_year(self):
        path, manifest = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)
        self.assertEqual(manifest['academic_year'], 2569)
        self.assertEqual(manifest['counts'].get('food.CertificateRecord'), 1)
        self.assertEqual(manifest['counts'].get('composn.User'), 1)
        with zipfile.ZipFile(path) as zf:
            self.assertEqual({'manifest.json', 'data.json'}, set(zf.namelist()))
            self.assertNotIn('68DS03', zf.read('data.json').decode())

    def test_restore_roundtrip(self):
        path, _ = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)
        CertificateRecord.objects.all().delete()
        CertificateRecipient.objects.all().delete()
        User.objects.filter(pk=self.stu.pk).delete()
        res = year_archive.restore_year_archive(path, media_root=self.media, make_safety_backup=False,
                                                expected_year=2569)
        self.assertEqual(res['academic_year'], 2569)
        restored = CertificateRecord.objects.get(ref_code='DSPOSN-2569-S-69DS03-BBBBBBBBBBBB')
        self.assertEqual(restored.user.camp1_code, '69DS03')
        self.assertTrue(CertificateRecipient.objects.filter(full_name='วิทยากร').exists())
        self.assertTrue(User.objects.filter(pk=self.other_pk).exists())

    def test_restore_wrong_year_and_garbage_rejected(self):
        path, _ = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)
        with self.assertRaises(SystemBackupError):
            year_archive.restore_year_archive(path, media_root=self.media, make_safety_backup=False,
                                              expected_year=2568)
        bad = Path(self.tmp.name) / 'bad.zip'
        with zipfile.ZipFile(bad, 'w') as zf:
            zf.writestr('db.sqlite3', b'x')
        with self.assertRaises(SystemBackupError):
            year_archive.restore_year_archive(bad, media_root=self.media, make_safety_backup=False)

    def test_restore_never_overwrites_admin_account(self):
        path, _ = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)
        # ทำให้ pk ของนักเรียนในไฟล์ชนกับบัญชี admin ปัจจุบัน
        import json
        with zipfile.ZipFile(path) as zf:
            data = json.loads(zf.read('data.json'))
            manifest = zf.read('manifest.json')
        for item in data:
            if item['model'] == 'composn.user':
                item['pk'] = self.admin.pk
        tampered = Path(self.tmp.name) / 'tampered.zip'
        with zipfile.ZipFile(tampered, 'w') as zf:
            zf.writestr('manifest.json', manifest)
            zf.writestr('data.json', json.dumps(data))
        with mock.patch.object(year_archive.connection, 'check_constraints'):
            res = year_archive.restore_year_archive(tampered, media_root=self.media, make_safety_backup=False)
        self.assertEqual(res['skipped_staff_accounts'], 1)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, User.ROLE_ADMIN)

    def test_queue_and_status_without_drive(self):
        with override_settings(BACKUP_DIR=Path(self.tmp.name) / 'bk'):
            q = year_archive.queue_years([2569], self.admin, run_async=False)
            self.assertEqual(q, [2569])
            arch = YearArchive.objects.get(academic_year=2569)
            self.assertEqual(arch.status, YearArchive.STATUS_READY)
            self.assertIn('ยังไม่ได้ระบุลิงก์', arch.message)
            self.assertTrue(arch.size_bytes > 0)
            self.assertEqual(arch.counts.get('เกียรติบัตร'), 1)

    def test_queue_upload_status_uploaded_and_failed(self):
        drive = DriveBackupSetting.get()
        drive.folder_id = 'FOLDERID1234567890'
        drive.save()
        with override_settings(BACKUP_DIR=Path(self.tmp.name) / 'bk'):
            with mock.patch.object(drive_upload, 'credentials_status', return_value=(True, 'sa@x', '')), \
                    mock.patch.object(drive_upload, 'upload_file',
                                      return_value={'id': 'FILE1', 'webViewLink': 'https://drive.google.com/file/d/FILE1/view'}):
                year_archive.queue_years([2569], self.admin, run_async=False)
            arch = YearArchive.objects.get(academic_year=2569)
            self.assertEqual(arch.status, YearArchive.STATUS_UPLOADED)
            self.assertEqual(arch.drive_file_id, 'FILE1')
            with mock.patch.object(drive_upload, 'credentials_status', return_value=(True, 'sa@x', '')), \
                    mock.patch.object(drive_upload, 'upload_file', side_effect=drive_upload.DriveUploadError('boom')):
                year_archive.queue_years([2569], self.admin, run_async=False)
            arch.refresh_from_db()
            self.assertEqual(arch.status, YearArchive.STATUS_FAILED)
            self.assertIn('boom', arch.message)

    def test_view_saving_drive_link_seeds_legacy_years(self):
        self.client.login(username='admin', password='1234')
        fid = '1AbCdEfGhIjKlMnOpQrStUvWxYz'
        with override_settings(BACKUP_DIR=Path(self.tmp.name) / 'bk'):
            resp = self.client.post(reverse('composn:admin_year_archives'), {
                'action': 'save_drive', 'folder_url': f'https://drive.google.com/drive/folders/{fid}'})
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(DriveBackupSetting.get().folder_id, fid)
            self.assertEqual(
                set(YearArchive.objects.values_list('academic_year', flat=True)), set(year_archive.LEGACY_YEARS))
            page = self.client.get(reverse('composn:admin_year_archives'))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, '2566')
            bad = self.client.post(reverse('composn:admin_year_archives'),
                                   {'action': 'save_drive', 'folder_url': 'https://example.com/nope'})
            self.assertEqual(bad.status_code, 302)
            self.assertEqual(DriveBackupSetting.get().folder_id, fid)

    def test_friendly_drive_error(self):
        raw = (
            "สร้างไฟล์แล้ว แต่อัปโหลดขึ้น Drive ไม่สำเร็จ: อัปโหลดไม่สำเร็จ: "
            "HTTPSConnectionPool(host='www.googleapis.com', port=443): Max retries exceeded with url: "
            "/upload/drive/v3/files (Caused by NewConnectionError('[Errno 101] Network is unreachable'))"
        )
        short = drive_upload.friendly_drive_error(raw)
        self.assertNotIn('HTTPSConnectionPool', short)
        self.assertIn('www.googleapis.com', short)
        self.assertIn('Timeout', drive_upload.friendly_drive_error('Read timed out'))
        self.assertIn('Shared drives', drive_upload.friendly_drive_error('storageQuotaExceeded'))
        self.assertIn('Editor', drive_upload.friendly_drive_error('HTTP 403: forbidden'))

    def test_empty_future_year_excluded_and_error_not_dumped_in_table(self):
        self.client.login(username='admin', password='1234')
        raw_err = (
            "สร้างไฟล์แล้ว แต่อัปโหลดขึ้น Drive ไม่สำเร็จ: อัปโหลดไม่สำเร็จ: "
            "HTTPSConnectionPool(host='www.googleapis.com', port=443): NewConnectionError('[Errno 101] Network is unreachable')"
        )
        YearArchive.objects.create(
            academic_year=2570,
            status=YearArchive.STATUS_FAILED,
            file_name='dscomposn_year_2570_empty.zip',
            counts_json='{}',
            message=raw_err,
        )
        YearArchive.objects.create(
            academic_year=2569,
            status=YearArchive.STATUS_FAILED,
            file_name='dscomposn_year_2569_ok.zip',
            counts_json='{"ผู้ใช้/นักเรียน": 89, "เกียรติบัตร": 3, "คะแนน": 100}',
            size_bytes=75000,
            message=raw_err,
        )
        with override_settings(BACKUP_DIR=Path(self.tmp.name) / 'bk'):
            page = self.client.get(reverse('composn:admin_year_archives'))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(YearArchive.objects.filter(academic_year=2570).exists())
        html = page.content.decode('utf-8')
        table_html = html[html.index('<table'):html.index('</table>')]
        self.assertNotIn('2570', table_html)
        self.assertNotIn('HTTPSConnectionPool', table_html)
        self.assertIn('พร้อมใช้งาน', table_html)
        self.assertIn('ยังไม่อัปโหลด', table_html)

    def test_view_requires_admin(self):
        resp = self.client.get(reverse('composn:admin_year_archives'))
        self.assertNotEqual(resp.status_code, 200)


class Camp2ExamStatusBeforeCodesTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('1234')
        self.admin.is_first_login = False
        self.admin.save()

        self.m_pass = User.objects.create_user('69DS11', role=User.ROLE_MEMBER, academic_year=2569, current_level='ม.4')
        self.m_fail = User.objects.create_user('69DS12', role=User.ROLE_MEMBER, academic_year=2569, current_level='ม.4')
        self.m_extra = User.objects.create_user('69DS13', role=User.ROLE_MEMBER, academic_year=2569, current_level='ม.4')
        self.m_rights = User.objects.create_user('68DS10', role=User.ROLE_MEMBER, academic_year=2568, current_level='ม.4')
        for u in (self.m_pass, self.m_fail, self.m_extra, self.m_rights):
            u.set_password('x1234567')
            u.is_first_login = False
            u.save()

    def test_exam_status_shown_immediately_after_approval_before_codes(self):
        from composn.models import RightsRound, UseRecord
        from food.models import Camp2Candidate, QualificationResult, ScoreApproval

        QualificationResult.objects.create(academic_year=2569, user=self.m_pass, total=90, rank=1, passed=True)
        QualificationResult.objects.create(academic_year=2569, user=self.m_fail, total=50, rank=2, passed=False)
        QualificationResult.objects.create(academic_year=2569, user=self.m_extra, total=45, rank=3, passed=False)

        # 1. ก่อนอนุมัติประกาศผล ยังไม่แสดงสถานะสิทธิ์สอบท้ายค่าย
        self.client.force_login(self.m_pass)
        prof_before = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_before = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 1', prof_before)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', prof_before)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 1', tr_before)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', tr_before)

        # 2. หลังอนุมัติประกาศผล (ยังไม่กำหนดรหัสค่าย 2: camp2_code=None)
        ScoreApproval.objects.create(academic_year=2569, is_approved=True, approved_by=self.admin)
        prof_pass = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_pass = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', prof_pass)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 1', prof_pass)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', tr_pass)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 1', tr_pass)

        # นักเรียนไม่ผ่านยังแสดง มีสิทธิ์สอบท้ายค่าย 1
        self.client.force_login(self.m_fail)
        prof_fail = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_fail = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 1', prof_fail)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', prof_fail)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 1', tr_fail)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', tr_fail)

        # 3. นักเรียนใช้สิทธิ์ปี 2569 ที่ผ่านคัดเลือก (ยังไม่มีรหัสค่าย 2)
        ScoreApproval.objects.create(academic_year=2568, is_approved=True, approved_by=self.admin)
        QualificationResult.objects.create(academic_year=2568, user=self.m_rights, total=55, rank=20, passed=False)
        rr = RightsRound.objects.create(academic_year=2569, camp_level=1, is_open=False)
        UseRecord.objects.create(
            user=self.m_rights, rights_round=rr, academic_year=2569, camp_level=1,
            rights_code='68DS10', grade_level='ม.5', is_used=True,
        )
        QualificationResult.objects.create(academic_year=2569, user=self.m_rights, total=88, rank=1, passed=True)
        self.client.force_login(self.m_rights)
        prof_rights = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_69 = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        tr_68 = self.client.get(reverse('composn:training_scores_year', args=[2568])).content.decode('utf-8')
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', prof_rights)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', tr_69)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 1', tr_68)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', tr_68)

        # 4. นักเรียนพิจารณาเพิ่มเติม (1.2) ยอมรับ -> ค่าย 2 / สละสิทธิ์ -> ค่าย 1
        cand = Camp2Candidate.objects.create(
            academic_year=2569, user=self.m_extra,
            source=Camp2Candidate.SOURCE_EXTRA, status=Camp2Candidate.STATUS_CONFIRMED,
        )
        self.client.force_login(self.m_extra)
        prof_ext = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_ext = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', prof_ext)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 2', tr_ext)
        self.assertIn('ผ่านเข้าค่าย 2 (เพิ่มเติม)', tr_ext)

        cand.status = Camp2Candidate.STATUS_WAIVED
        cand.save(update_fields=['status'])
        prof_ext_w = self.client.get(reverse('composn:profile')).content.decode('utf-8')
        tr_ext_w = self.client.get(reverse('composn:training_scores_year', args=[2569])).content.decode('utf-8')
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 1', prof_ext_w)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', prof_ext_w)
        self.assertIn('มีสิทธิ์สอบท้ายค่าย 1', tr_ext_w)
        self.assertNotIn('มีสิทธิ์สอบท้ายค่าย 2', tr_ext_w)


class FirstLoginIdentityConfirmTests(TestCase):
    def setUp(self):
        import datetime as dt
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.exam_login_open = True
        s.save()
        self.stu = User.objects.create_user(
            '69DS21',
            password='69DS21',
            role=User.ROLE_MEMBER,
            academic_year=2569,
            first_name='เด็กชายทดสอบ',
            last_name='เจ้าตัว',
            school_name='โรงเรียนเทพศิรินทร์',
            exam_code='EX69210',
            birth_date=dt.date(2010, 5, 15),
            parent_phone='0891234567',
            is_first_login=True,
        )

    def test_camp1_first_login_identity_confirm_and_cancel(self):
        c = Client()
        r_login = c.post(reverse('composn:login'), {'username': '69DS21', 'password': '69DS21'})
        self.assertRedirects(r_login, reverse('composn:change_password'), fetch_redirect_response=False)

        # หน้าแรกหลัง login ครั้งแรกต้องแสดงชื่อ-นามสกุล + ปุ่มใช่/ยกเลิก และยังไม่แสดงฟอร์มรหัสผ่าน
        step1 = c.get(reverse('composn:change_password')).content.decode('utf-8')
        self.assertIn('เด็กชายทดสอบ เจ้าตัว', step1)
        self.assertIn('ใช่ตัวท่านเอง', step1)
        self.assertIn('value="confirm_identity"', step1)
        self.assertIn('value="cancel_identity"', step1)
        self.assertNotIn('name="new_password1"', step1)
        self.assertNotIn('id="sidebar"', step1)

        # กดยกเลิก -> ออกจากระบบและกลับหน้า login
        r_cancel = c.post(reverse('composn:change_password'), {'action': 'cancel_identity'})
        self.assertRedirects(r_cancel, reverse('composn:login'), fetch_redirect_response=False)
        r_prof = c.get(reverse('composn:profile'))
        self.assertTrue(r_prof['Location'].startswith(reverse('composn:login')))

        # เข้าใหม่แล้วกดใช่ -> แสดงฟอร์มตั้งรหัสผ่านพร้อมชื่อ-นามสกุล
        c.post(reverse('composn:login'), {'username': '69DS21', 'password': '69DS21'})
        r_yes = c.post(reverse('composn:change_password'), {'action': 'confirm_identity'})
        self.assertRedirects(r_yes, reverse('composn:change_password'), fetch_redirect_response=False)
        step2 = c.get(reverse('composn:change_password')).content.decode('utf-8')
        self.assertIn('เด็กชายทดสอบ เจ้าตัว', step2)
        self.assertIn('name="new_password1"', step2)
        self.assertIn('name="new_password2"', step2)

        r_pw = c.post(reverse('composn:change_password'), {
            'old_password': '69DS21',
            'new_password1': 'MyNewPass#2569',
            'new_password2': 'MyNewPass#2569',
        })
        self.assertRedirects(r_pw, reverse('composn:home'), fetch_redirect_response=False)
        self.stu.refresh_from_db()
        self.assertFalse(self.stu.is_first_login)
        self.assertTrue(self.stu.check_password('MyNewPass#2569'))

    def test_exam_code_first_login_identity_confirm_and_cancel(self):
        c = Client()
        r_login = c.post(reverse('composn:login'), {
            'login_mode': 'exam',
            'exam_code': 'EX69210',
            'birth_date_text': '15/05/2553',
            'parent_phone': '0891234567',
        })
        self.assertRedirects(r_login, reverse('composn:change_password'), fetch_redirect_response=False)

        step1 = c.get(reverse('composn:change_password')).content.decode('utf-8')
        self.assertIn('เด็กชายทดสอบ เจ้าตัว', step1)
        self.assertIn('ใช่ตัวท่านเอง', step1)
        self.assertNotIn('name="new_password1"', step1)

        r_yes = c.post(reverse('composn:change_password'), {'action': 'confirm_identity'})
        self.assertRedirects(r_yes, reverse('composn:change_password'), fetch_redirect_response=False)
        step2 = c.get(reverse('composn:change_password')).content.decode('utf-8')
        self.assertIn('เด็กชายทดสอบ เจ้าตัว', step2)
        self.assertIn('name="new_password1"', step2)
        self.assertNotIn('name="old_password"', step2)

        r_pw = c.post(reverse('composn:change_password'), {
            'new_password1': 'ExamPass#2569',
            'new_password2': 'ExamPass#2569',
        })
        self.assertRedirects(r_pw, reverse('composn:home'), fetch_redirect_response=False)
        self.stu.refresh_from_db()
        self.assertFalse(self.stu.is_first_login)
        self.assertTrue(self.stu.check_password('ExamPass#2569'))


class AutoLevelAndLevelRequestTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('1234')
        self.admin.is_first_login = False
        self.admin.save()
        self.m66 = User.objects.create_user(
            '66DS01', role=User.ROLE_MEMBER, academic_year=2566, current_level='ม.2',
            first_name='รุ่น66', last_name='ทดสอบ',
        )
        self.m68 = User.objects.create_user(
            '68DS02', role=User.ROLE_MEMBER, academic_year=2568, current_level='ม.3',
            first_name='รุ่น68', last_name='ทดสอบ',
        )
        self.m69 = User.objects.create_user(
            '69DS01', role=User.ROLE_MEMBER, academic_year=2569, current_level='ม.3',
            first_name='รุ่น69', last_name='ทดสอบ',
        )
        for u in (self.m66, self.m68, self.m69):
            u.set_password('x1234567')
            u.is_first_login = False
            u.save()

    def test_auto_level_advances_by_system_year_and_preserves_base_year(self):
        # User.save() คำนวณ year_plus_1..5 ให้ทันทีเมื่อสร้างใหม่
        self.assertEqual(self.m66.current_level, 'ม.2')
        self.assertEqual(self.m66.year_plus_3, 'ม.5')
        self.assertEqual(self.m66.active_level, 'ม.5')
        self.assertEqual(self.m68.active_level, 'ม.4')
        self.assertEqual(self.m69.active_level, 'ม.3')

        # หน้าโปรไฟล์ของนักเรียนรุ่น 2566 แสดง "ม.5" เป็นระดับชั้นปัจจุบัน (ปี 2569)
        mc = Client()
        mc.force_login(self.m66)
        prof_html = mc.get(reverse('composn:profile')).content.decode('utf-8')
        self.assertIn('(ปี 2569)', prof_html)
        self.assertIn('ม.5', prof_html)

        # เมื่อปรับปีการศึกษาของระบบเป็น 2570 ระดับชั้นเลื่อนอัตโนมัติเป็น ม.6 / ม.5 / ม.4
        s = SystemSetting.get()
        s.current_academic_year = 2570
        s.save()
        self.assertEqual(self.m66.active_level, 'ม.6')
        self.assertEqual(self.m68.active_level, 'ม.5')
        self.assertEqual(self.m69.active_level, 'ม.4')

    def test_level_change_request_submit_approve_and_clear(self):
        from composn.models import LevelChangeRequest

        mc = Client()
        mc.force_login(self.m68)
        # ส่งคำร้องครั้งแรกจาก ม.4 (ปี 2569) -> ม.5
        mc.post(reverse('composn:level_request'), {'new_level': 'ม.5', 'reason': 'ข้อมูลเดิมผิด'})
        # ส่งซ้ำก่อน Admin เคลียร์ต้องไม่สร้างแถวที่ 2
        mc.post(reverse('composn:level_request'), {'new_level': 'ม.6', 'reason': 'ซ้ำ'})
        self.assertEqual(LevelChangeRequest.objects.filter(user=self.m68).count(), 1)
        req = LevelChangeRequest.objects.get(user=self.m68)
        self.assertEqual(req.old_level, 'ม.4')
        self.assertEqual(req.new_level, 'ม.5')
        self.assertEqual(req.academic_year, 2569)

        # Admin เห็นคำขอในหน้ารวมและแดชบอร์ด พร้อมตัวกรอง kind=level
        ac = Client()
        ac.force_login(self.admin)
        list_html = ac.get(reverse('composn:admin_school_requests') + '?status=open&kind=level').content.decode('utf-8')
        self.assertIn('68DS02', list_html)
        self.assertIn('ม.5', list_html)

        # Admin อนุมัติ -> อัปเดตปี 2569 เป็น ม.5 และปีถัดไปเป็น ม.6, หมดสิทธิ์ โดยคงปีฐาน 2568 (ม.3)
        ac.post(reverse('composn:admin_school_requests'), {
            'id': req.pk, 'req_type': 'level', 'action': 'approve', 'admin_note': 'ตรวจสอบแล้ว',
        })
        req.refresh_from_db()
        self.m68.refresh_from_db()
        self.assertEqual(req.status, LevelChangeRequest.STATUS_APPROVED)
        self.assertEqual(self.m68.current_level, 'ม.3')
        self.assertEqual(self.m68.level_for_year(2569), 'ม.5')
        self.assertEqual(self.m68.level_for_year(2570), 'ม.6')
        self.assertEqual(self.m68.level_for_year(2571), 'หมดสิทธิ์')

        # เคลียร์สถานะแล้วส่งคำขอใหม่ได้
        ac.post(reverse('composn:admin_school_requests'), {
            'id': req.pk, 'req_type': 'level', 'action': 'clear',
        })
        mc.post(reverse('composn:level_request'), {'new_level': 'ม.6'})
        self.assertEqual(LevelChangeRequest.objects.filter(user=self.m68).count(), 2)


class BackupAuditMultiRestoreAndAutoYearTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bdir = Path(self.tmp.name) / 'backups'
        self.adir = self.bdir / 'year_archives'
        self.media = Path(self.tmp.name) / 'media'
        self.media.mkdir(parents=True)
        self.bdir.mkdir(parents=True)
        self.adir.mkdir(parents=True)
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('1234')
        self.admin.is_first_login = False
        self.admin.save()
        self.client.login(username='admin', password='1234')

    def test_backups_page_removes_excel_section_and_enables_multi_upload(self):
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            resp = self.client.get(reverse('composn:admin_backups'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertNotIn('สำรองข้อมูลการใช้สิทธิ์ (Excel)', html)
        self.assertNotIn('name="action" value="backup"', html)
        self.assertIn('name="backup_file"', html)
        self.assertIn('multiple', html)

    def test_year_archive_completeness_and_m2m_restore(self):
        import datetime as dt
        import json
        from activities.models import ActivityGameApp
        from composn.models import ArchiveRecord, RightsRound, SchoolChangeRequest, SiteAnnouncement, UseRecord
        from food.models import (AbsenceReason, CertificateSetting, ExamRoom, ExamSeat,
                                 TrainingDate, TrainingScheduleSlot, WarningColor)

        # สร้างข้อมูลครบทุกหมวดที่เคยขาดในไฟล์สำรองรายปี
        cohort_null_user = User.objects.create_user(
            '68DS99', role=User.ROLE_MEMBER, first_name='ไม่มีปี', last_name='แต่รหัส68', academic_year=None,
        )
        rr = RightsRound.objects.create(academic_year=2568, camp_level=1, title='รอบ68')
        ur = UseRecord.objects.create(
            user=cohort_null_user, rights_round=rr, academic_year=2568, camp_level=1,
            rights_code='68R99', is_used=True, full_name_snapshot='ไม่มีปี แต่รหัส68',
        )
        ar = ArchiveRecord.objects.create(
            user=cohort_null_user, use_record=ur, academic_year=2568, camp_level=1, rights_code='68R99',
        )
        scr = SchoolChangeRequest.objects.create(
            user=cohort_null_user, old_school_name='โรงเรียนเดิม', new_school_name='โรงเรียนใหม่', reason='ย้าย',
        )
        ann = SiteAnnouncement.objects.create(
            key='test_camp1_rules', title='ข้อกำหนดทดสอบ', content_html='<p>ทดสอบ</p>', updated_by=self.admin,
        )
        bg_dir = self.media / 'cert_bg'
        bg_dir.mkdir(parents=True, exist_ok=True)
        bg_file = bg_dir / 'bg.png'
        bg_file.write_bytes(b'PNGFAKEBYTES')
        cert_cfg = CertificateSetting.objects.create(background_image='cert_bg/bg.png', header1_text='หัวเกียรติบัตรทดสอบ')
        reason = AbsenceReason.objects.create(name='ป่วยทดสอบ', order=99)
        wc = WarningColor.objects.create(name='เตือนทดสอบ', color='#FF0000', min_absences=9)
        room = ExamRoom.objects.create(name='ห้องทดสอบ 101')
        seat = ExamSeat.objects.create(room=room, seat_label='A1', seat_number=1, row_index=0, col_index=0)
        td = TrainingDate.objects.create(academic_year=2568, date=dt.date(2025, 10, 1), title='วันอบรม1')
        lecturer = CertificateRecipient.objects.create(
            academic_year=2568, recipient_type=CertificateRecipient.TYPE_LECTURER, full_name='อ.ทดสอบ',
        )
        slot = TrainingScheduleSlot.objects.create(
            training_date=td, start_time=dt.time(9, 0), end_time=dt.time(12, 0), detail='หัวข้อทดสอบ',
        )
        slot.lecturers.add(lecturer)
        game = ActivityGameApp.objects.create(slug='test-game-audit', title='เกมทดสอบ')

        path, manifest = year_archive.build_year_archive(2568, archive_dir=self.adir, media_root=self.media)
        with zipfile.ZipFile(path, 'r') as zf:
            names = set(zf.namelist())
            self.assertIn('media/cert_bg/bg.png', names)
            data = json.loads(zf.read('data.json').decode('utf-8'))
        models_in_zip = {row['model'] for row in data}
        for expected_model in (
            'composn.user', 'composn.rightsround', 'composn.userecord', 'composn.archiverecord',
            'composn.schoolchangerequest', 'composn.siteannouncement', 'food.certificatesetting',
            'food.absencereason', 'food.warningcolor', 'food.examroom', 'food.examseat',
            'food.trainingdate', 'food.trainingscheduleslot', 'food.certificaterecipient',
            'activities.activitygameapp',
        ):
            self.assertIn(expected_model, models_in_zip, f'Missing {expected_model} in archive')
        self.assertIn('ประวัติใช้สิทธิ์ถาวร', manifest['summary'])
        self.assertEqual(manifest['summary']['ประวัติใช้สิทธิ์ถาวร'], 1)

        # ล้างข้อมูลทั้งหมดแล้วกู้คืน -> M2M lecturers และ background_image ต้องกลับมาครบ
        slot.delete()
        td.delete()
        lecturer.delete()
        ar.hard_delete()
        ur.hard_delete()
        rr.delete()
        scr.delete()
        cohort_null_user.delete()
        ann.delete()
        cert_cfg.delete()
        reason.delete()
        wc.delete()
        seat.delete()
        room.delete()
        game.delete()
        bg_file.unlink()

        res = year_archive.restore_year_archive(path, media_root=self.media, make_safety_backup=False)
        self.assertGreater(res['objects_restored'], 0)
        self.assertTrue((self.media / 'cert_bg' / 'bg.png').is_file())
        self.assertTrue(User.objects.filter(camp1_code='68DS99').exists())
        self.assertTrue(ArchiveRecord.objects.filter(rights_code='68R99').exists())
        self.assertTrue(SchoolChangeRequest.objects.filter(new_school_name='โรงเรียนใหม่').exists())
        self.assertTrue(SiteAnnouncement.objects.filter(key='test_camp1_rules').exists())
        self.assertTrue(CertificateSetting.objects.filter(header1_text='หัวเกียรติบัตรทดสอบ').exists())
        self.assertTrue(AbsenceReason.objects.filter(name='ป่วยทดสอบ').exists())
        self.assertTrue(WarningColor.objects.filter(name='เตือนทดสอบ').exists())
        self.assertTrue(ExamSeat.objects.filter(seat_label='A1').exists())
        self.assertTrue(ActivityGameApp.objects.filter(slug='test-game-audit').exists())
        restored_slot = TrainingScheduleSlot.objects.get(detail='หัวข้อทดสอบ')
        self.assertEqual(list(restored_slot.lecturers.values_list('full_name', flat=True)), ['อ.ทดสอบ'])

    def test_multi_file_restore_merges_chronologically_and_includes_rights(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from composn.models import ArchiveRecord, RightsRound, UseRecord

        # ปี 2568: นักเรียน 68DS01 อยู่ "โรงเรียนเดิม" และใช้สิทธิ์ปี 2568
        s68 = User.objects.create_user(
            '68DS01', role=User.ROLE_MEMBER, first_name='เก่า', last_name='ปี68',
            school_name='โรงเรียนเดิม', academic_year=2568,
        )
        rr68 = RightsRound.objects.create(academic_year=2568, camp_level=1, title='รอบ2568')
        ur68 = UseRecord.objects.create(
            user=s68, rights_round=rr68, academic_year=2568, camp_level=1,
            rights_code='R68-01', is_used=True,
        )
        ArchiveRecord.objects.create(user=s68, use_record=ur68, academic_year=2568, camp_level=1, rights_code='R68-01')
        p68, _ = year_archive.build_year_archive(2568, archive_dir=self.adir, media_root=self.media)

        # ปี 2569: นักเรียน 68DS01 เปลี่ยนเป็น "โรงเรียนใหม่" และใช้สิทธิ์ปี 2569 + มีนักเรียน 69DS01
        s68.school_name = 'โรงเรียนใหม่'
        s68.save(update_fields=['school_name'])
        s69 = User.objects.create_user(
            '69DS01', role=User.ROLE_MEMBER, first_name='ใหม่', last_name='ปี69',
            school_name='โรงเรียน69', academic_year=2569,
        )
        rr69 = RightsRound.objects.create(academic_year=2569, camp_level=2, title='รอบ2569')
        ur69 = UseRecord.objects.create(
            user=s68, rights_round=rr69, academic_year=2569, camp_level=2,
            rights_code='R69-01', is_used=True,
        )
        ArchiveRecord.objects.create(user=s68, use_record=ur69, academic_year=2569, camp_level=2, rights_code='R69-01')
        p69, _ = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)

        raw68 = p68.read_bytes()
        raw69 = p69.read_bytes()

        def wipe():
            ArchiveRecord.all_objects.all().hard_delete()
            UseRecord.all_objects.all().hard_delete()
            RightsRound.objects.all().delete()
            User.objects.filter(role=User.ROLE_MEMBER).delete()

        # 1. ทดสอบอัปโหลดหลายไฟล์สลับลำดับ (2569 ก่อน 2568) ผ่านหน้า /admin/year-archives/
        wipe()
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            r = self.client.post(reverse('composn:admin_year_archives'), {
                'action': 'restore_upload',
                'confirm_restore': '1',
                'confirm_password': '1234',
                'archive_file': [
                    SimpleUploadedFile('y2569.zip', raw69, content_type='application/zip'),
                    SimpleUploadedFile('y2568.zip', raw68, content_type='application/zip'),
                ],
            }, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('2568, 2569', r.content.decode('utf-8'))
        self.assertEqual(User.objects.get(camp1_code='68DS01').school_name, 'โรงเรียนใหม่')
        self.assertTrue(User.objects.filter(camp1_code='69DS01').exists())
        self.assertEqual(set(UseRecord.objects.values_list('rights_code', flat=True)), {'R68-01', 'R69-01'})
        self.assertEqual(set(ArchiveRecord.objects.values_list('rights_code', flat=True)), {'R68-01', 'R69-01'})

        # 2. ทดสอบอัปโหลดหลายไฟล์ผ่านหน้า /admin/backups/
        wipe()
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            r2 = self.client.post(reverse('composn:admin_backups'), {
                'action': 'restore_upload',
                'confirm_restore': '1',
                'confirm_password': '1234',
                'backup_file': [
                    SimpleUploadedFile('y2569.zip', raw69, content_type='application/zip'),
                    SimpleUploadedFile('y2568.zip', raw68, content_type='application/zip'),
                ],
            }, follow=True)
        self.assertEqual(r2.status_code, 200)
        self.assertIn('2568, 2569', r2.content.decode('utf-8'))
        self.assertEqual(User.objects.get(camp1_code='68DS01').school_name, 'โรงเรียนใหม่')
        self.assertEqual(UseRecord.objects.count(), 2)
        self.assertEqual(ArchiveRecord.objects.count(), 2)

        # 3. ทดสอบกู้คืนปีที่เลือกบนเซิร์ฟเวอร์หลายปีพร้อมกัน (restore_selected)
        YearArchive.objects.update_or_create(academic_year=2568, defaults={'file_name': p68.name, 'status': 'ready'})
        YearArchive.objects.update_or_create(academic_year=2569, defaults={'file_name': p69.name, 'status': 'ready'})
        wipe()
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            r3 = self.client.post(reverse('composn:admin_year_archives'), {
                'action': 'restore_selected',
                'confirm_restore': '1',
                'confirm_password': '1234',
                'years': ['2569', '2568'],
            }, follow=True)
        self.assertEqual(r3.status_code, 200)
        self.assertIn('2568, 2569', r3.content.decode('utf-8'))
        self.assertEqual(User.objects.filter(role=User.ROLE_MEMBER).count(), 2)
        self.assertEqual(UseRecord.objects.count(), 2)

        # 4. ทดสอบปฏิเสธการอัปโหลดผสม full_db + year_archive
        fake_sqlite = SimpleUploadedFile('db.sqlite3', b'SQLite format 3\x00' + b'\x00' * 100)
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            r4 = self.client.post(reverse('composn:admin_backups'), {
                'action': 'restore_upload',
                'confirm_restore': '1',
                'confirm_password': '1234',
                'backup_file': [
                    fake_sqlite,
                    SimpleUploadedFile('y2568.zip', raw68, content_type='application/zip'),
                ],
            }, follow=True)
        self.assertIn('ไฟล์สำรองทั้งระบบ (db.sqlite3)', r4.content.decode('utf-8'))

    def test_auto_backup_triggered_on_opening_new_academic_year(self):
        fake_full_path = self.bdir / 'auto_year_2570_20261224_000000.zip'
        fake_full_path.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            with mock.patch('composn.year_archive.is_sqlite_backup_supported', return_value=True), \
                 mock.patch('composn.year_archive.create_full_backup', return_value=fake_full_path) as m_full:
                r = self.client.post(reverse('composn:admin_settings'), {
                    'action': 'add_academic_year',
                    'new_academic_year': '2570',
                    'set_as_current': '1',
                }, follow=True)
        self.assertEqual(r.status_code, 200)
        m_full.assert_called_once_with(prefix='auto_year_2570')
        self.assertTrue(YearArchive.objects.filter(academic_year=2569, file_name__startswith='dscomposn_year_2569_').exists())
        self.assertTrue(YearArchive.objects.filter(academic_year=2570, file_name__startswith='dscomposn_year_2570_').exists())
        self.assertIn('อัตโนมัติในบันทึกสำรอง', r.content.decode('utf-8'))

        # สลับปีการศึกษาในหน้ากำหนดปีการศึกษา (food:score_categories) -> ต้องสั่งสำรองอัตโนมัติด้วย
        fake_switch_path = self.bdir / 'auto_year_2568_20261224_000001.zip'
        fake_switch_path.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            with mock.patch('composn.year_archive.is_sqlite_backup_supported', return_value=True), \
                 mock.patch('composn.year_archive.create_full_backup', return_value=fake_switch_path) as m_switch:
                r2 = self.client.post(reverse('food:score_categories'), {
                    'action': 'save_academic_year_settings',
                    'current_academic_year': '2568',
                    'max_absences': '5',
                }, follow=True)
        self.assertEqual(r2.status_code, 200)
        m_switch.assert_called_once_with(prefix='auto_year_2568')
        self.assertIn('อัตโนมัติในบันทึกสำรอง', r2.content.decode('utf-8'))


class AuditImprovementsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bdir = Path(self.tmp.name) / 'backups'
        self.adir = self.bdir / 'year_archives'
        self.media = Path(self.tmp.name) / 'media'
        self.audit_dir = Path(self.tmp.name) / 'audit_logs'
        for d in (self.bdir, self.adir, self.media, self.audit_dir):
            d.mkdir(parents=True, exist_ok=True)
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()

    def test_hidden_event_menus_block_direct_url_access(self):
        stu_old = User.objects.create_user('68DS55', role=User.ROLE_MEMBER, academic_year=2568, is_first_login=False)
        stu_old.set_password('Pass!12345')
        stu_old.save()
        stu_cur = User.objects.create_user('69DS55', role=User.ROLE_MEMBER, academic_year=2569, is_first_login=False)
        stu_cur.set_password('Pass!12345')
        stu_cur.save()

        hidden_urls = (
            reverse('composn:member_camp1_rules'),
            reverse('food:member_training_schedule'),
            reverse('food:member_exam_seating'),
            reverse('food:my_food'),
            reverse('food:my_selections'),
            reverse('composn:display'),
            reverse('activities:student_lobby'),
        )

        # นักเรียนปีเก่า (2568) ต้องโดน 403 ทุกเมนูที่ซ่อน แต่เข้า profile และ surveys ได้ปกติ
        c_old = Client()
        c_old.force_login(stu_old)
        for url in hidden_urls:
            self.assertEqual(c_old.get(url).status_code, 403, f'Past-year student should be blocked from {url}')
        self.assertEqual(c_old.get(reverse('composn:profile')).status_code, 200)
        self.assertEqual(c_old.get(reverse('food:member_surveys')).status_code, 200)

        # นักเรียนปีปัจจุบัน (2569): ยังไม่เปิดเกียรติบัตร -> เข้าได้ปกติ
        c_cur = Client()
        c_cur.force_login(stu_cur)
        self.assertEqual(c_cur.get(reverse('food:my_food')).status_code, 200)
        self.assertEqual(c_cur.get(reverse('composn:display')).status_code, 200)

        # เปิดแสดงเกียรติบัตรปี 2569 -> โดน 403 ทุกเมนูที่ซ่อน ส่วน Admin ยังเข้า /display/ ได้ปกติ
        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        for url in hidden_urls:
            self.assertEqual(c_cur.get(url).status_code, 403, f'Published-year student should be blocked from {url}')
        self.assertEqual(c_cur.get(reverse('composn:profile')).status_code, 200)
        ac = Client()
        ac.force_login(self.admin)
        self.assertEqual(ac.get(reverse('composn:display')).status_code, 200)

    def test_backup_retention_and_sqlite_health_repair(self):
        import os
        import sqlite3
        import time
        from composn import system_backup

        # สร้างไฟล์ pre_restore (7), auto_year (12), manual (2) -> ต้องเหลือ 5, 10, 2
        now = time.time()
        for i in range(7):
            p = self.bdir / f'pre_restore_2026010{i}_000000.zip'
            p.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            os.utime(p, (now - 100 + i, now - 100 + i))
        for i in range(12):
            p = self.bdir / f'auto_year_2569_202601{i:02d}_000000.zip'
            p.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            os.utime(p, (now - 100 + i, now - 100 + i))
        for i in range(2):
            p = self.bdir / f'dscomposn_backup_manual_{i}.zip'
            p.write_bytes(b'PK\x05\x06' + b'\x00' * 18)
            os.utime(p, (now - 500 + i, now - 500 + i))

        removed = system_backup.prune_auto_backups(backup_dir=self.bdir)
        self.assertEqual(len(removed), 4)
        self.assertEqual(len(list(self.bdir.glob('pre_restore_*.zip'))), 5)
        self.assertEqual(len(list(self.bdir.glob('auto_year_*.zip'))), 10)
        self.assertEqual(len(list(self.bdir.glob('dscomposn_backup_manual_*.zip'))), 2)

        # ทดสอบ check/repair SQLite บนไฟล์จริงชั่วคราว
        db_file = Path(self.tmp.name) / 'test_health.sqlite3'
        conn = sqlite3.connect(str(db_file))
        conn.execute('CREATE TABLE composn_user (id INTEGER PRIMARY KEY)')
        conn.execute('CREATE INDEX idx_u ON composn_user(id)')
        conn.commit()
        conn.close()
        self.assertTrue(system_backup.check_sqlite_integrity(db_path=db_file)['ok'])
        rep = system_backup.repair_sqlite_and_clean_sessions(db_path=db_file)
        self.assertTrue(rep['integrity_ok'])

        # ทดสอบหน้า /admin/backups/ แสดงการ์ดสุขภาพระบบ + กด prune_backups
        ac = Client()
        ac.force_login(self.admin)
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media, AUDIT_LOG_DIR=self.audit_dir):
            html = ac.get(reverse('composn:admin_backups')).content.decode('utf-8')
            self.assertIn('สุขภาพระบบ', html)
            self.assertIn('repair_health', html)
            self.assertIn('prune_backups', html)

    def test_drive_test_connection_and_download_all_years(self):
        ac = Client()
        ac.force_login(self.admin)
        DriveBackupSetting.objects.update_or_create(
            pk=1, defaults={'folder_url': 'https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrSt',
                            'folder_id': '1AbCdEfGhIjKlMnOpQrSt'},
        )
        fake_resp = mock.MagicMock(status_code=200)
        fake_resp.json.return_value = {
            'id': '1AbCdEfGhIjKlMnOpQrSt', 'name': 'DSCOMPOSN Backups',
            'driveId': '0ADrive123', 'capabilities': {'canAddChildren': True},
        }
        fake_sess = mock.MagicMock()
        fake_sess.get.return_value = fake_resp
        with override_settings(BACKUP_DIR=self.bdir, MEDIA_ROOT=self.media):
            with mock.patch('composn.drive_upload._session', return_value=fake_sess):
                r = ac.post(reverse('composn:admin_year_archives'), {'action': 'test_drive'}, follow=True)
            self.assertIn('เชื่อมต่อ Google Drive สำเร็จ', r.content.decode('utf-8'))

            # สร้าง archive 2 ปี แล้วดาวน์โหลดรวมเป็น zip เดียว
            p68, _ = year_archive.build_year_archive(2568, archive_dir=self.adir, media_root=self.media)
            p69, _ = year_archive.build_year_archive(2569, archive_dir=self.adir, media_root=self.media)
            YearArchive.objects.update_or_create(academic_year=2568, defaults={'file_name': p68.name, 'status': 'ready'})
            YearArchive.objects.update_or_create(academic_year=2569, defaults={'file_name': p69.name, 'status': 'ready'})
            dl = ac.get(reverse('composn:admin_year_archive_download_all'))
            self.assertEqual(dl.status_code, 200)
            import io
            buf = io.BytesIO(b''.join(dl.streaming_content))
            dl.close()
            with zipfile.ZipFile(buf, 'r') as zf:
                names = set(zf.namelist())
                self.assertIn(p68.name, names)
                self.assertIn(p69.name, names)

    def test_stronger_admin_staff_passwords_and_annual_summary_export(self):
        import io
        import openpyxl
        from composn.forms import AdminSetPasswordForm, AdminUserCreateForm

        # AdminUserCreateForm: ปฏิเสธรหัสสั้น/ง่าย/ไม่ตรงกัน
        self.assertFalse(AdminUserCreateForm({'camp1_code': 'stf_short', 'role': 'staff', 'password': '1234', 'password_confirm': '1234'}).is_valid())
        self.assertFalse(AdminUserCreateForm({'camp1_code': 'stf_weak', 'role': 'staff', 'password': '12345678', 'password_confirm': '12345678'}).is_valid())
        self.assertFalse(AdminUserCreateForm({'camp1_code': 'stf_mis', 'role': 'staff', 'password': 'StrongPass!8', 'password_confirm': 'Different!8'}).is_valid())
        self.assertTrue(AdminUserCreateForm({'camp1_code': 'stf_ok', 'role': 'staff', 'password': 'StrongPass!8', 'password_confirm': 'StrongPass!8'}).is_valid())

        # AdminSetPasswordForm: บังคับ >=8 เฉพาะ Admin/Staff, นักเรียนยังตั้ง 4+ ตัวได้ และต้องตรงกันทั้ง 2 ช่อง
        staff = User.objects.create_user('stf_pw', role=User.ROLE_STAFF, is_first_login=False)
        stu = User.objects.create_user('69DS77', role=User.ROLE_MEMBER, academic_year=2569, school_name='โรงเรียนทดสอบ')
        self.assertFalse(AdminSetPasswordForm({'new_password': 'short', 'new_password_confirm': 'short', 'force_change': True}, target_user=staff).is_valid())
        self.assertFalse(AdminSetPasswordForm({'new_password': 'SafePassword9', 'new_password_confirm': 'Wrong9999', 'force_change': True}, target_user=staff).is_valid())
        self.assertTrue(AdminSetPasswordForm({'new_password': 'SafePassword9', 'new_password_confirm': 'SafePassword9', 'force_change': True}, target_user=staff).is_valid())
        self.assertTrue(AdminSetPasswordForm({'new_password': '1234', 'new_password_confirm': '1234', 'force_change': True}, target_user=stu).is_valid())

        # รายงานสรุปภาพรวมประจำปี (3 ชีต)
        ac = Client()
        ac.force_login(self.admin)
        r_exp = ac.get(reverse('composn:admin_exports') + '?kind=annual_summary&year=2569')
        self.assertEqual(r_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r_exp.content))
        self.assertEqual(len(wb.sheetnames), 3)
        self.assertIn('สรุปภาพรวม 2569', wb.sheetnames)
        self.assertIn('แยกตามโรงเรียน', wb.sheetnames)
        self.assertIn('แยกตามระดับชั้น', wb.sheetnames)


class Camp2StaffRoleAndRightsLockTests(TestCase):
    def setUp(self):
        from composn import rights
        from food.models import ScoreApproval

        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.exam_date_camp1 = 'วันสอบค่าย 1 เดิม'
        s.exam_date_camp2 = 'วันสอบค่าย 2 เดิม'
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()

        # สร้างบัญชีเจ้าหน้าที่ค่าย 2 ผ่านหน้าจัดการ Admin
        ac = Client()
        ac.force_login(self.admin)
        r = ac.post(reverse('composn:admin_admin_create'), {
            'camp1_code': 'staff_c2',
            'role': User.ROLE_CAMP2_STAFF,
            'password': 'Camp2Password!',
            'password_confirm': 'Camp2Password!',
            'staff_can_scores': 'on',
            'staff_can_attendance': 'on',
        })
        self.assertEqual(r.status_code, 302)
        self.c2_staff = User.objects.get(camp1_code='staff_c2')
        self.c2_staff.is_first_login = False
        self.c2_staff.save()
        self.assertEqual(self.c2_staff.role, User.ROLE_CAMP2_STAFF)
        self.assertFalse(self.c2_staff.staff_can_scores)
        self.assertFalse(self.c2_staff.staff_can_attendance)
        self.assertEqual(self.c2_staff.staff_permission_labels(), ['จัดการค่าย 2', 'การใช้สิทธิ์ค่าย 2'])

        # สร้างนักเรียนค่าย 1 และค่าย 2 ปีเก่า
        self.m1_old = User.objects.create_user(
            '68DS01', role=User.ROLE_MEMBER, first_name='หนึ่ง', last_name='ค่าย1',
            academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        self.m2_old = User.objects.create_user(
            '68DS02', camp2_code='68KM02', role=User.ROLE_MEMBER, first_name='สอง', last_name='ค่าย2',
            academic_year=2568, current_level='ม.4', is_first_login=False,
        )

        # เปิดรอบค่าย 1 ก่อนประกาศผล แล้วอนุมัติประกาศผลปี 2569
        self.rr1 = rights.open_round(2569, 1, self.admin, title='รอบค่าย1')
        self.ur1 = rights.confirm_rights(self.m1_old, self.rr1)
        ScoreApproval.objects.update_or_create(
            academic_year=2569, defaults={'is_approved': True, 'approved_by': self.admin},
        )

    def test_camp2_staff_home_admins_list_and_strict_permissions(self):
        ac = Client()
        ac.force_login(self.admin)
        admins_html = ac.get(reverse('composn:admin_admins')).content.decode('utf-8')
        self.assertIn('staff_c2', admins_html)
        self.assertIn('เจ้าหน้าที่ค่าย 2', admins_html)
        self.assertIn('จัดการค่าย 2', admins_html)
        self.assertIn('การใช้สิทธิ์ค่าย 2', admins_html)

        c2c = Client()
        c2c.force_login(self.c2_staff)
        # home & user_view_as ไปที่หน้าจัดการค่าย 2
        self.assertRedirects(c2c.get(reverse('composn:home')), reverse('food:camp2_manage'))
        self.assertIn('food:camp2_manage' and '/admin/camp2/', ac.get(reverse('composn:admin_user_view_as', args=[self.c2_staff.pk])).url)

        # เข้าเมนูจัดการค่าย 2 และดูประวัตินักเรียนแบบอ่านอย่างเดียวได้ (แต่ห้ามดู admin/staff หรือ export)
        camp2_html = c2c.get(reverse('food:camp2_manage') + '?year=2569').content.decode('utf-8')
        self.assertIn('จัดการค่าย 2', camp2_html)
        self.assertIn('ตั้งค่าการใช้สิทธิ์ค่าย 2', camp2_html)
        self.assertNotIn(reverse('food:score_announcement'), camp2_html)
        self.assertEqual(c2c.get(reverse('composn:admin_user_detail', args=[self.m2_old.pk])).status_code, 200)
        self.assertEqual(c2c.get(reverse('composn:admin_user_detail', args=[self.m2_old.pk]) + '?export=xlsx').status_code, 403)
        self.assertEqual(c2c.get(reverse('composn:admin_user_detail', args=[self.admin.pk])).status_code, 403)

        # ห้ามเข้าหน้า Admin หรือ Staff ค่าย 1
        for blocked_url in (
            reverse('composn:admin_dashboard'),
            reverse('composn:admin_users'),
            reverse('composn:admin_admins'),
            reverse('composn:admin_settings'),
            reverse('composn:admin_backups'),
            reverse('composn:admin_year_archives'),
            reverse('food:staff_scores'),
            reverse('food:staff_attendance'),
            reverse('food:orders'),
            reverse('food:score_announcement'),
            reverse('activities:staff_groups'),
        ):
            self.assertEqual(c2c.get(blocked_url).status_code, 403, f'camp2_staff should be blocked from {blocked_url}')

    def test_camp2_staff_rights_workflow_while_camp1_approved_locked(self):
        from composn.models import RightsRound, UseRecord

        c2c = Client()
        c2c.force_login(self.c2_staff)

        # 1. ห้ามเปิด/ปิด/ดู/แก้ไข/ลบรอบหรือข้อมูลค่าย 1 (403)
        self.assertEqual(c2c.post(reverse('composn:admin_open_round'), {'camp_level': '1', 'title': 'แอบเปิด'}).status_code, 403)
        self.assertEqual(c2c.get(reverse('composn:admin_round_detail', args=[self.rr1.pk])).status_code, 403)
        self.assertEqual(c2c.post(reverse('composn:admin_close_round', args=[self.rr1.pk])).status_code, 403)
        self.assertEqual(c2c.post(reverse('composn:admin_round_schedule', args=[self.rr1.pk]), {'title': 'แก้'}).status_code, 403)
        self.assertEqual(c2c.post(reverse('composn:admin_use_record_delete', args=[self.ur1.pk])).status_code, 403)

        # 2. เปิดรอบค่าย 2 ได้แม้ปีการศึกษา 2569 ประกาศผลค่าย 1 แล้ว!
        r_open = c2c.post(reverse('composn:admin_open_round'), {'camp_level': '2', 'title': 'รอบค่าย2'})
        self.assertEqual(r_open.status_code, 302)
        rr2 = RightsRound.objects.get(academic_year=2569, camp_level=2)
        self.assertTrue(rr2.is_open)

        # 3. หน้าตั้งค่าการใช้สิทธิ์: แก้ได้เฉพาะ exam_date_camp2 ไม่ทับ exam_date_camp1
        c2c.post(reverse('composn:admin_rights_settings'), {
            'exam_date_camp1': 'แอบแก้ค่าย1',
            'exam_date_camp2': 'สอบท้ายค่าย 2 วันที่ 20 ก.ย. 2569',
        })
        s = SystemSetting.get()
        self.assertEqual(s.exam_date_camp1, 'วันสอบค่าย 1 เดิม')
        self.assertEqual(s.exam_date_camp2, 'สอบท้ายค่าย 2 วันที่ 20 ก.ย. 2569')

        # 4. นำเข้าผู้ใช้สิทธิ์ค่าย 2 ได้ (preview + confirm)
        c2c.post(reverse('composn:admin_import_rights'), {
            'action': 'preview', 'year': '2569', 'raw_codes': '68KM02',
        })
        c2c.post(reverse('composn:admin_import_rights'), {
            'action': 'confirm_import', 'year': '2569', 'valid_codes': ['68DS02'],
        })
        self.assertTrue(UseRecord.objects.filter(user=self.m2_old, academic_year=2569, camp_level=2, is_used=True).exists())

        # 5. หน้าแสดงรายชื่อผู้ใช้สิทธิ์เห็นเฉพาะค่าย 2 (ไม่เห็น 68DS01 ของค่าย 1)
        ur_html = c2c.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8')
        self.assertIn('68KM02', ur_html)
        self.assertNotIn('68DS01', ur_html)

        # 6. ปิดรอบค่าย 2 (สร้างไฟล์สำรอง Excel) -> ดาวน์โหลดได้เฉพาะไฟล์ของค่าย 2, เปิดใหม่ได้
        c2c.post(reverse('composn:admin_close_round', args=[rr2.pk]), {'mark_waived': '1'})
        rr2.refresh_from_db()
        self.assertFalse(rr2.is_open)
        self.assertTrue(rr2.backup_file)
        dl2 = c2c.get(reverse('composn:admin_backup_download', args=[rr2.backup_file]))
        self.assertEqual(dl2.status_code, 200)
        dl2.close()
        c2c.post(reverse('composn:admin_reopen_round', args=[rr2.pk]))
        rr2.refresh_from_db()
        self.assertTrue(rr2.is_open)

        # 7. Admin ยังเปิดรอบค่าย 1 ไม่ได้เพราะประกาศผลแล้ว (ต้องขึ้น error)
        ac = Client()
        ac.force_login(self.admin)
        rounds_html = ac.get(reverse('composn:admin_rounds')).content.decode('utf-8')
        self.assertIn('id="rounds-approved-lock-banner"', rounds_html)
        r_bad_c1 = ac.post(reverse('composn:admin_open_round'), {'camp_level': '1', 'title': 'ค่าย1ซ้ำ'}, follow=True)
        self.assertIn('ไม่สามารถเปิดรอบใช้สิทธิ์ค่าย 1 ได้', r_bad_c1.content.decode('utf-8'))


class KmitlLogoAndHiddenRightsDisplayTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.media = Path(self.tmp.name) / 'media'
        self.media.mkdir(parents=True, exist_ok=True)
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()

    def test_logo_kmitl_upload_order_before_obec_and_clear(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        def make_png():
            buf = io.BytesIO()
            Image.new('RGB', (40, 40), (255, 120, 0)).save(buf, format='PNG')
            return buf.getvalue()

        ac = Client()
        ac.force_login(self.admin)
        with override_settings(MEDIA_ROOT=self.media):
            r = ac.post(reverse('composn:admin_settings'), {
                'action': 'save_all_settings',
                'site_title': 'สอวน.คอมพิวเตอร์',
                'current_academic_year': '2569',
                'max_rights': '5',
                'max_absences': '5',
                'auto_logout_minutes': '15',
                'display_title': 'สรุป',
                'logo_kmitl': SimpleUploadedFile('kmitl.png', make_png(), content_type='image/png'),
                'logo_obec': SimpleUploadedFile('obec.png', make_png(), content_type='image/png'),
            }, follow=True)
            self.assertEqual(r.status_code, 200)
            s = SystemSetting.get()
            self.assertTrue(bool(s.logo_kmitl))
            self.assertTrue(bool(s.logo_obec))
            self.assertTrue(s.logo_kmitl.name.lower().endswith('.png'))

            # หน้า Settings แสดงช่อง ตรา สจล. ก่อน สพฐ.
            set_html = ac.get(reverse('composn:admin_settings')).content.decode('utf-8')
            self.assertIn('name="logo_kmitl"', set_html)
            self.assertLess(set_html.index('รูปตรา สจล.'), set_html.index('รูปสพฐ.'))

            # หน้า Login และ Verify เกียรติบัตร แสดงตรา สจล. ก่อน สพฐ.
            anon = Client()
            login_html = anon.get(reverse('composn:login')).content.decode('utf-8')
            self.assertIn(s.logo_kmitl.url, login_html)
            self.assertIn(s.logo_obec.url, login_html)
            self.assertLess(login_html.index(s.logo_kmitl.url), login_html.index(s.logo_obec.url))

            verify_html = anon.get(reverse('food:certificate_verify_index')).content.decode('utf-8')
            self.assertLess(verify_html.index(s.logo_kmitl.url), verify_html.index(s.logo_obec.url))

            # ลบโลโก้ สจล. ได้
            ac.post(reverse('composn:admin_settings'), {
                'action': 'save_all_settings',
                'site_title': 'สอวน.คอมพิวเตอร์',
                'current_academic_year': '2569',
                'max_rights': '5',
                'max_absences': '5',
                'auto_logout_minutes': '15',
                'display_title': 'สรุป',
                'clear_logo_kmitl': '1',
            })
            self.assertFalse(bool(SystemSetting.get().logo_kmitl))

    def test_use_records_and_display_hidden_after_camp1_approval_and_camp2_close(self):
        from composn import rights
        from food.models import ScoreApproval

        m1 = User.objects.create_user(
            '68DS11', role=User.ROLE_MEMBER, first_name='เอ', last_name='ค่ายหนึ่ง',
            academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        m2 = User.objects.create_user(
            '68DS12', camp2_code='68KM12', role=User.ROLE_MEMBER, first_name='บี', last_name='ค่ายสอง',
            academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        rr1 = rights.open_round(2569, 1, self.admin, title='ค่าย1')
        rights.confirm_rights(m1, rr1)

        ac = Client()
        ac.force_login(self.admin)

        # 1. ก่อนประกาศผลค่าย 1 -> เห็น 68DS11 ทั้ง 2 หน้า
        self.assertIn('68DS11', ac.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8'))
        self.assertIn('68DS11', ac.get(reverse('composn:display') + '?year=2569').content.decode('utf-8'))

        # 2. หลังประกาศผลค่าย 1 -> หน้าแสดงรายชื่อผู้ใช้สิทธิ์และ /display/ ต้องว่างเปล่า
        ScoreApproval.objects.update_or_create(
            academic_year=2569, defaults={'is_approved': True, 'approved_by': self.admin},
        )
        ur_c1_hidden = ac.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8')
        dp_c1_hidden = ac.get(reverse('composn:display') + '?year=2569').content.decode('utf-8')
        self.assertNotIn('68DS11', ur_c1_hidden)
        self.assertNotIn('68DS11', dp_c1_hidden)

        # 3. เปิดรอบค่าย 2 และยืนยันสิทธิ์ -> เห็นเฉพาะ 68KM12 (ไม่เห็น 68DS11)
        rr2 = rights.open_round(2569, 2, self.admin, title='ค่าย2')
        rights.confirm_rights(m2, rr2)
        ur_c2_open = ac.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8')
        dp_c2_open = ac.get(reverse('composn:display') + '?year=2569').content.decode('utf-8')
        self.assertIn('68KM12', ur_c2_open)
        self.assertIn('68KM12', dp_c2_open)
        self.assertNotIn('68DS11', ur_c2_open)
        self.assertNotIn('68DS11', dp_c2_open)

        # 4. ปิดรอบค่าย 2 -> ว่างเปล่าทั้งหมด! (ทั้ง /admin/use-records/ และ /display/)
        rights.close_round(rr2, self.admin, mark_waived=False)
        ur_c2_closed = ac.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8')
        dp_c2_closed = ac.get(reverse('composn:display') + '?year=2569').content.decode('utf-8')
        self.assertNotIn('68KM12', ur_c2_closed)
        self.assertNotIn('68KM12', dp_c2_closed)
        self.assertIn('ค่าย 2 ปิดรอบแล้ว', ur_c2_closed)
        self.assertIn('ค่าย 2 ปิดรอบแล้ว', dp_c2_closed)

        # 5. เปิดรอบค่าย 2 ใหม่อีกครั้ง -> กลับมาแสดง 68KM12 ตามปกติ
        rights.reopen_round(rr2, self.admin)
        self.assertIn('68KM12', ac.get(reverse('composn:admin_use_records') + '?year=2569').content.decode('utf-8'))
        self.assertIn('68KM12', ac.get(reverse('composn:display') + '?year=2569').content.decode('utf-8'))


class AllUsersMenuAndPasswordUxTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()
        self.staff = User.objects.create_user('stf_all', role=User.ROLE_STAFF, is_first_login=False)
        self.c2_staff = User.objects.create_user('c2_all', role=User.ROLE_CAMP2_STAFF, is_first_login=False)
        self.stu = User.objects.create_user(
            '69DS90', role=User.ROLE_MEMBER, first_name='ทดสอบ', last_name='ทุกคน',
            school_name='โรงเรียนตัวอย่าง', academic_year=2569, current_level='ม.4', is_first_login=False,
        )

    def test_all_users_page_permissions_menu_link_and_filters(self):
        # เฉพาะ Admin เท่านั้น
        for u in (self.staff, self.c2_staff, self.stu):
            c = Client()
            c.force_login(u)
            self.assertEqual(c.get(reverse('composn:admin_all_users')).status_code, 403)

        ac = Client()
        ac.force_login(self.admin)
        url_all = reverse('composn:admin_all_users')
        html = ac.get(url_all).content.decode('utf-8')
        # เห็นผู้ใช้ครบทุกบทบาท
        for code in ('admin', 'stf_all', 'c2_all', '69DS90'):
            self.assertIn(code, html)
        # เมนู topbar "ผู้ใช้" ชี้ตรงไปหน้าผู้ใช้ทั้งหมด
        self.assertIn(f'href="{url_all}"', html)
        self.assertIn('ผู้ใช้ทั้งหมด', html)
        self.assertIn('initPasswordToggles', html)

        # กรองตามบทบาท
        c2_html = ac.get(url_all + '?role=camp2_staff').content.decode('utf-8')
        self.assertIn('c2_all', c2_html)
        self.assertNotIn('69DS90', c2_html)

    def test_password_confirm_and_toggle_across_forms(self):
        from composn.forms import UserForm

        ac = Client()
        ac.force_login(self.admin)

        # 1. AdminUserCreateForm (admin_admin_create)
        create_html = ac.get(reverse('composn:admin_admin_create')).content.decode('utf-8')
        self.assertIn('name="password_confirm"', create_html)
        self.assertIn('initPasswordToggles', create_html)

        # 2. UserForm (admin_user_create) มี password_confirm และตรวจไม่ตรงกัน
        self.assertFalse(UserForm({
            'camp1_code': '69DS91', 'full_name': 'ทดสอบ สอง', 'role': User.ROLE_MEMBER,
            'academic_year': '2569', 'current_level': 'ม.4', 'is_active': 'on',
            'password': 'Pass1234', 'password_confirm': 'Mismatch',
        }).is_valid())
        self.assertTrue(UserForm({
            'camp1_code': '69DS91', 'full_name': 'ทดสอบ สอง', 'role': User.ROLE_MEMBER,
            'academic_year': '2569', 'current_level': 'ม.4', 'is_active': 'on',
            'password': 'Pass1234', 'password_confirm': 'Pass1234',
        }).is_valid())

        # เมื่อแก้ไขผู้ใช้เดิม (instance.pk) ไม่ต้องมี password หรือ password_confirm
        edit_form = UserForm(instance=self.stu)
        self.assertNotIn('password', edit_form.fields)
        self.assertNotIn('password_confirm', edit_form.fields)

        # 3. AdminSetPasswordForm (admin_user_detail / admin_user_set_password)
        detail_html = ac.get(reverse('composn:admin_user_detail', args=[self.stu.pk])).content.decode('utf-8')
        self.assertIn('name="new_password_confirm"', detail_html)
        self.assertIn('initPasswordToggles', detail_html)

        ac.post(reverse('composn:admin_user_set_password', args=[self.stu.pk]), {
            'new_password': 'NewPw1234', 'new_password_confirm': 'WrongPw', 'force_change': 'on',
        })
        self.stu.refresh_from_db()
        self.assertFalse(self.stu.check_password('NewPw1234'))

        ac.post(reverse('composn:admin_user_set_password', args=[self.stu.pk]), {
            'new_password': 'NewPw1234', 'new_password_confirm': 'NewPw1234', 'force_change': 'on',
        })
        self.stu.refresh_from_db()
        self.assertTrue(self.stu.check_password('NewPw1234'))


class Camp2StaffBrandingThemeAndSimTests(TestCase):
    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self._override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._override.enable()

        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.camp2_staff_theme_primary = '#D9722B'
        s.camp2_staff_theme_gradient = '#6E3B1E'
        s.staff_theme_primary = '#0f4c5c'
        s.staff_theme_gradient = '#1a759f'
        s.save()

        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()

        self.staff = User.objects.create_user('stf_theme', role=User.ROLE_STAFF, is_first_login=False)
        self.c2_staff = User.objects.create_user('c2_kmitl', role=User.ROLE_CAMP2_STAFF, is_first_login=False)
        self.stu1 = User.objects.create_user(
            '69DS01', role=User.ROLE_MEMBER, first_name='เอ', last_name='หนึ่ง',
            school_name='โรงเรียน ก', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        self.stu2 = User.objects.create_user(
            '69DS02', role=User.ROLE_MEMBER, first_name='บี', last_name='สอง',
            school_name='โรงเรียน ข', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        self.stu3 = User.objects.create_user(
            '69DS03', role=User.ROLE_MEMBER, first_name='ซี', last_name='สาม',
            school_name='โรงเรียน ค', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        self.stu4 = User.objects.create_user(
            '69DS04', role=User.ROLE_MEMBER, first_name='ดี', last_name='สี่',
            school_name='โรงเรียน ง', academic_year=2569, current_level='ม.4', is_first_login=False,
        )

    def tearDown(self):
        self._override.disable()
        self._tmp_media.cleanup()

    @staticmethod
    def _make_png(name):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = BytesIO()
        Image.new('RGBA', (24, 24), (200, 100, 50, 255)).save(buf, format='PNG')
        return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')

    def test_camp2_staff_logo_and_kmitl_sidebar_theme(self):
        s = SystemSetting.get()
        s.logo_center = self._make_png('center_logo.png')
        s.logo_kmitl = self._make_png('kmitl_logo.png')
        s.save()
        s.refresh_from_db()

        # 1. เจ้าหน้าที่ค่าย 2 เห็นตรา สจล. และโทนสีส้มอ่อน-น้ำตาล
        c2 = Client()
        c2.force_login(self.c2_staff)
        c2_html = c2.get(reverse('food:camp2_manage')).content.decode('utf-8')
        self.assertIn(f'src="{s.logo_kmitl.url}"', c2_html)
        self.assertIn('alt="ตรา สจล."', c2_html)
        self.assertNotIn(f'src="{s.logo_center.url}"', c2_html)
        self.assertIn('#D9722B', c2_html)
        self.assertIn('#6E3B1E', c2_html)

        # 2. Admin / Staff / Member ยังคงเห็นตราศูนย์อบรมและธีมเดิม
        for user_obj, expected_color in (
            (self.admin, '#1a237e'),
            (self.staff, '#0f4c5c'),
            (self.stu1, '#1b5e20'),
        ):
            cl = Client()
            cl.force_login(user_obj)
            url = reverse('composn:profile') if user_obj.role == User.ROLE_MEMBER else reverse('composn:admin_dashboard')
            html = cl.get(url).content.decode('utf-8')
            self.assertIn(f'src="{s.logo_center.url}"', html)
            self.assertIn(expected_color, html)

        # 3. หน้าตั้งค่าสีมี field และบันทึกได้ทั้ง save_all_settings และ save_theme (ปฏิเสธ hex ผิด)
        ac = Client()
        ac.force_login(self.admin)
        settings_html = ac.get(reverse('composn:admin_settings')).content.decode('utf-8')
        self.assertIn('name="camp2_staff_theme_primary"', settings_html)
        self.assertIn('name="camp2_staff_theme_gradient"', settings_html)
        self.assertIn('โทน สจล.', settings_html)

        ac.post(reverse('composn:admin_settings'), {
            'action': 'save_all_settings',
            'camp2_staff_theme_primary': '#E07A2F',
            'camp2_staff_theme_gradient': '#5C2F14',
        })
        s = SystemSetting.get()
        self.assertEqual(s.camp2_staff_theme_primary, '#E07A2F')
        self.assertEqual(s.camp2_staff_theme_gradient, '#5C2F14')
        self.assertEqual(s.staff_theme_primary, '#0f4c5c')

        ac.post(reverse('composn:admin_settings'), {
            'action': 'save_theme',
            'camp2_staff_theme_primary': '#C85E20',
            'camp2_staff_theme_gradient': 'not-a-hex',
        })
        s = SystemSetting.get()
        self.assertEqual(s.camp2_staff_theme_primary, '#C85E20')
        self.assertEqual(s.camp2_staff_theme_gradient, '#5C2F14')

        # 4. หากยังไม่ตั้งตรา สจล. ให้ fallback เป็นตราศูนย์อบรม
        s.logo_kmitl = None
        s.save()
        c2_fallback = c2.get(reverse('food:camp2_manage')).content.decode('utf-8')
        self.assertIn(f'src="{s.logo_center.url}"', c2_fallback)

    def test_step13_simulation_without_waiting_and_no_db_mutation(self):
        from food.models import Camp2Candidate, Camp2Workflow, QualificationResult, ScoreApproval
        from food.services_camp2 import (
            add_camp2_extra_candidates,
            admin_update_candidate_status,
            assign_camp2_codes,
            open_camp2_confirmation,
        )

        # สร้างผลคะแนนที่อนุมัติแล้ว
        ScoreApproval.objects.create(academic_year=2569, is_approved=True, approved_by=self.admin)
        for rank, (stu, passed, total) in enumerate([
            (self.stu1, True, 90),
            (self.stu2, True, 85),
            (self.stu3, True, 80),
            (self.stu4, False, 70),
        ], start=1):
            QualificationResult.objects.create(
                academic_year=2569, user=stu, passed=passed, total=total, rank=rank,
            )

        ac = Client()
        ac.force_login(self.admin)
        c2 = Client()
        c2.force_login(self.c2_staff)

        # ก่อนเปิด 1.1 -> HTTP 400 JSON
        bad = ac.get(reverse('food:camp2_manage') + '?year=2569&simulate=1')
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()['ok'])

        # เปิด 1.1 และเพิ่ม 1.2 (stu4)
        open_camp2_confirmation(2569, self.admin)
        add_camp2_extra_candidates(2569, [self.stu4.pk], self.admin)

        cand1 = Camp2Candidate.objects.get(academic_year=2569, user=self.stu1)
        cand2 = Camp2Candidate.objects.get(academic_year=2569, user=self.stu2)
        cand3 = Camp2Candidate.objects.get(academic_year=2569, user=self.stu3)
        cand4 = Camp2Candidate.objects.get(academic_year=2569, user=self.stu4)

        # stu1 = confirmed, stu2 = pending (ยังไม่ยืนยัน), stu3 = waived (initial), stu4 = waived (extra)
        admin_update_candidate_status(2569, cand1.pk, Camp2Candidate.STATUS_CONFIRMED, self.admin)
        admin_update_candidate_status(2569, cand3.pk, Camp2Candidate.STATUS_WAIVED, self.admin)
        admin_update_candidate_status(2569, cand4.pk, Camp2Candidate.STATUS_WAIVED, self.admin)

        # ตรวจหน้าจัดการค่าย 2 มีปุ่มจำลองและ modal
        page_html = c2.get(reverse('food:camp2_manage') + '?year=2569').content.decode('utf-8')
        self.assertIn('จำลองรหัสค่าย 2 (ยังไม่ยืนยัน)', page_html)
        self.assertIn('simulateCamp2Modal', page_html)

        # เรียก API จำลองได้ทั้ง Admin และ เจ้าหน้าที่ค่าย 2 แม้ pending_count > 0
        for cl in (ac, c2):
            resp = cl.get(reverse('food:camp2_manage') + '?year=2569&simulate=1')
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertTrue(data['ok'])
            self.assertEqual(data['pending_count'], 1)
            self.assertEqual(data['confirmed_count'], 1)
            self.assertEqual(data['waived_initial_count'], 1)
            self.assertEqual(data['waived_extra_count'], 1)
            self.assertEqual(data['assigned_total'], 3)
            self.assertFalse(data['codes_assigned'])
            self.assertFalse(data['can_assign'])

            by_code = {r['camp1_code']: r for r in data['rows']}
            self.assertEqual(by_code['69DS01']['simulated_code'], '69KM01')
            self.assertFalse(by_code['69DS01']['is_simulated_pending'])
            self.assertEqual(by_code['69DS02']['simulated_code'], '69KM02')
            self.assertTrue(by_code['69DS02']['is_simulated_pending'])
            self.assertEqual(by_code['69DS03']['simulated_code'], '69KM03')
            self.assertEqual(by_code['69DS04']['simulated_code'], '')

        # ต้องไม่มีการแก้ไขฐานข้อมูลใดๆ
        wf = Camp2Workflow.objects.get(academic_year=2569)
        self.assertFalse(wf.codes_assigned)
        for u in (self.stu1, self.stu2, self.stu3, self.stu4):
            u.refresh_from_db()
            self.assertIsNone(u.camp2_code)
        for c in Camp2Candidate.objects.filter(academic_year=2569):
            self.assertEqual(c.assigned_camp2_code, '')

        # เมื่อยืนยันครบทุกคน -> can_assign=True และลำดับตรงกับ assign_camp2_codes จริง
        admin_update_candidate_status(2569, cand2.pk, Camp2Candidate.STATUS_CONFIRMED, self.admin)
        sim_ready = ac.get(reverse('food:camp2_manage') + '?year=2569&simulate=1').json()
        self.assertTrue(sim_ready['can_assign'])
        sim_map = {r['camp1_code']: r['simulated_code'] for r in sim_ready['rows']}

        assign_camp2_codes(2569, self.admin)
        real_map = {
            c.user.camp1_code: c.assigned_camp2_code
            for c in Camp2Candidate.objects.filter(academic_year=2569).select_related('user')
        }
        self.assertEqual(sim_map, real_map)


class AllYearsFilterAndPairedCampPasswordTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()

    def test_admin_users_all_years_filter_and_search(self):
        from composn.models import ArchiveRecord

        for yr, code, lv in ((2566, '66DS01', 'ม.3'), (2567, '67DS01', 'ม.4'), (2568, '68DS01', 'ม.4'), (2569, '69DS01', 'ม.4')):
            User.objects.create_user(
                code, role=User.ROLE_MEMBER, first_name=f'นักเรียน{yr}', last_name='ทดสอบ',
                school_name=f'โรงเรียน {yr}', academic_year=yr, current_level=lv, is_first_login=False,
            )
        # นักเรียนที่ไม่สามารถใช้สิทธิ์ได้: 1) จบ ม.6 แล้ว (2566 ม.4 -> 2569 หมดสิทธิ์)
        User.objects.create_user(
            '66DS99', role=User.ROLE_MEMBER, first_name='จบแล้ว', last_name='หมดสิทธิ์',
            school_name='โรงเรียน เก่า', academic_year=2566, current_level='ม.4', is_first_login=False,
        )
        # 2) ใช้สิทธิ์ครบ max_rights
        s = SystemSetting.get()
        max_r = s.max_rights
        u_max = User.objects.create_user(
            '67DS98', role=User.ROLE_MEMBER, first_name='ครบสิทธิ์', last_name='ทดสอบ',
            school_name='โรงเรียน ครบ', academic_year=2567, current_level='ม.1', is_first_login=False,
        )
        for i in range(max_r):
            ArchiveRecord.objects.create(
                user=u_max, academic_year=2560 + i, camp_level=1, rights_code='67DS98',
            )
        # 3) บัญชีถูกระงับ
        User.objects.create_user(
            '68DS97', role=User.ROLE_MEMBER, first_name='ระงับ', last_name='บัญชี',
            school_name='โรงเรียน ระงับ', academic_year=2568, current_level='ม.4',
            is_first_login=False, is_active=False,
        )

        ac = Client()
        ac.force_login(self.admin)

        # กรณีบั๊กเดิม: ส่ง tab=current พร้อม year=all ต้องบังคับแสดงทุกปีการศึกษา (ค่าเริ่มต้น = สามารถใช้สิทธิ์ได้)
        html_all = ac.get(reverse('composn:admin_users') + '?tab=current&year=all').content.decode('utf-8')
        for code in ('66DS01', '67DS01', '68DS01', '69DS01'):
            self.assertIn(code, html_all)
        for bad in ('66DS99', '67DS98', '68DS97'):
            self.assertNotIn(bad, html_all)
        self.assertIn('รายชื่อนักเรียนทุกปีการศึกษา', html_all)
        self.assertIn('option value="eligible" selected', html_all)

        # กรองไม่สามารถใช้สิทธิ์ได้
        html_inelig = ac.get(reverse('composn:admin_users') + '?year=all&rights_eligible=ineligible').content.decode('utf-8')
        for bad in ('66DS99', '67DS98', '68DS97'):
            self.assertIn(bad, html_inelig)
        for ok in ('66DS01', '67DS01', '68DS01', '69DS01'):
            self.assertNotIn(ok, html_inelig)

        # กรองทุกสถานะสิทธิ์
        html_every = ac.get(reverse('composn:admin_users') + '?year=all&rights_eligible=all').content.decode('utf-8')
        for code in ('66DS01', '67DS01', '68DS01', '69DS01', '66DS99', '67DS98', '68DS97'):
            self.assertIn(code, html_every)

        # กรองบัญชีถูกระงับโดยไม่ส่ง rights_eligible -> ต้องยังแสดงบัญชีที่ถูกระงับ
        html_inactive = ac.get(reverse('composn:admin_users') + '?year=all&active=0').content.decode('utf-8')
        self.assertIn('68DS97', html_inactive)

        # ค้นหาข้ามทุกปีการศึกษาได้
        for code, others in (
            ('66DS01', ('67DS01', '68DS01', '69DS01')),
            ('67DS01', ('66DS01', '68DS01', '69DS01')),
            ('68DS01', ('66DS01', '67DS01', '69DS01')),
        ):
            res_html = ac.get(reverse('composn:admin_users') + f'?tab=current&year=all&q={code}').content.decode('utf-8')
            self.assertIn(code, res_html)
            for other in others:
                self.assertNotIn(other, res_html)

        # เลือกปีเฉพาะเจาะจงยังคงกรองเฉพาะปีนั้น
        html_2569 = ac.get(reverse('composn:admin_users') + '?year=2569&tab=current').content.decode('utf-8')
        self.assertIn('69DS01', html_2569)
        for old_code in ('66DS01', '67DS01', '68DS01'):
            self.assertNotIn(old_code, html_2569)

    def test_users_rights_tab_switches_to_camp2_after_approval_and_counts_match_filters(self):
        from composn.models import UseRecord
        from food.models import ScoreApproval

        User.objects.create_user(
            '69DS01', role=User.ROLE_MEMBER, first_name='ปจ1', last_name='ทดสอบ',
            school_name='โรงเรียน ก', academic_year=2569, current_level='ม.4', is_first_login=True,
        )
        User.objects.create_user(
            '69DS02', role=User.ROLE_MEMBER, first_name='ปจ2', last_name='ทดสอบ',
            school_name='โรงเรียน ข', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        r1_a = User.objects.create_user(
            '68DS01', role=User.ROLE_MEMBER, first_name='ส1ก', last_name='ทดสอบ',
            school_name='โรงเรียน ค', academic_year=2568, current_level='ม.4', is_first_login=True,
        )
        r1_b = User.objects.create_user(
            '68DS02', role=User.ROLE_MEMBER, first_name='ส1ข', last_name='ทดสอบ',
            school_name='โรงเรียน ง', academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        UseRecord.objects.create(user=r1_a, academic_year=2569, camp_level=1, is_used=True, rights_code='68DS01')
        UseRecord.objects.create(user=r1_b, academic_year=2569, camp_level=1, is_used=True, rights_code='68DS02')

        ac = Client()
        ac.force_login(self.admin)

        # 1. ก่อนประกาศผลค่าย 1: แสดงผู้ใช้สิทธิ์ค่าย 1 และตัวเลขแท็บตรงกับรายการที่กรองจริง
        resp_all = ac.get(reverse('composn:admin_users') + '?year=2569&tab=rights')
        self.assertEqual(resp_all.context['current_count'], 2)
        self.assertEqual(resp_all.context['rights_count'], 2)
        self.assertEqual(resp_all.context['all_count'], 4)
        self.assertEqual(resp_all.context['page'].paginator.count, 2)
        html_all = resp_all.content.decode('utf-8')
        self.assertIn('68DS01', html_all)
        self.assertIn('68DS02', html_all)

        resp_filt = ac.get(reverse('composn:admin_users') + '?year=2569&tab=rights&pw_status=first')
        self.assertEqual(resp_filt.context['current_count'], 1)
        self.assertEqual(resp_filt.context['rights_count'], 1)
        self.assertEqual(resp_filt.context['all_count'], 2)
        self.assertEqual(resp_filt.context['page'].paginator.count, 1)
        html_filt = resp_filt.content.decode('utf-8')
        self.assertIn('68DS01', html_filt)
        self.assertNotIn('68DS02', html_filt)

        # 2. หลังประกาศผลค่าย 1: แท็บนักเรียนใช้สิทธิ์นับใหม่เฉพาะค่าย 2 (ไม่รวมค่าย 1 เดิม)
        ScoreApproval.objects.create(academic_year=2569, is_approved=True, approved_by=self.admin)
        resp_empty = ac.get(reverse('composn:admin_users') + '?year=2569&tab=rights')
        self.assertEqual(resp_empty.context['rights_camp_level'], 2)
        self.assertEqual(resp_empty.context['rights_count'], 0)
        self.assertEqual(resp_empty.context['page'].paginator.count, 0)
        self.assertIn('นักเรียนใช้สิทธิ์ค่าย 2', resp_empty.content.decode('utf-8'))
        self.assertNotIn('68DS01', resp_empty.content.decode('utf-8'))

        # เพิ่มผู้ใช้สิทธิ์ค่าย 2 จำนวน 2 คน (ยังไม่เปลี่ยนรหัส 1 คน, เปลี่ยนแล้ว 1 คน)
        r2_a = User.objects.create_user(
            '67DS05', camp2_code='67KM05', role=User.ROLE_MEMBER, first_name='ส2ก', last_name='ทดสอบ',
            school_name='โรงเรียน จ', academic_year=2567, current_level='ม.3', is_first_login=True,
        )
        r2_b = User.objects.create_user(
            '67DS06', camp2_code='67KM06', role=User.ROLE_MEMBER, first_name='ส2ข', last_name='ทดสอบ',
            school_name='โรงเรียน ฉ', academic_year=2567, current_level='ม.3', is_first_login=False,
        )
        UseRecord.objects.create(user=r2_a, academic_year=2569, camp_level=2, is_used=True, rights_code='67KM05')
        UseRecord.objects.create(user=r2_b, academic_year=2569, camp_level=2, is_used=True, rights_code='67KM06')

        resp_c2 = ac.get(reverse('composn:admin_users') + '?year=2569&tab=rights')
        self.assertEqual(resp_c2.context['rights_count'], 2)
        self.assertEqual(resp_c2.context['page'].paginator.count, 2)
        self.assertIn('67KM05', resp_c2.content.decode('utf-8'))
        self.assertIn('67KM06', resp_c2.content.decode('utf-8'))
        self.assertNotIn('68DS01', resp_c2.content.decode('utf-8'))

        resp_c2_f = ac.get(reverse('composn:admin_users') + '?year=2569&tab=rights&pw_status=first')
        self.assertEqual(resp_c2_f.context['rights_count'], 1)
        self.assertEqual(resp_c2_f.context['page'].paginator.count, 1)
        self.assertIn('67KM05', resp_c2_f.content.decode('utf-8'))
        self.assertNotIn('67KM06', resp_c2_f.content.decode('utf-8'))

        # ทดสอบตัวกรองใหม่ rights_used (ใช้สิทธิ์แล้ว / ยังไม่ใช้สิทธิ์) และป้ายข้อความแบบสั้นไม่มี ()
        r_used_year = ac.get(reverse('composn:admin_users') + '?year=2569&tab=current&rights_used=used')
        self.assertEqual(r_used_year.context['tab'], 'rights')
        self.assertEqual(r_used_year.context['rights_count'], 2)
        self.assertEqual(r_used_year.context['current_count'], 0)
        u_html = r_used_year.content.decode('utf-8')
        self.assertIn('67KM05', u_html)
        self.assertIn('67KM06', u_html)
        self.assertNotIn('69DS01', u_html)
        self.assertIn('ทุกปีการศึกษา</option>', u_html)
        self.assertIn('ใช้สิทธิ์ได้</option>', u_html)
        self.assertIn('ใช้สิทธิ์แล้ว</option>', u_html)
        self.assertIn('ยังไม่ใช้สิทธิ์</option>', u_html)
        self.assertIn('ทุกค่าย</option>', u_html)
        self.assertIn('ทุกรหัสผ่าน</option>', u_html)
        self.assertIn('ทุกสุขภาพ/อาหาร</option>', u_html)
        self.assertNotIn('ศิษย์เก่าทั้งหมด', u_html)
        self.assertNotIn('ไม่มีรหัสค่าย 2)', u_html)
        self.assertNotIn('(รหัสเริ่มต้น)', u_html)

        r_unused_year = ac.get(reverse('composn:admin_users') + '?year=2569&tab=current&rights_used=unused')
        self.assertEqual(r_unused_year.context['current_count'], 2)
        self.assertEqual(r_unused_year.context['rights_count'], 0)
        self.assertIn('69DS01', r_unused_year.content.decode('utf-8'))
        self.assertNotIn('67KM05', r_unused_year.content.decode('utf-8'))

        # ทดสอบสถานการณ์จริง: ปีระบบ = 2569 (ประกาศผลค่าย 1 แล้ว), เลือกกรอง "ปี 2568" (รุ่นนักเรียน) + "ใช้สิทธิ์ได้" + "ใช้สิทธิ์แล้ว" + "ค่าย 2"
        # ต้องแสดงนักเรียนรุ่นปี 2568 ที่มากดใช้สิทธิ์ค่าย 2 ในปีปัจจุบัน (2569)
        c68_used = User.objects.create_user(
            '68DS09', camp2_code='68KM09', role=User.ROLE_MEMBER, first_name='รุ่น68ใช้', last_name='ทดสอบ',
            school_name='โรงเรียน ช', academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        c68_unused = User.objects.create_user(
            '68DS10', camp2_code='68KM10', role=User.ROLE_MEMBER, first_name='รุ่น68ไม่ใช้', last_name='ทดสอบ',
            school_name='โรงเรียน ซ', academic_year=2568, current_level='ม.4', is_first_login=False,
        )
        UseRecord.objects.create(user=c68_used, academic_year=2569, camp_level=2, is_used=True, rights_code='68KM09')

        r_68_used = ac.get(reverse('composn:admin_users') + '?year=2568&rights_eligible=eligible&rights_used=used&camp=2')
        h_68_used = r_68_used.content.decode('utf-8')
        self.assertIn('68KM09', h_68_used)
        self.assertNotIn('68KM10', h_68_used)
        self.assertNotIn('67KM05', h_68_used)
        self.assertEqual(r_68_used.context['all_count'], 1)
        self.assertIn('รายชื่อนักเรียนรุ่นปี 2568', h_68_used)

        r_68_unused = ac.get(reverse('composn:admin_users') + '?year=2568&rights_eligible=eligible&rights_used=unused&camp=2')
        h_68_unused = r_68_unused.content.decode('utf-8')
        self.assertIn('68KM10', h_68_unused)
        self.assertNotIn('68KM09', h_68_unused)
        self.assertEqual(r_68_unused.context['all_count'], 1)

        r_68_all = ac.get(reverse('composn:admin_users') + '?year=2568&rights_eligible=eligible&camp=2')
        h_68_all = r_68_all.content.decode('utf-8')
        self.assertIn('68KM09', h_68_all)
        self.assertIn('68KM10', h_68_all)
        self.assertEqual(r_68_all.context['all_count'], 2)

        # บนทุกปีการศึกษา (year=all): ใช้สิทธิ์แล้วแสดงเฉพาะผู้ที่ยืนยันสิทธิ์รอบปัจจุบัน (ค่าย 2 ปี 2569)
        r_used_all = ac.get(reverse('composn:admin_users') + '?year=all&rights_used=used').content.decode('utf-8')
        for code in ('67KM05', '67KM06', '68KM09'):
            self.assertIn(code, r_used_all)
        for old_code in ('68DS01', '68DS02', '68KM10', '69DS01'):
            self.assertNotIn(old_code, r_used_all)

        r_unused_all = ac.get(reverse('composn:admin_users') + '?year=all&rights_used=unused').content.decode('utf-8')
        for code in ('69DS01', '69DS02', '68KM10'):
            self.assertIn(code, r_unused_all)
        for used_code in ('67KM05', '67KM06', '68KM09'):
            self.assertNotIn(used_code, r_unused_all)

    def test_camp1_and_camp2_initial_and_reset_password_pairing(self):
        m = User.objects.create_user(
            '68DS01', role=User.ROLE_MEMBER, camp2_code='68KM01',
            first_name='สมชาย', last_name='ค่ายสอง', school_name='โรงเรียนทดสอบ',
            academic_year=2568, current_level='ม.4', is_first_login=True,
        )

        # 1. ค่าเริ่มต้น: จับคู่ชื่อผู้ใช้กับรหัสผ่าน (ทั้งตัวเล็ก/ใหญ่) และห้ามจับคู่สลับกัน
        for uname, pw in (('68DS01', '68DS01'), ('68ds01', '68ds01'), ('68KM01', '68KM01'), ('68km01', '68km01')):
            c = Client()
            r = c.post(reverse('composn:login'), {'username': uname, 'password': pw})
            self.assertRedirects(r, reverse('composn:change_password'), fetch_redirect_response=False)
            self.assertEqual(int(c.session['_auth_user_id']), m.pk)

        for bad_user, bad_pw in (('68DS01', '68KM01'), ('68KM01', '68DS01')):
            c = Client()
            r = c.post(reverse('composn:login'), {'username': bad_user, 'password': bad_pw})
            self.assertEqual(r.status_code, 200)
            self.assertNotIn('_auth_user_id', c.session)

        # 2. เข้าสู่ระบบด้วย 68KM01 / 68KM01 แล้วเปลี่ยนรหัสผ่านครั้งแรกโดยใช้ old_password='68KM01'
        c_km = Client()
        c_km.post(reverse('composn:login'), {'username': '68KM01', 'password': '68KM01'})
        ident_html = c_km.get(reverse('composn:change_password')).content.decode('utf-8')
        self.assertIn('68DS01', ident_html)
        self.assertIn('68KM01', ident_html)
        c_km.post(reverse('composn:change_password'), {'action': 'confirm_identity'})
        # ใส่ old_password เป็นรหัสค่าย 1 ทั้งที่เข้าระบบด้วยรหัสค่าย 2 -> ต้องไม่ผ่าน
        bad_cp = c_km.post(reverse('composn:change_password'), {
            'old_password': '68DS01', 'new_password1': 'SecurePw99', 'new_password2': 'SecurePw99',
        })
        self.assertEqual(bad_cp.status_code, 200)
        m.refresh_from_db()
        self.assertTrue(m.is_first_login)
        # ใส่ old_password='68KM01' -> สำเร็จ
        ok_cp = c_km.post(reverse('composn:change_password'), {
            'old_password': '68KM01', 'new_password1': 'SecurePw99', 'new_password2': 'SecurePw99',
        })
        self.assertRedirects(ok_cp, reverse('composn:home'), fetch_redirect_response=False)
        m.refresh_from_db()
        self.assertFalse(m.is_first_login)

        # หลังเปลี่ยนรหัสผ่านแล้ว ใช้รหัสใหม่ได้ทั้ง 68DS01 และ 68KM01 ส่วนรหัสเดิมเข้าไม่ได้
        for uname in ('68DS01', '68KM01'):
            c = Client()
            r = c.post(reverse('composn:login'), {'username': uname, 'password': 'SecurePw99'})
            self.assertRedirects(r, reverse('composn:home'), fetch_redirect_response=False)
        for uname, old_pw in (('68DS01', '68DS01'), ('68KM01', '68KM01')):
            c = Client()
            c.post(reverse('composn:login'), {'username': uname, 'password': old_pw})
            self.assertNotIn('_auth_user_id', c.session)

        # 3. Admin กด Reset รหัสผ่านรายคน -> เคลียร์ session, กลับเป็น is_first_login=True, และจับคู่รหัสค่าย 1 / 2 อีกครั้ง
        ac = Client()
        ac.force_login(self.admin)
        detail_html = ac.get(reverse('composn:admin_user_detail', args=[m.pk])).content.decode('utf-8')
        self.assertIn('รหัสค่าย 1 / รหัสค่าย 2', detail_html)

        r_reset = ac.post(reverse('composn:admin_user_reset_password', args=[m.pk]), follow=True)
        self.assertIn('68KM01', r_reset.content.decode('utf-8'))
        m.refresh_from_db()
        self.assertTrue(m.is_first_login)
        self.assertEqual(m.current_session_key, '')

        for uname, pw in (('68DS01', '68DS01'), ('68KM01', '68KM01')):
            c = Client()
            r = c.post(reverse('composn:login'), {'username': uname, 'password': pw})
            self.assertRedirects(r, reverse('composn:change_password'), fetch_redirect_response=False)
        for bad_user, bad_pw in (('68DS01', '68KM01'), ('68KM01', '68DS01'), ('68DS01', 'SecurePw99'), ('68KM01', 'SecurePw99')):
            c = Client()
            c.post(reverse('composn:login'), {'username': bad_user, 'password': bad_pw})
            self.assertNotIn('_auth_user_id', c.session)

        # 4. Bulk Reset รหัสผ่าน -> ได้ผลแบบเดียวกัน
        m.set_password('AnotherPw77')
        m.is_first_login = False
        m.current_session_key = 'old-key'
        m.save()
        ac.post(reverse('composn:admin_users_bulk_action'), {
            'bulk_action': 'reset_password', 'user_ids': [m.pk],
        })
        m.refresh_from_db()
        self.assertTrue(m.is_first_login)
        self.assertEqual(m.current_session_key, '')
        c_b = Client()
        r_b = c_b.post(reverse('composn:login'), {'username': '68KM01', 'password': '68KM01'})
        self.assertRedirects(r_b, reverse('composn:change_password'), fetch_redirect_response=False)

        # 5. Admin ตั้งรหัสผ่านชั่วคราวเฉพาะ (force_change=True) -> ต้องใช้รหัสนั้นเท่านั้น ไม่ fallback เป็นรหัสค่าย
        ac.post(reverse('composn:admin_user_set_password', args=[m.pk]), {
            'new_password': 'TempPass88', 'new_password_confirm': 'TempPass88', 'force_change': 'on',
        })
        c_t = Client()
        self.assertRedirects(
            c_t.post(reverse('composn:login'), {'username': '68KM01', 'password': 'TempPass88'}),
            reverse('composn:change_password'), fetch_redirect_response=False,
        )
        for bad_user, bad_pw in (('68DS01', '68DS01'), ('68KM01', '68KM01')):
            c = Client()
            c.post(reverse('composn:login'), {'username': bad_user, 'password': bad_pw})
            self.assertNotIn('_auth_user_id', c.session)

        # 6. นักเรียนใหม่ (มีเฉพาะ exam_code ยังไม่มี camp1/camp2) -> Reset แล้วยังต้องตั้งรหัสผ่านผ่านแท็บนักเรียนใหม่
        from datetime import date
        ex_u = User.objects.create_user(
            'EX-9001', role=User.ROLE_MEMBER, exam_code='EX9001',
            birth_date=date(2010, 5, 15), parent_phone='0812345678',
            first_name='ใหม่', last_name='ทดสอบ', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        ex_u.set_password('MyPass1234')
        ex_u.save()
        ac.post(reverse('composn:admin_user_reset_password', args=[ex_u.pk]))
        ex_u.refresh_from_db()
        self.assertTrue(ex_u.is_first_login)
        self.assertFalse(ex_u.has_usable_password())
        c_ex = Client()
        r_ex = c_ex.post(reverse('composn:login'), {
            'login_mode': 'exam', 'exam_code': 'EX9001',
            'birth_date_text': '15/05/2553', 'parent_phone': '0812345678',
        })
        self.assertRedirects(r_ex, reverse('composn:change_password'), fetch_redirect_response=False)


class FullAuditRegressionTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()
        self.c2_staff = User.objects.create_user('c2_audit', role=User.ROLE_CAMP2_STAFF, is_first_login=False)
        self.stu = User.objects.create_user(
            '69DS50', role=User.ROLE_MEMBER, first_name='ออดิต', last_name='ทดสอบ',
            school_name='โรงเรียนทดสอบ', academic_year=2569, current_level='ม.4', is_first_login=False,
        )

    def test_all_users_reset_and_quick_actions_and_camp2_staff_links(self):
        ac = Client()
        ac.force_login(self.admin)

        # 1. กรอง role=camp2_staff แล้วกดลิงก์ "ล้าง" (?reset=1) -> ต้องไม่เด้งกลับไปค่าเดิม
        r1 = ac.get(reverse('composn:admin_all_users') + '?role=camp2_staff')
        self.assertEqual(r1.status_code, 200)
        html1 = r1.content.decode('utf-8')
        self.assertIn('?reset=1', html1)
        self.assertIn(reverse('composn:admin_user_reset_password', args=[self.c2_staff.pk]), html1)
        self.assertIn(reverse('composn:admin_user_toggle', args=[self.c2_staff.pk]), html1)
        self.assertIn('#D9722B', html1)

        r_reset = ac.get(reverse('composn:admin_all_users') + '?reset=1')
        self.assertEqual(r_reset.status_code, 200)
        self.assertIn('69DS50', r_reset.content.decode('utf-8'))

        # 2. เจ้าหน้าที่ค่าย 2 ดูรายละเอียดนักเรียน -> ปุ่มกลับชี้ไป camp2_manage (ไม่ติด 403)
        c2 = Client()
        c2.force_login(self.c2_staff)
        detail_html = c2.get(reverse('composn:admin_user_detail', args=[self.stu.pk])).content.decode('utf-8')
        self.assertIn(f'href="{reverse("food:camp2_manage")}"', detail_html)
        self.assertNotIn(f'href="{reverse("composn:admin_users")}"', detail_html)

        # 3. หน้าจัดการค่าย 2 เมื่อยังไม่ประกาศผล -> ซ่อนปุ่ม "ไปหน้าอนุมัติประกาศผล" สำหรับเจ้าหน้าที่ค่าย 2
        c2_mgr_html = c2.get(reverse('food:camp2_manage') + '?year=2569').content.decode('utf-8')
        self.assertNotIn('ไปหน้าอนุมัติประกาศผล', c2_mgr_html)
        adm_mgr_html = ac.get(reverse('food:camp2_manage') + '?year=2569').content.decode('utf-8')
        self.assertIn('ไปหน้าอนุมัติประกาศผล', adm_mgr_html)

    def test_camp2_rights_import_dashboard_and_trash_restore_after_camp1_approval(self):
        from composn.models import RightsRound, UseRecord
        from food.models import ScoreApproval

        ScoreApproval.objects.create(academic_year=2569, is_approved=True, approved_by=self.admin)
        RightsRound.objects.create(academic_year=2569, camp_level=1, is_open=False, opened_by=self.admin)
        RightsRound.objects.create(academic_year=2569, camp_level=2, is_open=False, opened_by=self.admin)

        ac = Client()
        ac.force_login(self.admin)

        # Dashboard ต้องปิดเฉพาะปุ่มเปิดรอบค่าย 1 แต่เปิดรอบค่าย 2 ได้
        dash_html = ac.get(reverse('composn:admin_dashboard') + '?year=2569').content.decode('utf-8')
        self.assertIn('name="round_id"', dash_html)
        c2_round = RightsRound.objects.get(academic_year=2569, camp_level=2)
        marker = f'<input type="hidden" name="round_id" value="{c2_round.pk}">'
        idx = dash_html.index(marker)
        snippet = dash_html[idx:idx + 350]
        self.assertNotIn('disabled', snippet)

        # Trash restore สำหรับ UseRecord ค่าย 2 ต้องกู้คืนได้แม้ค่าย 1 ประกาศผลแล้ว
        ur2 = UseRecord.objects.create(
            user=self.stu, academic_year=2569, camp_level=2,
            is_used=True, rights_code='68KM99',
        )
        ur2.delete(user=self.admin)
        ac.post(reverse('composn:admin_trash'), {'model': 'use_record', 'id': ur2.pk})
        self.assertTrue(UseRecord.objects.filter(pk=ur2.pk, is_deleted=False).exists())

    def test_hidden_menu_member_guards_and_camp1_popup_no_loop(self):
        from composn.models import SiteAnnouncement

        CertificateYearStatus.objects.create(academic_year=2569, is_published=True)
        ann = SiteAnnouncement.get_by_key(SiteAnnouncement.KEY_CAMP1_RULES)
        ann.is_active = True
        ann.content_html = '<p>ข้อกำหนดทดสอบ</p>'
        ann.save()

        # ตั้งรหัสผ่านครั้งแรก -> ต้องไม่ตั้ง show_camp1_rules_popup เพราะเมนูถูกซ่อนแล้ว
        self.stu.is_first_login = True
        self.stu.set_password('69DS50')
        self.stu.save()

        mc = Client()
        mc.post(reverse('composn:login'), {'username': '69DS50', 'password': '69DS50'})
        mc.post(reverse('composn:change_password'), {'action': 'confirm_identity'})
        mc.post(reverse('composn:change_password'), {
            'old_password': '69DS50', 'new_password1': 'NewStuPass99', 'new_password2': 'NewStuPass99',
        })
        self.assertNotIn('show_camp1_rules_popup', mc.session)

        # แม้มี flag ค้างอยู่ใน session -> popup ต้องไม่เด้ง และ ack ต้องเคลียร์สำเร็จโดยไม่ติด 403
        s = mc.session
        s['show_camp1_rules_popup'] = True
        s.save()
        ts_html = mc.get(reverse('composn:training_scores')).content.decode('utf-8')
        self.assertNotIn(reverse('food:member_training_schedule'), ts_html)
        self.assertNotIn('camp1RulesFirstLoginModal', ts_html)

        ack = mc.post(reverse('composn:member_camp1_rules_ack'))
        self.assertEqual(ack.status_code, 200)
        self.assertTrue(ack.json()['ok'])
        self.assertNotIn('show_camp1_rules_popup', mc.session)

    def test_survey_required_validation_and_signin_year_and_checkbox_off(self):
        from datetime import date
        from food.models import CampSurvey, CampSurveyAnswer, CampSurveyQuestion, TrainingDate

        # 1. แบบสอบถาม: ตอบบางข้อแต่เว้นข้อที่จำเป็น -> ต้องไม่บันทึก
        sv = CampSurvey.objects.create(academic_year=2569, title='แบบสอบถามทดสอบ', is_open=True)
        q1 = CampSurveyQuestion.objects.create(
            survey=sv, question_text='ข้อจำเป็น 1', question_type=CampSurveyQuestion.TYPE_TEXT,
            is_required=True, sort_order=1,
        )
        q2 = CampSurveyQuestion.objects.create(
            survey=sv, question_text='ข้อไม่จำเป็น 2', question_type=CampSurveyQuestion.TYPE_TEXT,
            is_required=False, sort_order=2,
        )
        mc = Client()
        mc.force_login(self.stu)
        mc.post(reverse('food:member_surveys'), {
            'survey_id': str(sv.pk), f'q_{q1.pk}': '', f'q_{q2.pk}': 'ตอบเฉพาะข้อไม่จำเป็น',
        })
        self.assertFalse(CampSurveyAnswer.objects.filter(survey=sv, user=self.stu).exists())

        # 2. signin_sheet: ส่ง td_id ของปีเก่าโดยไม่ส่ง year -> ต้องสลับไปใช้ปีของ td_id นั้นอัตโนมัติ
        td_old = TrainingDate.objects.create(
            academic_year=2568, date=date(2025, 10, 5), event_type=TrainingDate.TYPE_TRAINING,
        )
        ac = Client()
        ac.force_login(self.admin)
        sh_html = ac.get(reverse('food:signin_sheet') + f'?td_id={td_old.pk}').content.decode('utf-8')
        self.assertIn('value="2568" selected', sh_html)

        # 3. staff_attendance: ส่งวันที่ข้ามปี (ปี 2568) กับ year=2569 -> ต้องเพิกเฉยวันที่ปีเก่า
        TrainingDate.objects.create(
            academic_year=2569, date=date(2026, 10, 10), event_type=TrainingDate.TYPE_TRAINING,
        )
        att_html = ac.get(reverse('food:staff_attendance') + '?year=2569&date=2025-10-05').content.decode('utf-8')
        self.assertIn('value="2026-10-10" selected', att_html)

        # 4. exam_seating & copy_schedule_slots: ค่า hidden '0' ต้องทำให้ checkbox เป็น False จริง
        from food.models import TrainingScheduleSlot
        td_src = TrainingDate.objects.create(
            academic_year=2569, date=date(2026, 10, 11), event_type=TrainingDate.TYPE_TRAINING,
        )
        td_dst = TrainingDate.objects.create(
            academic_year=2569, date=date(2026, 10, 12), event_type=TrainingDate.TYPE_TRAINING,
        )
        TrainingScheduleSlot.objects.create(
            training_date=td_src, start_time='09:00', end_time='10:00',
            detail='รายละเอียดต้นฉบับ', room_or_note='ห้อง 101', custom_lecturers='อ.ทดสอบ',
        )
        ac.post(reverse('food:score_categories'), {
            'action': 'copy_schedule_slots', 'year': '2569', 'tab': 'dates',
            'source_td_id': str(td_src.pk), 'target_td_ids': [str(td_dst.pk)],
            'copy_mode': 'replace',
            'include_detail': ['0'],
            'include_lecturers': ['0'],
        })
        copied = td_dst.schedule_slots.first()
        self.assertIsNotNone(copied)
        self.assertEqual(copied.detail, 'รอระบุรายละเอียด')
        self.assertEqual(copied.custom_lecturers, '')


class AdminPasswordManagementAndResetNoticeTests(TestCase):
    def setUp(self):
        s = SystemSetting.get()
        s.current_academic_year = 2569
        s.save()
        self.admin = User.objects.filter(camp1_code='admin').first() or User.objects.create_superuser('admin', '1234')
        self.admin.set_password('AdminPass!99')
        self.admin.is_first_login = False
        self.admin.save()
        self.staff = User.objects.create_user('stf_pw', role=User.ROLE_STAFF, is_first_login=False)
        self.c2_staff = User.objects.create_user('c2_pw', role=User.ROLE_CAMP2_STAFF, is_first_login=False)
        self.stu = User.objects.create_user(
            '69DS71', role=User.ROLE_MEMBER, first_name='ตั้งรหัส', last_name='ทดสอบ',
            school_name='โรงเรียนทดสอบ', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        self.stu_c2 = User.objects.create_user(
            '68DS72', camp2_code='68KM72', role=User.ROLE_MEMBER, first_name='สองค่าย', last_name='ทดสอบ',
            school_name='โรงเรียนทดสอบ', academic_year=2568, current_level='ม.4', is_first_login=False,
        )

    def test_admin_can_set_password_for_all_roles_and_pages_show_controls(self):
        ac = Client()
        ac.force_login(self.admin)

        # ปุ่มตั้งรหัสผ่านใหม่แสดงครบทุกหน้าจัดการผู้ใช้ และ modal ถูก include แค่ครั้งเดียว (ไม่รั่วใน <title>/breadcrumb)
        expected_titles = {
            reverse('composn:admin_all_users'): '<title>ผู้ใช้ทั้งหมด</title>',
            reverse('composn:admin_admins'): '<title>ผู้ดูแลและเจ้าหน้าที่</title>',
        }
        for url in (
            reverse('composn:admin_users') + '?year=all',
            reverse('composn:admin_all_users'),
            reverse('composn:admin_admins'),
        ):
            html = ac.get(url).content.decode('utf-8')
            self.assertIn('openSetPasswordModal', html)
            self.assertIn('adminSetPasswordModal', html)
            self.assertEqual(html.count('id="adminSetPasswordModal"'), 1)
            if url in expected_titles:
                self.assertIn(expected_titles[url], html)

        # กรณีลบ: รหัสผ่านไม่ตรงกัน หรือสั้นกว่า 8 ตัวอักษรสำหรับเจ้าหน้าที่ -> ต้องไม่เปลี่ยนรหัสผ่าน
        self.staff.set_password('KeepStaffPw99')
        self.staff.save(update_fields=['password'])
        ac.post(reverse('composn:admin_user_set_password', args=[self.staff.pk]), {
            'new_password': 'NewStaffPw99', 'new_password_confirm': 'DifferentPw99',
            'force_change': '', 'next': reverse('composn:admin_all_users'),
        })
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password('KeepStaffPw99'))
        ac.post(reverse('composn:admin_user_set_password', args=[self.staff.pk]), {
            'new_password': 'short', 'new_password_confirm': 'short',
            'force_change': '', 'next': reverse('composn:admin_all_users'),
        })
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password('KeepStaffPw99'))

        # หน้า user_edit และ user_detail มีฟอร์มจัดการรหัสผ่าน + แจ้งรหัสเริ่มต้น
        for url_name in ('composn:admin_user_edit', 'composn:admin_user_detail'):
            html = ac.get(reverse(url_name, args=[self.stu_c2.pk])).content.decode('utf-8')
            self.assertIn('name="new_password"', html)
            self.assertIn('name="new_password_confirm"', html)
            self.assertIn('รหัสค่าย 1', html)
            self.assertIn('68KM72', html)

        # Admin แก้รหัสผ่านของทุกบทบาทได้และ redirect กลับตาม next
        back_url = reverse('composn:admin_all_users')
        for target, new_pw in (
            (self.staff, 'NewStaffPw99'),
            (self.c2_staff, 'NewCamp2Pw99'),
            (self.stu, 'StuPw99'),
            (self.admin, 'NewAdminPw99'),
        ):
            if target.pk != self.admin.pk:
                target.current_session_key = 'stale-session-key'
                target.save(update_fields=['current_session_key'])
            r = ac.post(reverse('composn:admin_user_set_password', args=[target.pk]), {
                'new_password': new_pw, 'new_password_confirm': new_pw,
                'force_change': '', 'next': back_url,
            })
            self.assertRedirects(r, back_url, fetch_redirect_response=False)
            target.refresh_from_db()
            self.assertTrue(target.check_password(new_pw))
            if target.pk != self.admin.pk:
                self.assertEqual(target.current_session_key, '')

        # หลัง Admin เปลี่ยนรหัสตัวเอง session ยังไม่หลุด
        self.assertEqual(ac.get(reverse('composn:admin_all_users')).status_code, 200)

    def test_reset_password_notices_show_default_passwords(self):
        from django.contrib.messages import get_messages

        ac = Client()
        ac.force_login(self.admin)

        # 1. Reset รายคน: แจ้งรหัสผ่านเริ่มต้นชัดเจนสำหรับทุกประเภทผู้ใช้
        r_stf = ac.post(reverse('composn:admin_user_reset_password', args=[self.staff.pk]), follow=True)
        msgs_stf = ' '.join(str(m) for m in get_messages(r_stf.wsgi_request))
        self.assertIn('รหัสผ่านชั่วคราว "', msgs_stf)

        r_s1 = ac.post(reverse('composn:admin_user_reset_password', args=[self.stu.pk]), follow=True)
        msgs_s1 = ' '.join(str(m) for m in get_messages(r_s1.wsgi_request))
        self.assertIn('69DS71', msgs_s1)

        r_s2 = ac.post(reverse('composn:admin_user_reset_password', args=[self.stu_c2.pk]), follow=True)
        msgs_s2 = ' '.join(str(m) for m in get_messages(r_s2.wsgi_request))
        self.assertIn('68DS72', msgs_s2)
        self.assertIn('68KM72', msgs_s2)

        ex_stu = User.objects.create_user(
            'EX-9077', role=User.ROLE_MEMBER, exam_code='EX9077',
            first_name='รหัสสอบ', last_name='ทดสอบ',
            school_name='โรงเรียนทดสอบ', academic_year=2569, current_level='ม.4', is_first_login=False,
        )
        r_ex = ac.post(reverse('composn:admin_user_reset_password', args=[ex_stu.pk]), follow=True)
        msgs_ex = ' '.join(str(m) for m in get_messages(r_ex.wsgi_request))
        self.assertIn('EX9077', msgs_ex)

        # 2. Bulk Reset <= 5 คน: แสดงรายละเอียดรหัสผ่านเริ่มต้นรายบุคคล
        r_bulk = ac.post(reverse('composn:admin_users_bulk_action'), {
            'bulk_action': 'reset_password', 'user_ids': [self.stu.pk, self.stu_c2.pk],
        }, follow=True)
        msgs_bulk = ' '.join(str(m) for m in get_messages(r_bulk.wsgi_request))
        self.assertIn('รหัสผ่านเริ่มต้น:', msgs_bulk)
        self.assertIn('69DS71', msgs_bulk)
        self.assertIn('68KM72', msgs_bulk)

    def test_status_dot_white_for_unchanged_password_and_red_for_suspended(self):
        suspended = User.objects.create_user(
            '69DS79', role=User.ROLE_MEMBER, first_name='ระงับ', last_name='ทดสอบ',
            school_name='โรงเรียนทดสอบ', academic_year=2569, current_level='ม.4',
            is_first_login=False, is_active=False,
        )
        ac = Client()
        ac.force_login(self.admin)

        url = reverse('composn:admin_users') + '?year=2569&rights_eligible=all'
        h_before = ac.get(url).content.decode('utf-8')
        # คำอธิบายสัญลักษณ์แยกวงกลมขาว (ยังไม่เปลี่ยนรหัส) กับวงกลมแดง (ระงับใช้งาน)
        self.assertIn('status-dot status-dot-white me-1"></span>ยังไม่เปลี่ยนรหัส', h_before)
        self.assertIn('status-dot status-dot-red me-1"></span>ระงับใช้งาน', h_before)
        # นักเรียนที่ถูกระงับแสดงจุดแดง
        self.assertIn('status-dot status-dot-red" title="ระงับการใช้งาน"', h_before)
        self.assertFalse(self.stu.is_first_login)

        # Reset รายคน -> ต้องบังคับเปลี่ยนรหัส (is_first_login=True) และแสดงวงกลมสีขาว
        ac.post(reverse('composn:admin_user_reset_password', args=[self.stu.pk]))
        self.stu.refresh_from_db()
        self.assertTrue(self.stu.is_first_login)
        h_after = ac.get(url).content.decode('utf-8')
        self.assertIn('status-dot status-dot-white" title="ยังไม่เปลี่ยนรหัสผ่าน"', h_after)
        self.assertNotIn('status-dot status-dot-red" title="ยังไม่เปลี่ยนรหัสผ่าน"', h_after)

        # Bulk Reset -> ต้องบังคับเปลี่ยนรหัสเช่นเดียวกัน
        self.stu.is_first_login = False
        self.stu.save(update_fields=['is_first_login'])
        ac.post(reverse('composn:admin_users_bulk_action'), {
            'bulk_action': 'reset_password', 'user_ids': [self.stu.pk],
        })
        self.stu.refresh_from_db()
        self.assertTrue(self.stu.is_first_login)
        self.assertTrue(suspended.pk)

    def test_reset_and_set_password_purge_active_session_and_unlock_lockout(self):
        # 1. Session ที่เปิดอยู่ต้องหลุดทันทีหลัง Admin Reset รหัสผ่าน
        sc_active = Client()
        self.stu.set_password('MyOldPw99!')
        self.stu.save(update_fields=['password'])
        rl = sc_active.post(reverse('composn:login'), {'username': '69DS71', 'password': 'MyOldPw99!'})
        self.assertRedirects(rl, reverse('composn:home'), fetch_redirect_response=False)
        self.assertEqual(sc_active.get(reverse('composn:profile')).status_code, 200)

        ac = Client()
        ac.force_login(self.admin)
        ac.post(reverse('composn:admin_user_reset_password', args=[self.stu.pk]))
        r_kicked = sc_active.get(reverse('composn:profile'))
        self.assertEqual(r_kicked.status_code, 302)
        self.assertIn('/login/', r_kicked['Location'])

        # 2. ถ้าบัญชีถูกล็อกชั่วคราว (429) หลังกรอกรหัสผิดเกินกำหนด Reset รหัสผ่านต้องปลดล็อกให้อัตโนมัติ
        bad_c = Client()
        for _ in range(6):
            bad_c.post(reverse('composn:login'), {'username': '69DS71', 'password': 'wrong'})
        r_locked = bad_c.post(reverse('composn:login'), {'username': '69DS71', 'password': '69DS71'})
        self.assertEqual(r_locked.status_code, 429)

        ac.post(reverse('composn:admin_user_reset_password', args=[self.stu.pk]))
        c_new = Client()
        r_ok = c_new.post(reverse('composn:login'), {'username': '69DS71', 'password': '69DS71'})
        self.assertRedirects(r_ok, reverse('composn:change_password'), fetch_redirect_response=False)
        # เข้าหน้าอื่นก่อนเปลี่ยนรหัสผ่านไม่ได้
        r_block = c_new.get(reverse('composn:profile'))
        self.assertRedirects(r_block, reverse('composn:change_password'), fetch_redirect_response=False)

        # 3. กรณี Admin ตั้งรหัสผ่านใหม่ (user_set_password) ต้องปลดล็อกและล้าง session เดิมทันทีเช่นกัน
        self.stu.is_first_login = False
        self.stu.save(update_fields=['is_first_login'])
        c_live = Client()
        c_live.post(reverse('composn:login'), {'username': '69DS71', 'password': '69DS71'})
        bad_c2 = Client()
        for _ in range(6):
            bad_c2.post(reverse('composn:login'), {'username': '69DS71', 'password': 'wrong'})
        ac.post(reverse('composn:admin_user_set_password', args=[self.stu.pk]), {
            'new_password': 'AdminSetPw88', 'new_password_confirm': 'AdminSetPw88', 'force_change': 'on',
        })
        self.assertEqual(c_live.get(reverse('composn:profile')).status_code, 302)
        c_after = Client()
        r_after = c_after.post(reverse('composn:login'), {'username': '69DS71', 'password': 'AdminSetPw88'})
        self.assertRedirects(r_after, reverse('composn:change_password'), fetch_redirect_response=False)

    def test_current_year_camp2_rights_used_filter_without_camp1_approval(self):
        from composn.models import UseRecord

        # ปี 2569 ยังไม่มีการอนุมัติประกาศผลค่าย 1 แต่มีนักเรียนรุ่น 2568 กดใช้สิทธิ์ค่าย 2 ในปี 2569
        UseRecord.objects.create(
            user=self.stu_c2, academic_year=2569, camp_level=2, is_used=True, rights_code='68KM72',
        )
        ac = Client()
        ac.force_login(self.admin)
        r = ac.get(reverse('composn:admin_users') + '?year=2569&camp=2&rights_used=used&tab=rights')
        html = r.content.decode('utf-8')
        self.assertIn('68KM72', html)
        self.assertEqual(r.context['rights_count'], 1)
