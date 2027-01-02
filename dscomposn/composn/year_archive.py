"""
คลังข้อมูลรายปีการศึกษา (Year Archive) — สำรอง/กู้คืนข้อมูลทั้งหมดของ "ปีการศึกษาหนึ่งปี"

ไฟล์ .zip ที่ได้ประกอบด้วย
  - manifest.json : รูปแบบไฟล์ ปีการศึกษา เวลาที่สร้าง และสรุปจำนวนข้อมูล
  - data.json     : ข้อมูลของปีนั้นทั้งหมด (ข้อมูลส่วนตัวนักเรียน เวลาเรียน คะแนน ผลคัดเลือก
                    เกียรติบัตร ที่นั่งสอบ อาหาร แบบสอบถาม กิจกรรม ฯลฯ) ในรูป Django serializer JSON
                    รวม "ข้อมูลที่ถูกอ้างอิง" (เช่น ผู้ใช้ ห้องสอบ) ให้ครบตามความสัมพันธ์ (FK closure)
  - media/...     : ไฟล์แนบ (เช่น รูปถ่าย) ที่ข้อมูลเหล่านั้นอ้างอิงอยู่

การกู้คืนคือ "upsert ตาม primary key" ภายใน transaction เดียว (ผิดพลาด = ย้อนกลับทั้งหมด)
ไม่ลบข้อมูลอื่นที่ไม่อยู่ในไฟล์ และไม่เขียนทับบัญชี Admin/Staff ที่มีอยู่แล้วในระบบ
"""
import datetime as dt
import json
import logging
import shutil
import tempfile
import threading
import zipfile
from collections import OrderedDict
from pathlib import Path

from django.conf import settings
from django.core import serializers
from django.core.cache import cache
from django.db import DatabaseError, connection, connections, transaction
from django.db.models import FileField
from django.utils import timezone

from .system_backup import (MAX_BACKUP_UPLOAD_BYTES, MAX_ZIP_ENTRIES, MAX_ZIP_UNCOMPRESSED_BYTES,
                            SQLITE_HEADER_MAGIC, SystemBackupError, _RESTORE_LOCK,
                            create_full_backup, is_sqlite_backup_supported)

logger = logging.getLogger(__name__)

ARCHIVE_FORMAT = 'dscomposn-year-archive'
ARCHIVE_VERSION = 1
LEGACY_YEARS = (2566, 2567, 2568)
STALE_AFTER_MINUTES = 15

# แถวที่ใช้เป็นจุดตั้งต้น (seed) ของแต่ละปี: (app_label.Model, lookup)
SEEDS = [
    ('composn.User', {'academic_year': '{y}'}),
    ('composn.RightsRound', {'academic_year': '{y}'}),
    ('composn.UseRecord', {'academic_year': '{y}'}),
    ('composn.ArchiveRecord', {'academic_year': '{y}'}),
    ('composn.LevelChangeRequest', {'academic_year': '{y}'}),
    ('food.Attendance', {'academic_year': '{y}'}),
    ('food.AcademicYearConfig', {'academic_year': '{y}'}),
    ('food.TrainingDate', {'academic_year': '{y}'}),
    ('food.TrainingScheduleSlot', {'training_date__academic_year': '{y}'}),
    ('food.ScoreCategory', {'academic_year': '{y}'}),
    ('food.Score', {'category__academic_year': '{y}'}),
    ('food.ScoreApproval', {'academic_year': '{y}'}),
    ('food.QualificationResult', {'academic_year': '{y}'}),
    ('food.Camp2Workflow', {'academic_year': '{y}'}),
    ('food.Camp2Candidate', {'academic_year': '{y}'}),
    ('food.FoodOrder', {'academic_year': '{y}'}),
    ('food.FoodMenu', {'food_order__academic_year': '{y}'}),
    ('food.FoodSelection', {'food_order__academic_year': '{y}'}),
    ('food.CampSurvey', {'academic_year': '{y}'}),
    ('food.CampSurveyQuestion', {'survey__academic_year': '{y}'}),
    ('food.CampSurveyAnswer', {'survey__academic_year': '{y}'}),
    ('food.CertificateYearStatus', {'academic_year': '{y}'}),
    ('food.CertificateRecipient', {'academic_year': '{y}'}),
    ('food.CertificateRecord', {'academic_year': '{y}'}),
    ('food.ExamSeatingPlan', {'academic_year': '{y}'}),
    ('food.ExamSeatingPlanRoom', {'plan__academic_year': '{y}'}),
    ('food.ExamRoomProctor', {'plan_room__plan__academic_year': '{y}'}),
    ('food.ExamSeatAssignment', {'plan__academic_year': '{y}'}),
    ('activities.ActivityGroupSession', {'academic_year': '{y}'}),
    ('activities.ActivityGroup', {'session__academic_year': '{y}'}),
    ('activities.ActivityGroupMember', {'session__academic_year': '{y}'}),
    ('activities.MasterLogicGame', {'academic_year': '{y}'}),
    ('activities.MasterLogicBoard', {'game__academic_year': '{y}'}),
    ('activities.MasterLogicGuess', {'board__game__academic_year': '{y}'}),
    ('activities.PositionXGame', {'academic_year': '{y}'}),
    ('activities.PositionXTable', {'game__academic_year': '{y}'}),
    ('activities.PositionXPlayer', {'table__game__academic_year': '{y}'}),
    ('activities.TrophyLineGame', {'academic_year': '{y}'}),
    ('activities.TrophyLineTable', {'game__academic_year': '{y}'}),
    ('activities.TrophyLineSubmission', {'table__game__academic_year': '{y}'}),
    ('activities.FruitBasketGame', {'academic_year': '{y}'}),
    ('activities.FruitBasketTable', {'game__academic_year': '{y}'}),
    ('activities.FruitBasketParticipant', {'table__game__academic_year': '{y}'}),
    ('activities.FruitBasketPlay', {'table__game__academic_year': '{y}'}),
    ('activities.FruitBasketTeamVote', {'table__game__academic_year': '{y}'}),
    ('activities.FruitBasketTeamMessage', {'table__game__academic_year': '{y}'}),
    ('activities.CustomGameSession', {'academic_year': '{y}'}),
    ('activities.CustomGameSubmission', {'session__academic_year': '{y}'}),
    ('activities.CustomGameMessage', {'session__academic_year': '{y}'}),
    ('activities.CustomGameAction', {'session__academic_year': '{y}'}),
    ('activities.CustomGameScore', {'session__academic_year': '{y}'}),
]

# ข้อมูลอ้างอิง/ตั้งค่าร่วมที่ไม่มีฟิลด์ academic_year แต่ต้องมีครบเพื่อกู้คืนได้เหมือนเดิม
GLOBAL_CONFIG_MODELS = (
    'composn.SiteAnnouncement',
    'food.CertificateSetting',
    'food.AbsenceReason',
    'food.WarningColor',
    'food.ExamRoom',
    'food.ExamSeat',
    'activities.ActivityGameApp',
)

# หัวข้อสรุปในหน้าจอ: label -> ชื่อไทย
SUMMARY_LABELS = OrderedDict([
    ('composn.User', 'ผู้ใช้/นักเรียน'),
    ('composn.UseRecord', 'การใช้สิทธิ์'),
    ('composn.ArchiveRecord', 'ประวัติใช้สิทธิ์ถาวร'),
    ('food.Attendance', 'เวลาเรียน'),
    ('food.Score', 'คะแนน'),
    ('food.QualificationResult', 'ผลคัดเลือก'),
    ('food.CertificateRecord', 'เกียรติบัตร'),
    ('food.ExamSeatAssignment', 'ที่นั่งสอบ'),
    ('food.FoodSelection', 'รายการอาหาร'),
    ('food.CampSurveyAnswer', 'คำตอบแบบสอบถาม'),
])

# ไม่นำเข้าตอนกู้คืนไม่ว่าไฟล์จะมีอะไรอยู่ (กันเขียนทับค่าระบบ/สิทธิ์)
RESTORE_BLOCKED_LABELS = {
    'auth.permission', 'auth.group', 'contenttypes.contenttype', 'sessions.session', 'admin.logentry',
    'composn.auditlog', 'composn.systemsetting', 'composn.yeararchive', 'composn.drivebackupsetting',
}

_JOB_LOCK = threading.Lock()


# ------------------------------------------------------------------ paths
def get_archive_dir(archive_dir=None):
    base = Path(archive_dir) if archive_dir is not None else Path(settings.BACKUP_DIR) / 'year_archives'
    base.mkdir(parents=True, exist_ok=True)
    return base


def safe_archive_path(name, archive_dir=None):
    if not name:
        return None
    adir = get_archive_dir(archive_dir).resolve()
    p = (adir / name).resolve()
    if p.parent != adir or p.suffix.lower() != '.zip' or not p.is_file():
        return None
    return p


def _model_manager(model):
    return getattr(model, 'all_objects', None) or model._base_manager


def _get_model(label):
    from django.apps import apps
    return apps.get_model(label)


# ------------------------------------------------------------------ collect
def collect_year_objects(year):
    """รวบรวมออบเจ็กต์ทั้งหมดของปีการศึกษา + ข้อมูลอ้างอิงร่วม + ออบเจ็กต์ที่ถูกอ้างอิงผ่าน FK/M2M (closure)"""
    from django.db.models import Q
    from .models import User
    from .roster import current_cohort_q

    year = int(year)
    bag = OrderedDict()   # (label_lower, pk) -> obj
    queue = []
    school_req_model = _get_model('composn.SchoolChangeRequest')
    seen_school_req_users = set()

    def add(obj):
        key = (obj._meta.label_lower, obj.pk)
        if key in bag:
            return
        bag[key] = obj
        queue.append(obj)

    for label, lookup in SEEDS:
        model = _get_model(label)
        if label == 'composn.User':
            # รวมนักเรียนที่ academic_year=None แต่รหัสค่าย 1 ขึ้นต้นด้วยปีการศึกษานั้น (เช่น 68DS..)
            qs = _model_manager(model).filter(
                Q(academic_year=year) | (Q(role=User.ROLE_MEMBER) & current_cohort_q(year))
            )
        else:
            flt = {k: (year if v == '{y}' else v) for k, v in lookup.items()}
            qs = _model_manager(model).filter(**flt)
        for obj in qs.iterator():
            add(obj)

    # รวมข้อมูลตั้งค่า/อ้างอิงร่วม (เช่น พื้นหลังเกียรติบัตร ประกาศ เหตุผลขาด สีเตือน ห้อง/ที่นั่งสอบ เกม)
    for label in GLOBAL_CONFIG_MODELS:
        model = _get_model(label)
        for obj in _model_manager(model).all().iterator():
            add(obj)

    while queue:
        obj = queue.pop()
        obj_label = obj._meta.label_lower

        # รวมคำขอเปลี่ยนชื่อโรงเรียนของผู้ใช้ที่อยู่ในชุดข้อมูลปีนี้ (ไม่มีฟิลด์ academic_year)
        if obj_label == 'composn.user' and obj.pk not in seen_school_req_users:
            seen_school_req_users.add(obj.pk)
            for req in _model_manager(school_req_model).filter(user_id=obj.pk).iterator():
                add(req)

        for f in obj._meta.concrete_fields:
            if not (f.is_relation and f.many_to_one):
                continue
            raw = getattr(obj, f.attname, None)
            if raw is None:
                continue
            rel_model = f.related_model
            if rel_model._meta.label_lower in RESTORE_BLOCKED_LABELS:
                continue
            if (rel_model._meta.label_lower, raw) in bag:
                continue
            target = _model_manager(rel_model).filter(pk=raw).first()
            if target is not None:
                add(target)

        # รวมความสัมพันธ์ ManyToMany ที่ไม่ถูกบล็อก (เช่น TrainingScheduleSlot.lecturers -> CertificateRecipient)
        if obj_label != 'composn.user':
            for m2m in obj._meta.many_to_many:
                rel_model = m2m.related_model
                if rel_model._meta.label_lower in RESTORE_BLOCKED_LABELS:
                    continue
                for target in getattr(obj, m2m.name).all().iterator():
                    add(target)
    return list(bag.values())


def _collect_media_files(objects, media_root):
    media_root = Path(media_root)
    seen = OrderedDict()
    for obj in objects:
        for f in obj._meta.concrete_fields:
            if not isinstance(f, FileField):
                continue
            value = getattr(obj, f.name, None)
            name = getattr(value, 'name', '') if value else ''
            if not name:
                continue
            p = (media_root / name)
            try:
                if p.is_file() and p.resolve().is_relative_to(media_root.resolve()):
                    seen[name.replace('\\', '/')] = p
            except OSError:
                continue
    return seen


def summarize_objects(objects):
    counts = OrderedDict()
    for obj in objects:
        counts[obj._meta.label] = counts.get(obj._meta.label, 0) + 1
    return counts


# ------------------------------------------------------------------ build
def build_year_archive(year, archive_dir=None, media_root=None, now=None):
    """สร้างไฟล์ .zip ของปีการศึกษา คืน (Path, counts_dict)"""
    year = int(year)
    media_root = Path(media_root) if media_root is not None else Path(settings.MEDIA_ROOT)
    adir = get_archive_dir(archive_dir)
    now = now or timezone.localtime()
    stamp = now.strftime('%Y%m%d_%H%M%S')
    final_path = adir / f'dscomposn_year_{year}_{stamp}.zip'
    idx = 1
    while final_path.exists():
        final_path = adir / f'dscomposn_year_{year}_{stamp}_{idx}.zip'
        idx += 1
    tmp_zip = adir / f'.{final_path.name}.tmp'

    try:
        objects = collect_year_objects(year)
        counts = summarize_objects(objects)
        data_text = serializers.serialize('json', objects, use_natural_foreign_keys=False,
                                          use_natural_primary_keys=False)
        media_files = _collect_media_files(objects, media_root)
        manifest = {
            'format': ARCHIVE_FORMAT,
            'format_version': ARCHIVE_VERSION,
            'app': 'dscomposn',
            'academic_year': year,
            'created_at': now.isoformat(),
            'object_count': len(objects),
            'media_count': len(media_files),
            'counts': counts,
            'summary': {SUMMARY_LABELS[k]: counts.get(k, 0) for k in SUMMARY_LABELS},
        }
        with zipfile.ZipFile(tmp_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'))
            zf.writestr('data.json', data_text.encode('utf-8'))
            for rel, path in media_files.items():
                zf.write(path, arcname=f'media/{rel}')
        tmp_zip.replace(final_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise
    return final_path, manifest


# ------------------------------------------------------------------ restore
def read_archive_manifest(source_path):
    try:
        with zipfile.ZipFile(source_path, 'r') as zf:
            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise SystemBackupError(f'ไม่ใช่ไฟล์สำรองรายปีที่ถูกต้อง: {exc}') from exc
    if manifest.get('format') != ARCHIVE_FORMAT:
        raise SystemBackupError('ไฟล์นี้ไม่ใช่ไฟล์สำรองข้อมูลรายปีของระบบ (ใช้ได้เฉพาะไฟล์จากหน้า "คลังข้อมูลรายปี")')
    if int(manifest.get('format_version', 0)) > ARCHIVE_VERSION:
        raise SystemBackupError('ไฟล์สำรองสร้างจากระบบรุ่นที่ใหม่กว่า ไม่สามารถกู้คืนได้')
    return manifest


def _validate_zip_entries(zf):
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise SystemBackupError('ไฟล์สำรองมีจำนวนไฟล์ภายในมากเกินกำหนด')
    total = 0
    for info in infos:
        total += max(0, info.file_size)
        if total > MAX_ZIP_UNCOMPRESSED_BYTES:
            raise SystemBackupError('ขนาดข้อมูลหลังแตกไฟล์เกินกำหนด (สูงสุด 500 MB)')
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise SystemBackupError('ไม่อนุญาตให้มี symlink ภายในไฟล์สำรอง')
        norm = info.filename.replace('\\', '/')
        if norm.startswith('/') or ':' in norm or '..' in norm.split('/'):
            raise SystemBackupError(f'พบเส้นทางไฟล์ที่ไม่ปลอดภัยในไฟล์สำรอง: {info.filename}')


def classify_backup_upload(source_path_or_uploaded):
    """จำแนกชนิดไฟล์สำรองที่อัปโหลด: 'full_db', 'year_archive' หรือ 'unknown'"""
    try:
        if hasattr(source_path_or_uploaded, 'seek') and hasattr(source_path_or_uploaded, 'read'):
            pos = source_path_or_uploaded.tell() if hasattr(source_path_or_uploaded, 'tell') else 0
            source_path_or_uploaded.seek(0)
            header = source_path_or_uploaded.read(16)
            if header == SQLITE_HEADER_MAGIC:
                return 'full_db'
            source_path_or_uploaded.seek(0)
            try:
                with zipfile.ZipFile(source_path_or_uploaded, 'r') as zf:
                    names = {n.replace('\\', '/') for n in zf.namelist()}
                    if 'db.sqlite3' in names:
                        return 'full_db'
                    if 'manifest.json' in names:
                        manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                        if manifest.get('format') == ARCHIVE_FORMAT:
                            return 'year_archive'
            except (zipfile.BadZipFile, KeyError, ValueError, OSError):
                return 'unknown'
            finally:
                try:
                    source_path_or_uploaded.seek(pos)
                except Exception:
                    pass
            return 'unknown'

        path = Path(source_path_or_uploaded)
        if not path.is_file():
            return 'unknown'
        with open(path, 'rb') as f:
            if f.read(16) == SQLITE_HEADER_MAGIC:
                return 'full_db'
        with zipfile.ZipFile(path, 'r') as zf:
            names = {n.replace('\\', '/') for n in zf.namelist()}
            if 'db.sqlite3' in names:
                return 'full_db'
            if 'manifest.json' in names:
                manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                if manifest.get('format') == ARCHIVE_FORMAT:
                    return 'year_archive'
    except (zipfile.BadZipFile, KeyError, ValueError, OSError):
        return 'unknown'
    return 'unknown'


def _load_and_stage_archive(source_path_or_uploaded, tmp_root, idx, expected_year=None):
    """ตรวจสอบและแตกไฟล์สำรองรายปี 1 ไฟล์ลงใน tmp_root ก่อนกู้คืน"""
    if hasattr(source_path_or_uploaded, 'chunks'):
        display_name = getattr(source_path_or_uploaded, 'name', f'upload_{idx}.zip')
        size = getattr(source_path_or_uploaded, 'size', 0) or 0
        if size <= 0:
            raise SystemBackupError(f'ไฟล์ที่อัปโหลดว่างเปล่า: {display_name}')
        if size > MAX_BACKUP_UPLOAD_BYTES:
            raise SystemBackupError(f'ไฟล์ {display_name} มีขนาดใหญ่เกินกำหนด (สูงสุด 200 MB)')
        source = tmp_root / f'upload_{idx}.zip'
        if hasattr(source_path_or_uploaded, 'seek'):
            try:
                source_path_or_uploaded.seek(0)
            except Exception:
                pass
        with open(source, 'wb') as out:
            for chunk in source_path_or_uploaded.chunks():
                out.write(chunk)
    else:
        source = Path(source_path_or_uploaded)
        display_name = source.name
        if not source.is_file():
            raise SystemBackupError(f'ไม่พบไฟล์สำรองที่ต้องการกู้คืน: {display_name}')

    manifest = read_archive_manifest(source)
    year = int(manifest.get('academic_year') or 0)
    if expected_year is not None and year != int(expected_year):
        raise SystemBackupError(f'ไฟล์ {display_name} เป็นของปีการศึกษา {year} ไม่ตรงกับปีที่เลือก ({expected_year})')

    staging_media = tmp_root / f'media_{idx}'
    try:
        with zipfile.ZipFile(source, 'r') as zf:
            _validate_zip_entries(zf)
            data_text = zf.read('data.json').decode('utf-8')
            media_entries = [i for i in zf.infolist()
                             if i.filename.replace('\\', '/').startswith('media/') and not i.is_dir()]
            for info in media_entries:
                rel = info.filename.replace('\\', '/')[len('media/'):]
                if not rel:
                    continue
                target = (staging_media / rel).resolve()
                if not target.is_relative_to(staging_media.resolve()):
                    raise SystemBackupError(f'พบเส้นทางไฟล์ media ที่ไม่ปลอดภัย: {info.filename}')
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, 'r') as src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
    except SystemBackupError:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
        raise SystemBackupError(f'ไม่สามารถอ่านไฟล์สำรอง {display_name} ได้: {exc}') from exc

    return {
        'year': year,
        'idx': idx,
        'name': display_name,
        'manifest': manifest,
        'data_text': data_text,
        'staging_media': staging_media,
    }


def restore_multiple_year_archives(sources, media_root=None, backup_dir=None,
                                   expected_years=None, make_safety_backup=True):
    """กู้คืนข้อมูลจากไฟล์สำรองรายปี (.zip) 1 ไฟล์ขึ้นไปพร้อมกัน (เรียงจากปีเก่า -> ใหม่ ภายใน transaction เดียว)"""
    from .models import MAX_ACADEMIC_YEAR, MIN_ACADEMIC_YEAR, SystemSetting, User

    sources = list(sources or [])
    if not sources:
        raise SystemBackupError('กรุณาเลือกไฟล์สำรองอย่างน้อย 1 ไฟล์')
    if expected_years is not None and len(expected_years) != len(sources):
        raise SystemBackupError('จำนวนปีการศึกษาที่ระบุไม่ตรงกับจำนวนไฟล์')

    media_root = Path(media_root) if media_root is not None else Path(settings.MEDIA_ROOT)
    with _RESTORE_LOCK, tempfile.TemporaryDirectory() as tmpdir:
        tmp_root = Path(tmpdir)
        staged = []
        for idx, src in enumerate(sources):
            exp_y = expected_years[idx] if expected_years is not None else None
            staged.append(_load_and_stage_archive(src, tmp_root, idx, expected_year=exp_y))

        # เรียงลำดับจากปีเก่า -> ปีใหม่ เพื่อให้ข้อมูลล่าสุดของผู้ใช้ (เช่น camp2_code, โรงเรียน, year_plus) ชนะ
        staged.sort(key=lambda item: (item['year'], item['idx']))

        safety_name = ''
        if make_safety_backup and is_sqlite_backup_supported():
            safety_name = create_full_backup(prefix='pre_year_restore', backup_dir=backup_dir).name

        restored = OrderedDict()
        skipped_staff = 0
        touched_tables = set()
        pending_m2m = OrderedDict()   # (label_lower, pk, field_name) -> (obj, field_name, pks)
        try:
            with transaction.atomic():
                with connection.constraint_checks_disabled():
                    for item in staged:
                        for d in serializers.deserialize('json', item['data_text'], ignorenonexistent=True):
                            obj = d.object
                            label = obj._meta.label_lower
                            if label in RESTORE_BLOCKED_LABELS:
                                continue
                            if label == 'composn.user' and User.objects.filter(pk=obj.pk).exclude(
                                    role=User.ROLE_MEMBER).exists():
                                skipped_staff += 1      # ไม่เขียนทับบัญชี Admin/Staff ที่ใช้งานอยู่
                                continue
                            raw_m2m = dict(d.m2m_data or {})
                            d.m2m_data = {}
                            d.save()
                            if label != 'composn.user' and raw_m2m:
                                m2m_fields = {f.name: f for f in obj._meta.many_to_many}
                                for field_name, pks in raw_m2m.items():
                                    m2m_f = m2m_fields.get(field_name)
                                    if not m2m_f:
                                        continue
                                    if m2m_f.related_model._meta.label_lower in RESTORE_BLOCKED_LABELS:
                                        continue
                                    pending_m2m[(label, obj.pk, field_name)] = (obj, field_name, list(pks or []))
                            restored[obj._meta.label] = restored.get(obj._meta.label, 0) + 1
                            touched_tables.add(obj._meta.db_table)
                    # ตั้งค่าความสัมพันธ์ M2M หลังบันทึกออบเจ็กต์ทั้งหมดแล้ว (เช่น TrainingScheduleSlot.lecturers)
                    for obj, field_name, pks in pending_m2m.values():
                        getattr(obj, field_name).set(pks)
                connection.check_constraints(table_names=list(touched_tables))
        except SystemBackupError:
            raise
        except (DatabaseError, serializers.base.DeserializationError, ValueError) as exc:
            raise SystemBackupError(f'กู้คืนข้อมูลไม่สำเร็จ (ยกเลิกการเปลี่ยนแปลงทั้งหมดแล้ว): {exc}') from exc

        # เพิ่มปีการศึกษาที่กู้คืนเข้า SystemSetting เพื่อให้เลือกดูใน dropdown ได้ทันที
        sorted_years = sorted({item['year'] for item in staged if item['year'] > 0})
        try:
            setting = SystemSetting.get()
            changed = False
            for y in sorted_years:
                if MIN_ACADEMIC_YEAR <= y <= MAX_ACADEMIC_YEAR:
                    added, _ = setting.add_academic_year(y)
                    if added:
                        changed = True
            if changed:
                setting.save(update_fields=['academic_years'])
        except Exception:
            logger.exception('failed to register restored academic years in SystemSetting')

        media_restored = 0
        copied_rel = set()
        for item in staged:
            staging_media = item['staging_media']
            if staging_media.is_dir():
                media_root.mkdir(parents=True, exist_ok=True)
                for media_item in staging_media.rglob('*'):
                    if media_item.is_file():
                        rel = media_item.relative_to(staging_media)
                        dest = media_root / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(media_item, dest)
                        copied_rel.add(rel.as_posix())
        media_restored = len(copied_rel)
        cache.clear()
        return {
            'academic_years': sorted_years,
            'academic_year': sorted_years[-1] if sorted_years else 0,
            'files_count': len(staged),
            'objects_restored': sum(restored.values()),
            'counts': restored,
            'skipped_staff_accounts': skipped_staff,
            'media_restored': media_restored,
            'safety_backup': safety_name,
        }


def restore_year_archive(source_path_or_uploaded, media_root=None, backup_dir=None,
                         expected_year=None, make_safety_backup=True):
    """กู้คืนข้อมูลรายปีจากไฟล์ .zip (upsert ตาม pk ภายใน transaction เดียว)"""
    return restore_multiple_year_archives(
        [source_path_or_uploaded],
        media_root=media_root,
        backup_dir=backup_dir,
        expected_years=[expected_year] if expected_year is not None else None,
        make_safety_backup=make_safety_backup,
    )


# ------------------------------------------------------------------ jobs
def _current_academic_year():
    from .models import SystemSetting
    try:
        return int(SystemSetting.get().current_academic_year)
    except Exception:
        return max(LEGACY_YEARS)


def _archive_has_data(arch):
    return sum((arch.counts or {}).values()) > 0


def _years_for_listing():
    from .context_processors import get_academic_year_choices
    from .models import User, YearArchive
    cur = _current_academic_year()
    years = set(LEGACY_YEARS)
    years.add(cur)
    try:
        for y in get_academic_year_choices(cur):
            y = int(y)
            if y <= cur or User.objects.filter(academic_year=y).exists():
                years.add(y)
    except Exception:
        pass
    for arch in YearArchive.objects.all():
        if arch.academic_year <= cur or arch.is_active or _archive_has_data(arch):
            years.add(arch.academic_year)
    return sorted(years, reverse=True)


def cleanup_empty_future_archives():
    """ลบแถว/ไฟล์สำรองของปีอนาคต (> ปีปัจจุบัน) ที่ไม่มีข้อมูลใดๆ อยู่"""
    from .models import YearArchive
    cur = _current_academic_year()
    adir = get_archive_dir()
    removed = 0
    for arch in list(YearArchive.objects.filter(academic_year__gt=cur)):
        if arch.is_active or _archive_has_data(arch):
            continue
        if arch.file_name:
            (adir / arch.file_name).unlink(missing_ok=True)
        arch.delete()
        removed += 1
    return removed


def mark_stale_jobs():
    from .models import YearArchive
    limit = timezone.now() - dt.timedelta(minutes=STALE_AFTER_MINUTES)
    YearArchive.objects.filter(status__in=YearArchive.ACTIVE_STATUSES, updated_at__lt=limit).update(
        status=YearArchive.STATUS_FAILED,
        message='งานค้างเกินเวลา (อาจเกิดจากระบบรีสตาร์ท) กรุณากดสร้างไฟล์ใหม่อีกครั้ง',
    )


def _process_year(year):
    from . import drive_upload
    from .models import DriveBackupSetting, YearArchive

    arch = YearArchive.objects.get(academic_year=year)
    old_file = arch.file_name
    arch.status = YearArchive.STATUS_BUILDING
    arch.message = ''
    arch.save(update_fields=['status', 'message', 'updated_at'])
    try:
        path, manifest = build_year_archive(year)
    except Exception as exc:  # noqa: BLE001
        logger.exception('build year archive failed: %s', year)
        arch.status = YearArchive.STATUS_FAILED
        arch.message = f'สร้างไฟล์ไม่สำเร็จ: {exc}'
        arch.save(update_fields=['status', 'message', 'updated_at'])
        return
    if old_file and old_file != path.name:
        (get_archive_dir() / old_file).unlink(missing_ok=True)
    arch.file_name = path.name
    arch.size_bytes = path.stat().st_size
    arch.counts_json = json.dumps(manifest['summary'], ensure_ascii=False)
    arch.built_at = timezone.now()
    arch.status = YearArchive.STATUS_READY
    arch.message = 'สร้างไฟล์สำเร็จ'
    arch.save()

    drive = DriveBackupSetting.get()
    if not drive.is_configured:
        arch.message = 'สร้างไฟล์สำเร็จ — ยังไม่ได้ระบุลิงก์ Google Drive'
        arch.save(update_fields=['message', 'updated_at'])
        return
    ok, _email, err = drive_upload.credentials_status()
    if not ok:
        arch.message = f'สร้างไฟล์สำเร็จ แต่ยังอัปโหลดขึ้น Drive อัตโนมัติไม่ได้: {err}'
        arch.save(update_fields=['message', 'updated_at'])
        return
    arch.status = YearArchive.STATUS_UPLOADING
    arch.message = 'กำลังอัปโหลดขึ้น Google Drive'
    arch.save(update_fields=['status', 'message', 'updated_at'])
    try:
        res = drive_upload.upload_file(path, path.name, drive.folder_id, existing_file_id=arch.drive_file_id)
    except drive_upload.DriveUploadError as exc:
        arch.status = YearArchive.STATUS_FAILED
        arch.message = f'สร้างไฟล์แล้ว แต่อัปโหลดขึ้น Drive ไม่สำเร็จ: {exc}'
        arch.save(update_fields=['status', 'message', 'updated_at'])
        return
    arch.drive_file_id = res.get('id', '')
    arch.drive_url = res.get('webViewLink', '') or f'https://drive.google.com/file/d/{arch.drive_file_id}/view'
    arch.uploaded_at = timezone.now()
    arch.status = YearArchive.STATUS_UPLOADED
    arch.message = 'อัปโหลดขึ้น Google Drive สำเร็จ'
    arch.save()


def _run_many(years):
    with _JOB_LOCK:
        try:
            for y in years:
                try:
                    _process_year(y)
                except Exception:  # noqa: BLE001
                    logger.exception('year archive job crashed: %s', y)
        finally:
            connections.close_all()


def queue_years(years, user=None, run_async=True):
    """จัดคิวสร้าง/อัปโหลดไฟล์สำรองรายปี คืนรายการปีที่เข้าคิวจริง"""
    from .models import YearArchive
    mark_stale_jobs()
    queued = []
    for y in years:
        y = int(y)
        arch, created = YearArchive.objects.get_or_create(academic_year=y)
        if not created and arch.status in YearArchive.ACTIVE_STATUSES and arch.updated_at > (
                timezone.now() - dt.timedelta(minutes=STALE_AFTER_MINUTES)):
            continue
        arch.status = YearArchive.STATUS_QUEUED
        arch.message = 'รอดำเนินการ'
        arch.requested_by = user
        arch.save(update_fields=['status', 'message', 'requested_by', 'updated_at'])
        queued.append(y)
    if queued:
        if run_async:
            threading.Thread(target=_run_many, args=(queued,), daemon=True, name='year-archive').start()
        else:
            _run_many(queued)
    return queued


def trigger_new_year_auto_backups(new_year, actor=None, request=None, run_async=None):
    """สำรองข้อมูลทั้งหมดอัตโนมัติ (ทั้งไฟล์เต็มระบบ .zip และคลังข้อมูลรายปี) เมื่อเปิด/สลับปีการศึกษาใหม่"""
    from .audit import log_action

    if run_async is None:
        run_async = not getattr(settings, 'TESTING', False)

    full_backup_file = ''
    if is_sqlite_backup_supported():
        try:
            p = create_full_backup(prefix=f'auto_year_{int(new_year)}')
            full_backup_file = p.name
        except SystemBackupError as exc:
            logger.warning('auto full backup for new year %s failed: %s', new_year, exc)

    years = sorted(set(_years_for_listing()))
    queued = queue_years(years, user=actor, run_async=run_async) if years else []

    if actor is not None:
        try:
            log_action(
                actor, 'full_backup', target_model='Backup',
                new_value={
                    'trigger': 'new_academic_year',
                    'academic_year': int(new_year),
                    'full_backup_file': full_backup_file,
                    'year_archives': queued,
                },
                request=request,
            )
        except Exception:
            logger.exception('failed to log auto backup audit entry for year %s', new_year)

    return {'full_backup_file': full_backup_file, 'year_archives': queued}
